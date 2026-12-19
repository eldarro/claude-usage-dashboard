"""Save one computer's results to a folder, and merge the folders of several computers.

Each computer writes only its own folder, so two computers never change the same file.

A session can be on several computers, for example after copying `.claude` to a new
one. Claude gives every reply and every edit an id that stays the same in a copy, so
the merge works reply by reply: each id counts once, whichever computers hold it.
"""
import csv
import hashlib
import json
import os
import re
import time
from collections import Counter, defaultdict
from pathlib import Path

from . import report, scan
from .classify import title_signals

FORMAT = 1
COLUMNS = {
    "replies": "id time session project model input output cache_read write_5m write_1h searches fast us long_prompt".split(),
    "edits": "id time session project ext kind added removed scratch signals".split(),
    "totals": "session start end model project input output cache_read write_5m write_1h searches".split(),
}
TEXT = {"id", "session", "project", "model", "ext", "kind", "signals"}


# ---------------------------------------------------------------- one computer's folder

def key_of(table, row):
    return (row[0], row[1], row[3]) if table == "totals" else row[0]


def keep_largest(rows, table, row):
    """A reply can be saved while still being written, so the largest version is the real one."""
    key = key_of(table, row)
    if key not in rows or table == "edits" or row[6] >= rows[key][6]:
        rows[key] = row


def read_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def load(folder):
    """Everything one computer has saved."""
    computer = {"name": folder.name, "updated": 0, "projects": {}, "sessions": {}, **read_json(folder / "computer.json", {})}
    if computer.get("format", FORMAT) > FORMAT:
        raise ValueError(f"{computer['name']} uses a newer version of this dashboard. Update this copy with git pull, then start it again.")
    computer.update(id=folder.name, settings=read_json(folder / "settings.json", {}),
                    estimates=read_json(folder / "estimates.json", None))
    for table, columns in COLUMNS.items():
        rows = computer[table] = {}
        numbers = [c not in TEXT for c in columns]
        for path in sorted(folder.glob(f"{table}*.csv")):
            with open(path, encoding="utf-8", newline="") as f:
                reader = csv.reader(f)
                next(reader, None)
                for row in reader:
                    keep_largest(rows, table, tuple(int(v) if n else v for v, n in zip(row, numbers)))
    return computer


def write(path, text):
    """Replace a file in one step, and only if its content changed. Returns True if it did."""
    if path.exists() and path.read_bytes() == text.encode("utf-8"):
        return False
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(text.encode("utf-8"))
    os.replace(tmp, path)
    return True


def to_json(value):
    return json.dumps(value, indent=1, ensure_ascii=False, sort_keys=True) + "\n"


def short_path(path, home):
    """Write the home folder as ~, so the same synced folder looks the same on every computer."""
    path, home = path.replace("\\", "/"), str(home).replace("\\", "/").rstrip("/")
    if (path + "/").lower().startswith(home.lower() + "/"):
        return "~" + path[len(home):]
    return path


def repository(path):
    """'github.com/owner/name' for a folder that is a Git repository with a remote, or ''."""
    try:
        config = (Path(path) / ".git" / "config").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    m = re.search(r'\[remote "origin"\][^\[]*?\burl\s*=\s*(\S+)', config)
    if not m:
        return ""
    url = re.sub(r"^\w+://", "", m[1])
    url = re.sub(r"^[^/@]*@", "", url)  # a user name, or a token that must not be saved
    return re.sub(r"(\.git)?/*$", "", url.replace(":", "/", 1) if ":" in url.split("/")[0] else url).lower()


def export(db, folder, name, local_settings, home=None, now=None):
    """Add what the dashboard's database holds to this computer's folder. Returns True if anything changed.

    Rows already in the folder stay, so the history survives if the local database is lost."""
    home, now = home or Path.home(), int(now or time.time())
    folder.mkdir(parents=True, exist_ok=True)
    mine = load(folder)
    find = report.project_finder([r for r, in db.execute("SELECT path FROM roots")])
    keys = {}

    def project(cwd):
        if cwd not in keys:
            full = find(cwd)
            path = short_path(full, home)
            keys[cwd] = key = hashlib.sha1(path.lower().encode("utf-8")).hexdigest()[:8]
            old = mine["projects"].get(key, {"path": path, "repository": ""})
            mine["projects"][key] = {"path": min(path, old["path"]), "repository": repository(full) or old["repository"]}
        return keys[cwd]

    queries = {
        "replies": "SELECT id, ts, session, cwd, model, inp, out, cache_read, write_5m, write_1h, searches, fast, us, "
                   "long_prompt FROM messages WHERE id NOT LIKE 'unlogged:%' ORDER BY cwd",
        "edits": "SELECT id, ts, session, cwd, ext, kind, added, removed, scratch, signals FROM edits ORDER BY cwd",
        "totals": "SELECT session, start, end, model, cwd, inp, out, cache_read, write_5m, write_1h, searches FROM totals",
    }
    changed = False
    for table, query in queries.items():
        place = COLUMNS[table].index("project")
        for row in db.execute(query):
            keep_largest(mine[table], table, (*row[:place], project(row[place]), *row[place + 1:]))
        files = defaultdict(list)
        for row in mine[table].values():
            files["" if table == "totals" else time.strftime("-%Y-%m", time.gmtime(row[1]))].append(row)
        for month, rows in files.items():  # one file a month keeps finished months unchanged in Git
            lines = [COLUMNS[table], *sorted(rows, key=lambda r: (r[1], r[0], r[3]))]
            changed |= write(folder / f"{table}{month}.csv", "".join(map(csv_line, lines)))

    for session, title, rank in db.execute("SELECT id, title, title_rank FROM sessions"):
        if rank >= mine["sessions"].get(session, ["", 0])[1]:
            mine["sessions"][session] = [title, rank]
    changed |= write(folder / "settings.json", to_json(import_settings(mine, local_settings, project)))
    changed |= export_estimates(folder, home)

    about = {"format": FORMAT, "name": name, "projects": mine["projects"], "sessions": mine["sessions"]}
    if changed or now - mine["updated"] > 86400 or any(mine.get(k) != v for k, v in about.items()):
        changed |= write(folder / "computer.json", to_json({**about, "updated": now}))
    return changed


def export_estimates(folder, home):
    """This computer's estimate from git history, if it has one, with the home folder written as ~."""
    loaded = report.load_estimates()
    if not loaded:
        return False
    rows, summary = loaded
    keep = ("hash", "time", "tokens", "usd", "lines", "docs", "exts")
    rows = [{**{k: r[k] for k in keep if k in r}, "project": short_path(r["project"], home)} for r in rows]
    return write(folder / "estimates.json", to_json({"summary": summary, "rows": rows}))


def csv_line(row):
    return ",".join('"' + str(v).replace('"', '""') + '"' if re.search(r'[",\r\n]', str(v)) else str(v) for v in row) + "\n"


# ---------------------------------------------------------------- settings

# Each computer saves its own changes as {"key": [value, time]}. The newest change wins.

def import_settings(mine, local, project):
    """Start from the choices made in this computer's own dashboard. Choices made here replace them."""
    found = {f"{name}/{end}": [value, value[1]] for name in ("readings", "fable") for end, value in local[name].items()}
    for path, kind in local["types"].items():
        found["types/" + identity(mine["id"], mine["projects"][project(path)])] = [kind, 1]
    if local["plan_price"] is not None:
        found["plan_price"] = [local["plan_price"], 1]
    return newest([found, mine["settings"]])


def newest(sources):
    merged = {}
    for source in sources:
        for key, entry in source.items():
            if key not in merged or entry[1] >= merged[key][1]:
                merged[key] = entry
    return merged


def identity(computer, project):
    """A name for a project in the saved settings that stays the same when the matching changes."""
    return project["repository"] or f"{computer}:{project['path'].lower()}"


# ---------------------------------------------------------------- same project, different computers

def match_projects(computers, choices):
    """Group folders that are the same project: {(computer id, project key): group number}.

    Folders match by Git repository, then by place in the home folder, then by name.
    `choices` holds what the user combined or separated: {"match/<identity>": [group, time]}."""
    nodes = {(c["id"], key): p for c in computers for key, p in c["projects"].items()}
    group = {n: i for i, n in enumerate(nodes)}
    chosen = {n: (choices.get("match/" + identity(n[0], p)) or [None])[0] for n, p in nodes.items()}

    def join(key, strict):
        buckets = defaultdict(set)
        for n, p in nodes.items():
            if key(n, p):
                buckets[key(n, p)].add(n)
        for members in buckets.values():
            groups = {group[n] for n in members}
            everyone = [n for n in nodes if group[n] in groups]
            if len({chosen[n] for n in everyone} - {None}) > 1:
                continue  # the user keeps these apart
            if strict and len({nodes[n]["repository"] for n in everyone} - {""}) > 1:
                continue  # different repositories that happen to look alike
            if strict and len(groups) > 1 and max(Counter(c for c, _ in {(n[0], group[n]) for n in members}).values()) > 1:
                continue  # one computer has two projects of this name, so the name doesn't tell them apart
            for n in everyone:
                group[n] = min(groups)

    join(lambda n, p: chosen[n], False)
    join(lambda n, p: p["repository"], False)
    join(lambda n, p: p["path"].lower(), True)
    join(lambda n, p: None if report.is_temporary(p["path"]) else re.sub(r"[\W_]+", "-", p["path"].rsplit("/", 1)[-1].lower()), True)
    return group


def describe_groups(computers, group, size):
    """{group: what the page shows and changes}. The path of the most used folder stands for the whole group."""
    automatic = match_projects(computers, {})
    members, unchanged = defaultdict(list), defaultdict(list)
    for c in computers:
        for key, p in c["projects"].items():
            node = c["id"], key
            members[group[node]].append((size[node], c, p, automatic[node]))
            unchanged[automatic[node]].append(identity(c["id"], p))
    taken, groups = set(), {}
    for g, found in members.items():
        _, computer, project, _ = max(found, key=lambda m: (m[0], m[2]["path"], m[1]["id"]))
        path = "Home folder" if project["path"] == "~" else project["path"]
        if path.lower() in taken:
            path += f" ({computer['name']})"
        taken.add(path.lower())
        ids = [identity(c["id"], p) for _, c, p, _ in found]
        repositories = {p["repository"] for _, _, p, _ in found}
        otherwise = {a for *_, a in found}
        undo = [i for a in otherwise for i in unchanged[a]]
        if len(otherwise) > 1 or len(undo) != len(found):
            why = "Your choice"
        elif len(repositories) == 1 and "" not in repositories:
            why = "Same Git repository"
        else:
            why = "Same folder" if len({p["path"].lower() for _, _, p, _ in found}) == 1 else "Same name"
        groups[g] = {"path": path, "why": why, "identities": ids, "undo": undo,
                     "members": [[c["name"], p["path"]] for _, c, p, _ in found]}
    return groups


# ---------------------------------------------------------------- merge

def merge(computers):
    """Put every computer's results in one database in memory, each reply and edit once.

    Returns the database, the project groups and how much was on several computers."""
    choices = newest(c["settings"] for c in computers)
    size = Counter((c["id"], row[3]) for c in computers for row in c["replies"].values())
    group = match_projects(computers, choices)
    groups = describe_groups(computers, group, size)
    in_session = [Counter(row[2] for row in c["replies"].values()) for c in computers]
    copies = Counter(key for c in computers for key in c["replies"])
    first_own = [min((r[1] for key, r in c["replies"].items() if copies[key] == 1), default=float("inf")) for c in computers]
    started, foreign = {}, set()
    for i, c in enumerate(computers):
        for row in c["replies"].values():
            started[row[2]] = min(row[1], started.get(row[2], row[1]))
            if re.match(r"([a-z]:)?/(users|home)/", c["projects"][row[3]]["path"], re.I):
                foreign.add((i, row[2]))

    def first_holder(holders, session):
        """The computer a shared reply most likely belongs to. The logs don't say, so in order:
        not one where the session worked in someone else's home folder, as happens when it ran on another
        computer over SSH; one that was already in use when the session started; the one with less of the
        session, since a copy carries on after the original stopped."""
        return min(holders, key=lambda i: (
            (i, session) in foreign, first_own[i] > started.get(session, 0), in_session[i][session],
            len(computers[i]["replies"]), computers[i]["id"]))

    db = scan.connect(":memory:")
    db.executemany("INSERT INTO roots VALUES(?)", [(g["path"],) for g in groups.values()])

    def place(i, key):
        return groups[group[computers[i]["id"], key]]["path"]

    shared_sessions, shared_replies, used = set(), 0, set()
    for table, name in (("replies", "messages"), ("edits", "edits")):
        holders = defaultdict(list)
        for i, c in enumerate(computers):
            for key in c[table]:
                holders[key].append(i)
        rows = []
        for key, found in holders.items():
            session = computers[found[0]][table][key][2]
            i = found[0]
            if len(found) > 1:
                i = first_holder(found, session)
                shared_sessions.add(session)
                shared_replies += table == "replies"
            # The figures come from the most complete copy, the place from the computer it belongs to.
            best = max((computers[n][table][key] for n in found), key=lambda r: r[6])
            rows.append((best[0], best[1], f"{i}\t{session}", place(i, computers[i][table][key][3]), *best[4:]))
            used.add((i, session))
        db.executemany(f"INSERT INTO {name} VALUES({','.join('?' * len(COLUMNS[table]))})", rows)
    used |= add_unlogged(db, computers, first_holder, place)

    titles = {}
    for i, c in enumerate(computers):
        for session, (title, rank) in c["sessions"].items():
            titles[session] = max(titles.get(session, (0, 0, "")), (rank, in_session[i][session], title))
    db.executemany("INSERT INTO sessions VALUES(?,?,0,?)", [
        (f"{i}\t{s}", f"{i}\t{s}\t{titles[s][2] if s in titles else 'Untitled session'}",
         title_signals(titles[s][2]) if s in titles else "") for i, s in used])
    return db, choices, groups, {"sessions": len(shared_sessions), "replies": shared_replies}


def add_unlogged(db, computers, first_holder, place):
    """Like scan.add_unlogged, but a running total is compared only with the computers that hold it.
    Otherwise work done at the same time on another computer would hide requests missing from the log."""
    by_session = []
    for c in computers:
        index = defaultdict(list)
        for row in c["replies"].values():
            index[row[2], row[4]].append(row)
        by_session.append(index)
    holders, used = defaultdict(list), set()
    for i, c in enumerate(computers):
        for key in c["totals"]:
            holders[key].append(i)
    for key, found in holders.items():
        session, start, model = key
        total = max((computers[i]["totals"][key] for i in found), key=lambda r: r[6])
        logged = {}
        for i in found:
            for row in by_session[i][session, model]:
                if start <= row[1] <= total[2]:
                    keep_largest(logged, "replies", row)
        gap = [max(0, t - sum(r[n] for r in logged.values())) for n, t in enumerate(total[5:], 5)]
        if any(gap):
            i = first_holder(found, session)
            db.execute("INSERT INTO messages VALUES(?,?,?,?,?,?,?,?,?,?,?,0,0,0)",
                       (f"unlogged:{session}:{start}:{model}", total[2], f"{i}\t{session}",
                        place(i, computers[i]["totals"][key][4]), model, *gap))
            used.add((i, session))
    return used


def settings_for(choices, groups):
    """The merged choices in the same form as the settings of a single computer."""
    settings = {"types": {}, "readings": {}, "fable": {}, "plan_price": None}
    for key, (value, _) in choices.items():
        name, _, end = key.partition("/")
        if name in ("readings", "fable"):
            settings[name][end] = value
        elif key == "plan_price":
            settings[key] = value
    for g in groups.values():
        kinds = [choices["types/" + i] for i in g["identities"] if "types/" + i in choices]
        if kinds and max(kinds, key=lambda e: e[1])[0]:
            settings["types"][g["path"]] = max(kinds, key=lambda e: e[1])[0]
    return settings


def _name(path):
    """A folder's name as project matching compares it: capitals, spaces and hyphens don't count."""
    return re.sub(r"[\W_]+", "-", path.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1].lower())


def combine_estimates(db, computers, groups):
    """Every computer's estimate from git history, filed under the combined projects.

    Each commit counts once, even if several computers estimated it, and a commit is left out
    when any computer logged work in the same project within 15 minutes of it: that work
    is already counted. Returns (rows, summary) for report.build."""
    by_member, by_path, by_name = {}, defaultdict(set), defaultdict(set)
    for g in groups.values():
        for computer_name, path in g["members"]:
            by_member[computer_name, path.lower()] = g["path"]
            by_path[path.lower()].add(g["path"])
            by_name[_name(path)].add(g["path"])

    def place(computer_name, path):
        if (computer_name, path.lower()) in by_member:
            return by_member[computer_name, path.lower()]
        for found in (by_path.get(path.lower(), ()), by_name.get(_name(path), ())):
            if len(found) == 1:
                return next(iter(found))
        return path

    worked = defaultdict(set)
    for minute, cwd in db.execute("SELECT DISTINCT ts / 60, cwd FROM messages"):
        worked[minute].add((cwd or "").lower())

    def logged(time, project):
        p, name = project.lower(), _name(project)
        return any(c == p or c.startswith(p + "/") or p.startswith(c + "/") or (c and _name(c) == name)
                   for m in range(int(time) // 60 - 15, int(time) // 60 + 16) for c in worked.get(m, ()))

    seen, rows, kept, parts = set(), [], Counter(), []
    for i, c in enumerate(computers):
        est = c.get("estimates")
        if not isinstance(est, dict):
            continue
        parts.append((i, est.get("summary") or {}))
        for r in est.get("rows") or ():
            if not report.estimate_row_ok(r) or (r.get("hash") and r["hash"] in seen):
                continue
            seen.add(r.get("hash"))
            project = place(c["name"], r["project"])
            if logged(r["time"], project):
                continue
            rows.append({**r, "project": project, "computer": i})
            kept[i] += r["usd"]
    if not rows:
        return [], None

    def total(key):
        """The range scales with the share of each computer's estimate that is kept."""
        out = {"lines": 0, "tokens": 0, "usd": 0.0}
        for i, s in parts:
            full = (s.get("central") or {}).get("usd") or 0
            for k in out:
                out[k] += ((s.get(key) or {}).get(k) or 0) * (kept[i] / full if full else 0)
        return {k: round(v, 2) if k == "usd" else round(v) for k, v in out.items()}

    summary = {
        "commits": len(rows), "first": min(r["time"] for r in rows), "last": max(r["time"] for r in rows),
        "central": {"lines": sum(r["lines"] for r in rows), "tokens": sum(r["tokens"] for r in rows),
                    "usd": round(sum(r["usd"] for r in rows), 2)},
        "low": total("low"), "high": total("high"),
        "measured": all(bool(s.get("measured")) for _, s in parts),
    }
    return rows, summary


def build(db, settings, computers, groups, shared):
    """The usual report, plus the computer each row belongs to."""
    data = report.build(db, settings, estimates=combine_estimates(db, computers, groups))
    sessions, titles, where = {}, [], []
    for entry in data["sessions"]:
        i, session, title = entry.split("\t", 2)
        if session not in sessions:
            sessions[session] = len(titles)
            titles.append(title)
        where.append((sessions[session], int(i)))
    for rows, column in ((data["usage"], 3), (data["edits"], 2)):
        for row in rows:
            row[column], computer = where[row[column]]
            row.append(computer)
    data["sessions"] = titles
    data["computer"] = f"{len(computers)} computer" + ("" if len(computers) == 1 else "s")
    data["computers"] = [{"id": c["id"], "name": c["name"], "updated": c["updated"]} for c in computers]
    data["shared"] = shared
    shown = {p["path"] for p in data["projects"]}  # temporary folders are not projects of their own
    data["matches"] = [{k: g[k] for k in ("path", "why", "members")} for g in groups.values() if g["path"] in shown]
    return data
