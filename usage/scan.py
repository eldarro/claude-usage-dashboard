"""Read Claude's session logs (JSONL) into a small SQLite file.

Four things about the logs shape this code:
  * One reply is written as several lines with the same message id and a growing
    token count. Only the largest count is real, so rows are keyed by message id.
  * Helper agents log their edits without a diff, so line counts fall back to the
    text of the edit itself.
  * Some requests (summaries, safety checks) never reach the log. Newer versions
    record their own running total, and the difference is added back.
  * Terminal sessions are deleted after 30 days by default, so rows stay in the
    database after their log file is gone.
"""
import difflib
import json
import os
import re
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

from .classify import file_kind, text_signals, title_signals
from .pricing import LONG_PROMPT, normalise

SCHEMA_VERSION = 1
SCHEMA = """
CREATE TABLE IF NOT EXISTS files(path TEXT PRIMARY KEY, size INTEGER, mtime REAL);
CREATE TABLE IF NOT EXISTS messages(
  id TEXT PRIMARY KEY, ts INTEGER, session TEXT, cwd TEXT, model TEXT,
  inp INTEGER, out INTEGER, cache_read INTEGER, write_5m INTEGER, write_1h INTEGER,
  searches INTEGER, fast INTEGER, us INTEGER, long_prompt INTEGER);
CREATE INDEX IF NOT EXISTS messages_session ON messages(session, ts);
CREATE TABLE IF NOT EXISTS edits(
  id TEXT PRIMARY KEY, ts INTEGER, session TEXT, cwd TEXT,
  ext TEXT, kind TEXT, added INTEGER, removed INTEGER, scratch INTEGER, signals TEXT);
CREATE TABLE IF NOT EXISTS sessions(id TEXT PRIMARY KEY, title TEXT, title_rank INTEGER, signals TEXT);
CREATE TABLE IF NOT EXISTS roots(path TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS totals(
  session TEXT, start INTEGER, end INTEGER, model TEXT, cwd TEXT,
  inp INTEGER, out INTEGER, cache_read INTEGER, write_5m INTEGER, write_1h INTEGER, searches INTEGER,
  PRIMARY KEY(session, start, model));
"""


def data_dir():
    d = Path(os.environ.get("CLAUDE_DASHBOARD_HOME") or Path.home() / ".claude-usage-dashboard")
    d.mkdir(parents=True, exist_ok=True)
    return d


def connect(path=None):
    db = sqlite3.connect(str(path or data_dir() / "usage.db"), timeout=60)
    db.executescript(SCHEMA)
    if db.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
        db.execute("DELETE FROM files")  # read every log again with the current rules
        db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    return db


def log_folders(extra=()):
    """Every folder on this computer that may hold Claude session logs."""
    home = Path.home()
    found = [Path(p) for p in extra]
    for p in filter(None, os.environ.get("CLAUDE_CONFIG_DIR", "").split(",")):
        found.append(Path(p.strip()) / "projects")
    found += [home / ".claude" / "projects", home / ".config" / "claude" / "projects"]
    # Cowork sessions in the desktop app each keep a .claude folder of their own.
    apps = [home / "Library/Application Support/Claude", home / ".config/Claude"]
    if os.environ.get("APPDATA"):
        apps.append(Path(os.environ["APPDATA"]) / "Claude")
    if os.environ.get("LOCALAPPDATA"):
        apps += (Path(os.environ["LOCALAPPDATA"]) / "Claude-Data").glob("*")
    for app in apps:
        found += (app / "local-agent-mode-sessions").glob("*/*/*/.claude/projects")
    unique = {}
    for p in found:
        if p.is_dir():
            unique.setdefault(os.path.normcase(str(p.resolve())), p)
    return list(unique.values())


# ---------------------------------------------------------------- line counts

def count_diff(old, new):
    a, b = old.splitlines(), new.splitlines()
    if len(a) * len(b) > 4_000_000:  # too slow to align; compare sizes instead
        return max(0, len(b) - len(a)), max(0, len(a) - len(b))
    added = removed = 0
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op != "equal":
            removed += i2 - i1
            added += j2 - j1
    return added, removed


_HEREDOC = re.compile(
    r"(?P<head>[^\n]*)<<-?[ \t]*(?P<q>['\"]?)(?P<tag>\w+)(?P=q)(?P<tail>[^\n]*)\n(?P<body>.*?)\n[ \t]*(?P=tag)(?=\s|$|\))", re.S)
_TARGET = re.compile(r"(?:(?<![0-9&])>{1,2}|\btee\b(?:\s+-a)?)\s*(\"[^\"]+\"|'[^']+'|[^\s<>|;&()]+)")
_ASSIGN = re.compile(r"(?:^|[\s;])(\w+)=(\"[^\"\n]*\"|'[^'\n]*'|[^\s;&|]+)")
_SCRATCH = re.compile(r"(^|[\\/])(tmp|temp|scratchpad)[\\/]|[\\/]\.claude[\\/](?!worktrees)", re.I)


def shell_writes(command):
    """Files written with `cat > file <<EOF`: yields (path, text)."""
    if "<<" not in command:
        return
    names = {k: v.strip("\"'") for k, v in _ASSIGN.findall(command)}
    for m in _HEREDOC.finditer(command):
        target = _TARGET.search(m["head"] + " " + m["tail"])
        if target:
            path = re.sub(r"\$\{?(\w+)\}?", lambda v: names.get(v[1], v[0]), target[1].strip("\"'"))
            if path != "/dev/null":
                yield path, m["body"]


def edits_from(name, args, result, previous):
    """(path, added, removed, new text) for each file one successful tool call changed."""
    if name in ("Bash", "PowerShell"):
        for path, body in shell_writes(args.get("command") or ""):
            yield path, len(body.splitlines()), 0, body
        return
    path = args.get("file_path") or args.get("notebook_path") or ""
    if name == "Write":
        text = args.get("content") or ""
    elif name == "MultiEdit":
        text = "\n".join(e.get("new_string") or "" for e in args.get("edits") or [])
    else:
        text = args.get("new_string") or args.get("new_source") or ""
    patch = result.get("structuredPatch") if isinstance(result, dict) else None
    if patch:
        lines = [l for hunk in patch for l in hunk.get("lines", ())]
        added, removed = sum(l[:1] == "+" for l in lines), sum(l[:1] == "-" for l in lines)
    elif name == "Write":
        added, removed = count_diff(previous.get(path, ""), text)
    elif name == "MultiEdit":
        pairs = [count_diff(e.get("old_string") or "", e.get("new_string") or "") for e in args.get("edits") or []]
        added, removed = sum(p[0] for p in pairs), sum(p[1] for p in pairs)
    else:
        added, removed = count_diff(args.get("old_string") or "", text)
    if name == "Write":
        previous[path] = text
    yield path, added, removed, text


# ---------------------------------------------------------------- projects

def encode(path):
    return re.sub(r"[^a-zA-Z0-9]", "-", path).lower()


def strip_worktree(path):
    return re.split(r"[\\/]\.claude[\\/]worktrees[\\/]", path)[0]


def parent(path):
    cut = max(path.rfind("/"), path.rfind("\\"))
    return path[:cut] if cut > 0 else ""


def root_of(cwd, folder):
    """The folder a session was opened in. Claude names each log folder after it."""
    p = cwd
    while p:
        if encode(p) == folder.lower():
            return strip_worktree(p)
        p = parent(p)
    return None


# ---------------------------------------------------------------- one log file

EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit", "Bash", "PowerShell"}
_WANTED = ('"assistant"', '"tool_result"', '-title"', '"cost-state"', '"role":"user"')


def epoch(stamp):
    return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()


def read_log(path, folder):
    messages, edits, titles, roots, totals = {}, {}, {}, set(), {}
    calls, previous, seen_cwd = {}, {}, set()
    session, cwd, ts = path.stem, "", 0
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            if not any(w in line for w in _WANTED):
                continue
            try:
                d = json.loads(line)
            except ValueError:
                continue  # a line still being written
            if not isinstance(d, dict):
                continue
            kind = d.get("type")
            session = d.get("sessionId") or session
            cwd = d.get("cwd") or cwd
            if isinstance(d.get("timestamp"), str):
                ts = epoch(d["timestamp"])
            if cwd and cwd not in seen_cwd:
                seen_cwd.add(cwd)
                root = root_of(cwd, folder)
                if root:
                    roots.add(root)
            if kind in ("custom-title", "ai-title"):
                title = d.get("customTitle") or d.get("aiTitle") or d.get("title")
                rank = 2 if kind == "custom-title" else 1
                if title and rank >= titles.get(session, ("", 0))[1]:
                    titles[session] = (title, rank)
            elif kind == "cost-state":
                for model, u in (d.get("modelUsage") or {}).items():
                    start = int((d.get("startTime") or 0) / 1000)
                    totals[session, start, normalise(model)] = (
                        session, start, int(ts) + 1, normalise(model), cwd,
                        u.get("inputTokens", 0), u.get("outputTokens", 0), u.get("cacheReadInputTokens", 0),
                        u.get("cacheCreationEphemeral5mInputTokens", 0),
                        u.get("cacheCreationEphemeral1hInputTokens", 0), u.get("webSearchRequests", 0))
            elif kind == "assistant":
                read_reply(d, session, cwd, int(ts), messages, calls)
            elif kind == "user":
                content = (d.get("message") or {}).get("content")
                for block in content if isinstance(content, list) else ():
                    if not isinstance(block, dict) or block.get("type") != "tool_result":
                        continue
                    call = calls.pop(block.get("tool_use_id"), None)
                    if not call or block.get("is_error"):
                        continue
                    for n, (file, added, removed, text) in enumerate(
                            edits_from(*call, d.get("toolUseResult"), previous)):
                        ext = os.path.splitext(file)[1].lower() or os.path.basename(file).lower()
                        edits[f"{block['tool_use_id']}:{n}"] = (
                            int(ts), session, cwd, ext, file_kind(ext), added, removed,
                            int(bool(_SCRATCH.search(file))), text_signals(text))
    return messages, edits, titles, roots, totals


def read_reply(d, session, cwd, ts, messages, calls):
    m = d.get("message") or {}
    for block in m.get("content") or ():
        if isinstance(block, dict) and block.get("type") == "tool_use" and block.get("name") in EDIT_TOOLS:
            calls[block["id"]] = (block["name"], block.get("input") or {})
    u, model = m.get("usage"), normalise(m.get("model"))
    if not u or model == "<synthetic>":
        return
    key = m.get("id") or d.get("uuid")
    out = u.get("output_tokens") or 0
    if key in messages and messages[key][5] > out:
        return
    inp, read = u.get("input_tokens") or 0, u.get("cache_read_input_tokens") or 0
    split, written = u.get("cache_creation") or {}, u.get("cache_creation_input_tokens") or 0
    hour = split.get("ephemeral_1h_input_tokens") or 0
    messages[key] = (
        ts, session, cwd, model, inp, out, read, max(0, written - hour), hour,
        (u.get("server_tool_use") or {}).get("web_search_requests") or 0,
        int(u.get("speed") == "fast"), int(u.get("inference_geo") == "us"),
        int(inp + read + written > LONG_PROMPT))


# ---------------------------------------------------------------- whole scan

def scan(db, extra=(), progress=None):
    """Read every log that changed since last time. Returns how many were read."""
    known = {p: (s, m) for p, s, m in db.execute("SELECT * FROM files")}
    todo = []
    for base in log_folders(extra):
        for path in base.rglob("*.jsonl"):
            try:
                st = path.stat()
            except OSError:
                continue
            if known.get(str(path)) != (st.st_size, st.st_mtime):
                todo.append((path, path.relative_to(base).parts[0], st))
    for i, (path, folder, st) in enumerate(todo, 1):
        if progress:
            progress(i, len(todo))
        try:
            messages, edits, titles, roots, totals = read_log(path, folder)
        except OSError as e:
            print(f"Could not read {path}: {e}", file=sys.stderr)
            continue
        with db:
            db.executemany(
                "INSERT INTO messages VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
                "inp=excluded.inp, out=excluded.out, cache_read=excluded.cache_read, write_5m=excluded.write_5m, "
                "write_1h=excluded.write_1h, searches=excluded.searches, long_prompt=excluded.long_prompt "
                "WHERE excluded.out > messages.out", [(k, *v) for k, v in messages.items()])
            db.executemany("INSERT OR IGNORE INTO edits VALUES(?,?,?,?,?,?,?,?,?,?)",
                           [(k, *v) for k, v in edits.items()])
            db.executemany(
                "INSERT INTO sessions VALUES(?,?,?,?) ON CONFLICT(id) DO UPDATE SET title=excluded.title, "
                "title_rank=excluded.title_rank, signals=excluded.signals WHERE excluded.title_rank >= title_rank",
                [(s, t, r, title_signals(t)) for s, (t, r) in titles.items()])
            db.executemany("INSERT OR IGNORE INTO roots VALUES(?)", [(r,) for r in roots])
            db.executemany("INSERT OR REPLACE INTO totals VALUES(?,?,?,?,?,?,?,?,?,?,?)", totals.values())
            db.execute("INSERT OR REPLACE INTO files VALUES(?,?,?)", (str(path), st.st_size, st.st_mtime))
    if todo:
        add_unlogged(db)
    return len(todo)


def add_unlogged(db):
    """Add requests that Claude counted in its own total but did not write to the log."""
    with db:
        db.execute("DELETE FROM messages WHERE id LIKE 'unlogged:%'")
        for session, start, end, model, cwd, *total in db.execute("SELECT * FROM totals").fetchall():
            logged = db.execute(
                "SELECT COALESCE(SUM(inp),0), COALESCE(SUM(out),0), COALESCE(SUM(cache_read),0), "
                "COALESCE(SUM(write_5m),0), COALESCE(SUM(write_1h),0), COALESCE(SUM(searches),0) "
                "FROM messages WHERE session=? AND model=? AND ts BETWEEN ? AND ?",
                (session, model, start, end)).fetchone()
            gap = [max(0, t - l) for t, l in zip(total, logged)]
            if any(gap):
                db.execute("INSERT INTO messages VALUES(?,?,?,?,?,?,?,?,?,?,?,0,0,0)",
                           (f"unlogged:{session}:{start}:{model}", end, session, cwd, model, *gap))
