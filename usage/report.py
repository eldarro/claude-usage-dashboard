"""Turn the database into the compact JSON the dashboard page draws from."""
import json
import os
import platform
import re
import time
from collections import Counter, defaultdict

from .capacity import WEEK, estimate
from .classify import TYPES, guess
from .pricing import CHECKED, cost
from .scan import data_dir, parent, strip_worktree

# Opening one of these means "no particular project", so use the folder below it.
# Combined computers write the home folder as ~, so the same folders are matched in that form too.
_CONTAINERS = re.compile(
    r"^([A-Za-z]:|)$|^(([A-Za-z]:)?[\\/](Users|home)[\\/][^\\/]+|~)(([\\/]OneDrive[^\\/]*)?"
    r"([\\/](Desktop|Documents|Downloads))?)?$|^([A-Za-z]:)?[\\/](Users|home)$", re.I)

# Claude also works in folders like /tmp/claude-1000/.../scratchpad. On Windows they are below AppData.
_TEMPORARY = re.compile(r"(^|[\\/])(tmp|temp|scratchpad)([\\/]|$)|^(/private)?/var/folders/|[\\/]AppData$", re.I)

DEFAULT_SETTINGS = {
    "types": {},           # project path -> type chosen by the user
    "readings": {},        # week end (epoch seconds) -> [percent used, time of reading]
    "weekly_value": None,  # user's own figure for a full week, in USD
    "plan_price": None,    # subscription price per month, in USD
}


def load_settings():
    try:
        saved = json.loads((data_dir() / "settings.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        saved = {}
    return {**DEFAULT_SETTINGS, **{k: v for k, v in saved.items() if k in DEFAULT_SETTINGS}}


def _number(name, value, top=None):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0 or (top and value > top):
        raise ValueError(f"{name} must be a number" + (f" from 0 to {top}" if top else ", zero or above"))
    return value


def apply_changes(current, changes):
    """Return the settings with the changes made. Raises ValueError on a bad value."""
    current = dict(current)
    for key, value in changes.items():
        if key == "types":
            if not isinstance(value, dict) or any(v not in TYPES for v in value.values() if v is not None):
                raise ValueError("Unknown type of work")
            current["types"] = {k: v for k, v in {**current["types"], **value}.items() if v}
        elif key == "reading":
            if not isinstance(value, dict):
                raise ValueError("The reading needs a percentage and a reset time")
            percent = _number("Percent used", value.get("percent"), 100)
            resets = int(_number("Reset time", value.get("resets_at")))
            now = int(time.time())
            if not now < resets <= now + WEEK:
                raise ValueError("The reset time must be within the next 7 days")
            current["readings"] = {**current["readings"], str(resets): [percent, now]}
        elif key in ("weekly_value", "plan_price"):
            current[key] = None if value is None else _number("Amount", value)
        else:
            raise ValueError(f"Unknown setting: {key}")
    return current


def save_settings(changes):
    current = apply_changes(load_settings(), changes)
    tmp = data_dir() / "settings.json.tmp"
    tmp.write_text(json.dumps(current, indent=2), encoding="utf-8")
    os.replace(tmp, data_dir() / "settings.json")


def estimate_row_ok(r):
    return (isinstance(r, dict) and isinstance(r.get("project"), str)
            and all(isinstance(r.get(k), (int, float)) and not isinstance(r.get(k), bool)
                    for k in ("time", "tokens", "usd", "lines", "docs")))


def load_estimates():
    """estimates.json, written by `dashboard.py --estimate-from-git`, or None."""
    try:
        raw = json.loads((data_dir() / "estimates.json").read_text(encoding="utf-8"))
        rows = [r for r in raw["rows"] if estimate_row_ok(r)]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    summary = {k: raw.get(k) for k in ("made", "first", "last", "commits", "repositories", "central", "low", "high")}
    summary["measured"] = bool((raw.get("rate") or {}).get("measured"))
    return rows, summary


def project_finder(roots):
    """Return cwd -> project path, rolling subfolders and worktrees up to the folder that was opened."""
    known = {r.lower() for r in roots if not _CONTAINERS.match(r)}
    cache = {}

    def find(cwd):
        if cwd in cache:
            return cache[cwd]
        path = strip_worktree(cwd or "")
        if "scratch-workspaces" in path:
            result = "Sessions without a folder"
        elif "local-agent-mode-sessions" in path:
            result = "Cowork sessions"
        else:
            result, p, below = None, path, path
            while p and not result:
                if p.lower() in known:
                    result = p
                elif _CONTAINERS.match(p):
                    result = below
                below, p = p, parent(p)
            result = result or path or "Unknown folder"
        cache[cwd] = result
        return result

    return find


def is_temporary(path):
    return bool(_TEMPORARY.search(path))


def session_projects(db, find):
    """{session: the project it mostly worked in}, leaving out temporary folders."""
    replies = defaultdict(Counter)
    for session, cwd, n in db.execute("SELECT session, cwd, COUNT(*) FROM messages GROUP BY 1, 2 ORDER BY 1, 2"):
        path = find(cwd)
        if not is_temporary(path):
            replies[session][path] += n
    return {session: paths.most_common(1)[0][0] for session, paths in replies.items()}


def build(db, settings=None, estimates=None):
    """estimates: (rows, summary) to show instead of this computer's estimates.json, as combined computers do."""
    settings = settings or load_settings()
    find = project_finder([r for r, in db.execute("SELECT path FROM roots")])
    main_project = session_projects(db, find)
    projects, sessions, models = {}, {}, {}
    spelled = {}  # Windows paths can differ only in case

    def index(table, key):
        return table.setdefault(key, len(table))

    def project(session, cwd):
        path = find(cwd)
        if is_temporary(path):  # part of the work on the session's project
            path = main_project.get(session, path)
        return index(projects, spelled.setdefault(path.lower(), path))

    rows, unpriced = defaultdict(lambda: [0, 0, 0, 0, 0.0, 0]), Counter()
    for (hour, session, cwd, model, inp, out, read, w5, w1, searches, fast, us, long, n) in db.execute(
            "SELECT ts/3600, session, cwd, model, SUM(inp), SUM(out), SUM(cache_read), SUM(write_5m), SUM(write_1h), "
            "SUM(searches), fast, us, long_prompt, COUNT(*) FROM messages GROUP BY 1,2,3,4,fast,us,long_prompt"):
        usd = cost(model, inp, out, read, w5, w1, searches, fast, us, long)
        if usd is None:
            unpriced[model] += inp + out + read + w5 + w1
        row = rows[hour, project(session, cwd), index(models, model), index(sessions, session)]
        for i, v in enumerate((inp, out, read, w5 + w1, usd or 0.0, n)):
            row[i] += v

    edits, ext_lines, signals = defaultdict(lambda: [0, 0]), defaultdict(Counter), defaultdict(list)
    for ts, session, cwd, ext, kind, added, removed, scratch, found in db.execute(
            "SELECT ts, session, cwd, ext, kind, added, removed, scratch, signals FROM edits"):
        p = project(session, cwd)
        signals[p].append(found)
        if not scratch:
            ext_lines[p][ext] += added
        elif kind == "code":
            kind = "temporary"  # real work, but not saved in the project
        else:
            continue
        cell = edits[ts // 3600, p, index(sessions, session), kind]
        cell[0] += added
        cell[1] += removed

    # Usage estimated from git history for time the logs no longer cover. Kept apart from logged usage.
    loaded = load_estimates() if estimates is None else estimates
    estimated = defaultdict(lambda: [0, 0.0, 0, 0])
    for r in loaded[0] if loaded else ():
        p = project(None, r["project"])  # an estimate belongs to no session
        for ext, n in (r.get("exts") or {}).items():
            if isinstance(n, int):
                ext_lines[p][ext] += n
        cell = estimated[int(r["time"]) // 3600, p, r.get("computer", 0)]
        for i, k in enumerate(("tokens", "usd", "lines", "docs")):
            cell[i] += r[k]

    titles = {i: (t, s) for i, t, s in db.execute("SELECT id, title, signals FROM sessions")}
    title_hits = defaultdict(list)
    ids = list(sessions)
    for p, s in {(k[1], k[3]) for k in rows}:
        if ids[s] in titles:
            title_hits[p].append(titles[ids[s]][1])

    chosen = {k.lower(): v for k, v in settings["types"].items()}
    out_projects = []
    for path, i in projects.items():
        name = re.split(r"[\\/]", path)[-1] or path
        # The parent folder helps when the name alone says little, e.g. "Papers\\draft 2".
        hint = path if _CONTAINERS.match(parent(path)) else "/".join(re.split(r"[\\/]", path)[-2:])
        guessed = guess(re.sub(r"^.*[\\/]Desktop[\\/]", "", hint), title_hits[i], signals[i], ext_lines[i])
        out_projects.append({"path": path, "name": name, "guess": guessed, "type": chosen.get(path.lower(), guessed)})

    now = int(time.time())
    everything = [(k[0] * 3600, v[4], sum(v[:4])) for k, v in rows.items()]
    return {
        "computer": platform.node().split(".")[0],
        "generated": now,
        "prices_checked": CHECKED,
        "types": TYPES,
        "settings": {k: v for k, v in settings.items() if k != "types"},
        "capacity": estimate(everything, {int(k): tuple(v) for k, v in settings["readings"].items()},
                             settings["weekly_value"], now),
        "projects": out_projects,
        "models": list(models),
        "sessions": [titles.get(s, ("Untitled session", ""))[0] for s in ids],
        "unpriced": dict(unpriced),
        # [hour, project, model, session, input, output, cache read, cache write, USD, replies]
        "usage": [[*k, *v[:4], round(v[4], 6), v[5]] for k, v in sorted(rows.items())],
        # [hour, project, session, kind, lines added, lines removed]
        "edits": [[*k, *v] for k, v in sorted(edits.items())],
        # [hour, project, tokens, USD, lines of code, lines of documents, computer], estimated from git history
        "estimated": [[hour, p, v[0], round(v[1], 6), v[2], v[3], computer]
                      for (hour, p, computer), v in sorted(estimated.items())],
        "estimate": loaded[1] if loaded else None,
    }
