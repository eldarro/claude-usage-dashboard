"""Estimate Claude usage that the session logs no longer hold, from git history.

Claude Code deletes terminal and VS Code session logs after 30 days, but the commits
made in those sessions stay in git. This module:
  * finds the git repositories in the given folders and reads your own commits;
  * links commits to the sessions that are still logged, to measure how many tokens
    one committed line of code took on this computer;
  * applies that rate to the commits that no logged session explains.
The result goes to estimates.json in the dashboard's data folder, and the page shows
it apart from logged usage.
"""
import json
import os
import re
import subprocess
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

from . import scan  # log_folders is looked up at call time, so tests can point it elsewhere
from .classify import file_kind
from .pricing import cost
from .scan import data_dir, encode, epoch, strip_worktree

HORIZON = 30 * 86400   # Claude Code's default cleanup period: logs younger than this still exist
NEARBY = 15 * 60       # a commit this close to logged work in the same repository came from that work
MAX_FILE = 3000        # one file adding more lines than this was generated or pasted, not written
MIN_SAMPLE = 1000      # lines a logged session must have committed before its rate is used
COPIED = {"_legacy", "legacy", "references", "resources", "vendor", "third_party", "old", "external"}
PROSE = {".md", ".tex", ".rst"}  # .txt is left out: in lab repositories it is mostly data
SKIP = {"node_modules", "site-packages", "__pycache__", "AppData", "Library", "venv"}
# Used when no logged session committed enough code to measure the rate on this computer.
FALLBACK = {"tokens_per_line": 22_000, "usd_per_token": 1e-6, "low_factor": 0.55, "high_factor": 1.65}

_GIT = ["git", "-c", "safe.directory=*", "-c", "core.quotepath=off"]
_FORMAT = "%x1e%H%x1f%an%x1f%ae%x1f%aI%x1f%B%x1f"
# `git commit`, allowing only git's own options in between, such as -C folder or -c name=value
_COMMIT_COMMAND = re.compile(r"(?<![\w-])git(?:\s+-[Cc]\s+(?:\"[^\"]*\"|'[^']*'|[^\s;&|]+)|\s+--?[A-Za-z][\w-]*(?:=[^\s;&|]+)?)*\s+commit\b")
_COMMAND_DIR = re.compile(r"(?:git\s+-C\s+|cd\s+(?:/d\s+)?)(\"[^\"]+\"|'[^']+'|[^\s;&|]+)")
_CO_AUTHOR = re.compile(r"co-authored-by:\s*claude", re.I)


def path_key(path):
    """Comparable form of a path: Git Bash /c/x and C:\\x both become c:/x."""
    p = str(path).strip("\"'").replace("\\", "/")
    m = re.match(r"^/([a-zA-Z])/(.*)$", p)
    if m:
        p = f"{m[1]}:/{m[2]}"
    return strip_worktree(p).rstrip("/").lower()


def _git(*args):
    r = subprocess.run(_GIT + list(args), capture_output=True, encoding="utf-8", errors="replace")
    return r.stdout if r.returncode == 0 else ""


# ---------------------------------------------------------------- repositories and commits

def find_repos(folders):
    """Every folder holding a git repository, nested ones included. Hidden folders are skipped."""
    found = []
    for top in folders:
        for here, dirs, files in os.walk(top):
            if ".git" in dirs or ".git" in files:
                found.append(here)
            dirs[:] = [d for d in dirs if not d.startswith(".") and d not in SKIP]
    return found


def read_commits(roots):
    """Commits from every branch of every repository, each counted once.

    A commit found in several clones (submodules, copies) is credited to the clone
    nearest the top of the folder tree, preferring one named like the repository."""
    named = []
    for root in roots:
        url = _git("-C", root, "remote", "get-url", "origin").strip()
        name = re.sub(r"\.git$", "", url.rstrip("/").split("/")[-1]) if url else Path(root).name
        named.append((root, name))
    named.sort(key=lambda rn: (len(Path(rn[0]).parts), Path(rn[0]).name.lower() != rn[1].lower(), rn[0].lower()))
    seen = {}
    for root, name in named:
        log = _git("-C", root, "log", "--branches", "--remotes", "--tags", "--no-merges", "--numstat", "-M",
                   "--format=" + _FORMAT)
        for chunk in log.split("\x1e")[1:]:
            parts = chunk.split("\x1f", 5)
            if len(parts) < 6 or parts[0] in seen:
                continue
            h, author, email, date, body, stat = parts
            files = []
            for line in stat.strip().splitlines():
                f = line.split("\t")
                if len(f) == 3 and f[0].isdigit():
                    files.append((f[2], int(f[0])))
            seen[h] = {"hash": h, "repo": name, "root": root, "author": author, "email": email,
                       "time": epoch(date), "claude": bool(_CO_AUTHOR.search(body)), "files": files}
    return list(seen.values())


def my_identities():
    return [v for v in (_git("config", "--global", "user.name").strip(), _git("config", "--global", "user.email").strip()) if v]


def mine(commits, authors):
    keys = {a.lower() for a in authors if a}
    return [c for c in commits if c["author"].lower() in keys or c["email"].lower() in keys]


def _ext(path):
    path = path.split(" => ")[-1].rstrip("}")
    return os.path.splitext(path)[1].lower() or os.path.basename(path).lower()


def written_lines(commits):
    """{hash: (code lines, prose lines, {ext: code lines})}, leaving out what nobody wrote by hand:
    copies of other repositories, generated files and the same file committed again elsewhere."""
    seen, out = set(), {}
    for c in sorted(commits, key=lambda c: c["time"]):
        code, prose, exts = 0, 0, Counter()
        for path, added in c["files"]:
            if not added or added > MAX_FILE:
                continue
            folders = path.replace("\\", "/").lower().split("/")[:-1]
            if COPIED.intersection(folders):
                continue
            name = os.path.basename(path.split(" => ")[-1].rstrip("}")).lower()
            if added >= 50 and (name, added) in seen:
                continue
            seen.add((name, added))
            ext = _ext(path)
            if file_kind(ext) == "code":
                code += added
                exts[ext] += added
            elif ext in PROSE:
                prose += added
        out[c["hash"]] = (code, prose, dict(exts))
    return out


def claude_traces(roots):
    """Repository folders that show Claude Code was used in them."""
    home = Path.home()
    opened = set()
    for folder in scan.log_folders():
        try:
            opened.update(p.name.lower() for p in folder.iterdir() if p.is_dir())
        except OSError:
            pass
    try:
        listed = json.loads((home / ".claude.json").read_text(encoding="utf-8")).get("projects") or {}
    except (OSError, ValueError, AttributeError):
        listed = {}
    listed = {path_key(p) for p in listed}
    return {root for root in roots
            if (Path(root) / "CLAUDE.md").exists() or (Path(root) / ".claude").is_dir()
            or encode(root) in opened or path_key(root) in listed}


def first_use(commits):
    try:
        stamp = json.loads((Path.home() / ".claude.json").read_text(encoding="utf-8")).get("claudeCodeFirstTokenDate")
        return epoch(stamp)
    except (OSError, ValueError, AttributeError, TypeError):
        tagged = [c["time"] for c in commits if c["claude"]]
        return min(tagged) if tagged else None


# ---------------------------------------------------------------- what the logs explain

def _usage(db, where="", args=()):
    usd = tokens = 0
    for model, i, o, r, w5, w1, s, fast, us, long in db.execute(
            "SELECT model, SUM(inp), SUM(out), SUM(cache_read), SUM(write_5m), SUM(write_1h), SUM(searches), "
            f"fast, us, long_prompt FROM messages {where} GROUP BY model, fast, us, long_prompt", args):
        usd += cost(model, i, o, r, w5, w1, s, fast, us, long) or 0
        tokens += i + o + r + w5 + w1
    return usd, tokens


def logged_work(commits, extra_logs=()):
    """From the surviving logs: git commit commands as (time, session, repo), and for every tool
    call the repositories it names, as (time, {repo, ...})."""
    roots = sorted({(path_key(c["root"]), c["repo"]) for c in commits}, key=lambda r: -len(r[0]))
    names = {n.lower() for _, n in roots} | {k.rsplit("/", 1)[-1] for k, _ in roots}
    by_folder = defaultdict(set)
    for key, name in roots:
        by_folder[key.rsplit("/", 1)[-1]].add(name.lower())
        by_folder[name.lower()].add(name.lower())

    def repo_of(path):
        p = path_key(path)
        return next((n for k, n in roots if p == k or p.startswith(k + "/")), None)

    commands, mentions = [], []
    for folder in scan.log_folders(extra_logs):
        for log in folder.rglob("*.jsonl"):
            try:
                lines = open(log, encoding="utf-8", errors="replace")
            except OSError:
                continue
            with lines:
                for line in lines:
                    if '"tool_use"' not in line or '"assistant"' not in line:
                        continue
                    try:
                        d = json.loads(line)
                        t = epoch(d["timestamp"])
                    except (ValueError, KeyError, TypeError, AttributeError):
                        continue
                    low = line.lower()
                    named = {n for n in names if n in low}
                    if named:
                        mentions.append((t, set().union(*(by_folder[n] for n in named))))
                    for block in (d.get("message") or {}).get("content") or ():
                        if not isinstance(block, dict) or block.get("name") not in ("Bash", "PowerShell"):
                            continue
                        command = (block.get("input") or {}).get("command") or ""
                        if _COMMIT_COMMAND.search(command):
                            m = _COMMAND_DIR.search(command)
                            repo = (repo_of(m[1]) if m else None) or repo_of(d.get("cwd") or "")
                            commands.append((t, d.get("sessionId"), repo))
    return commands, mentions


def explained(commits, commands, mentions, db):
    """Return ({session: [commit hashes it made]}, {hashes any logged work explains})."""
    links, made_by = defaultdict(list), {}
    for c in commits:
        best = min(((abs(c["time"] - t), s) for t, s, repo in commands
                    if repo == c["repo"] and -60 <= c["time"] - t <= 900), default=None)
        if best:
            made_by[c["hash"]] = best[1]
            links[best[1]].append(c["hash"])
    covered = set(made_by)
    mentions.sort(key=lambda m: m[0])
    times = [m[0] for m in mentions]
    # The dashboard keeps usage after a log is deleted, so its own records count as logged work too.
    worked = defaultdict(set)
    for minute, cwd in db.execute("SELECT DISTINCT ts / 60, cwd FROM messages"):
        worked[minute].add(path_key(cwd or ""))
    for c in commits:
        if c["hash"] in covered:
            continue
        lo, hi = bisect_left(times, c["time"] - NEARBY), bisect_right(times, c["time"] + NEARBY)
        if any(c["repo"].lower() in mentions[i][1] for i in range(lo, hi)):
            covered.add(c["hash"])
            continue
        root = path_key(c["root"])
        minute = int(c["time"] // 60)
        for m in range(minute - NEARBY // 60, minute + NEARBY // 60 + 1):
            if any(cwd and (root == cwd or root.startswith(cwd + "/") or cwd.startswith(root + "/")) for cwd in worked.get(m, ())):
                covered.add(c["hash"])
                break
    return links, covered


def calibrate(db, links, commits, lines):
    """Tokens per committed line of code, measured on sessions that are still logged."""
    when = {c["hash"]: c["time"] for c in commits}
    samples = []
    for session, hashes in links.items():
        code = sum(lines[h][0] for h in hashes if h in lines)
        if code < MIN_SAMPLE:
            continue
        start, end = min(when[h] for h in hashes) - 6 * 3600, max(when[h] for h in hashes) + 3600
        usd, tokens = _usage(db, "WHERE session=? AND ts BETWEEN ? AND ?", (session, start, end))
        if tokens:
            samples.append((tokens, usd, code))
    if not samples:
        f = FALLBACK
        return {"measured": False, "tokens_per_line": f["tokens_per_line"], "usd_per_token": f["usd_per_token"],
                "low": f["tokens_per_line"] * f["low_factor"], "high": f["tokens_per_line"] * f["high_factor"]}
    tokens, usd, code = (sum(s[i] for s in samples) for i in range(3))
    all_usd, _ = _usage(db)
    rate = tokens / code
    return {"measured": True, "sessions": len(samples), "lines": code, "tokens_per_line": rate,
            "usd_per_token": usd / tokens, "low": min(s[0] / s[2] for s in samples),
            # Some logged work never ends in a commit; the high end assumes the same share did before.
            "high": rate * max(1.0, all_usd / usd) if usd else rate}


# ---------------------------------------------------------------- the estimate

def estimate(db, folders, authors=(), extra_logs=(), now=None, progress=print):
    """Build the estimate. Returns the dict that is saved as estimates.json."""
    now = now or datetime.now().timestamp()
    try:
        previous = json.loads((data_dir() / "estimates.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        previous = {}
    # Commits younger than the cleanup period still have their logs, so they need no estimate.
    # Keep the first run's cutoff: later, the dashboard's own records cover that time.
    cutoff = previous.get("cutoff") or now - HORIZON

    progress("Looking for git repositories...")
    roots = find_repos(folders)
    progress(f"Reading the history of {len(roots)} repositories...")
    everyone = read_commits(roots)
    authors = list(dict.fromkeys([*my_identities(), *authors]))
    yours = mine(everyone, authors)
    lines = written_lines(yours)
    start = first_use(yours)
    progress("Matching commits to the sessions that are still logged...")
    commands, mentions = logged_work(yours, extra_logs)
    links, covered = explained(yours, commands, mentions, db)
    rate = calibrate(db, links, yours, lines)

    traced = {c["repo"] for c in yours if c["claude"]}
    traced |= {c["repo"] for c in yours if c["root"] in claude_traces({c["root"] for c in yours})}
    todo = [c for c in yours if start is not None and start <= c["time"] < cutoff and c["hash"] not in covered]
    tagged = [c for c in todo if c["claude"]]
    likely = [c for c in todo if c["claude"] or c["repo"] in traced]

    def total(commits, per_line):
        code = sum(lines[c["hash"]][0] for c in commits)
        return {"lines": code, "tokens": round(code * per_line), "usd": round(code * per_line * rate["usd_per_token"], 2)}

    rows = []
    for c in sorted(likely, key=lambda c: c["time"]):
        code, prose, exts = lines[c["hash"]]
        if code or prose:
            tokens = code * rate["tokens_per_line"]
            # The hash lets combined computers count a commit once when several of them estimate it.
            rows.append({"hash": c["hash"], "time": int(c["time"]), "project": str(Path(c["root"])), "repo": c["repo"],
                         "tokens": round(tokens), "usd": round(tokens * rate["usd_per_token"], 4),
                         "lines": code, "docs": prose, "exts": exts})
    return {
        "made": int(now), "cutoff": int(cutoff), "first": int(min((r["time"] for r in rows), default=0)),
        "last": int(max((r["time"] for r in rows), default=0)), "authors": authors,
        "repositories": len({c["repo"] for c in likely}), "commits": len(likely),
        "rate": {k: (round(v, 9) if k == "usd_per_token" else round(v) if isinstance(v, float) else v) for k, v in rate.items()},
        "central": total(likely, rate["tokens_per_line"]),
        "low": total(tagged, rate["low"]),
        "high": total(todo, rate["high"]),
        "rows": rows,
    }


def save(result):
    tmp = data_dir() / "estimates.json.tmp"
    tmp.write_text(json.dumps(result, indent=1), encoding="utf-8")
    os.replace(tmp, data_dir() / "estimates.json")
