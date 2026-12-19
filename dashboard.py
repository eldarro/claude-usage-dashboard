#!/usr/bin/env python3
"""Claude usage dashboard. Run `python dashboard.py` and it opens in your browser."""
import argparse
import json
import os
import sys
import threading
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from usage import estimate, pool, report, scan

WEB = Path(__file__).parent / "web"
PAGES = {
    "/": ("index.html", "text/html"),
    "/app.js": ("app.js", "text/javascript"),
    "/style.css": ("style.css", "text/css"),
}
scan_lock = threading.Lock()
extra_folders = []


def progress(done, total):
    if sys.stdout is None:  # no console, as when a scheduled --sync runs with pythonw
        return
    if sys.stdout.isatty() or done == total:
        print(f"\rReading session logs: {done} of {total}", end="\n" if done == total else "", flush=True)


def current_data(change=None, online=True):
    """Apply a change if there is one, then return what the page shows."""
    with scan_lock:
        db = scan.connect()
        try:
            scan.scan(db, extra_folders, progress)
            if change:
                change(db)
            return pool.build(db, online) if pool.connected() else report.build(db)
        finally:
            db.close()


def upload():
    with scan_lock:
        if pool.connected():
            pool.go_online()


def change_settings(changes):
    if not pool.connected():
        report.save_settings(changes)
        return current_data()
    with scan_lock:
        pool.save_settings(changes)
    threading.Timer(1, upload).start()  # after the page has its answer
    return current_data(online=False)


def change_pool(changes):
    """Connect to a private repository, rename this computer or disconnect it."""
    if changes.get("disconnect"):
        return current_data(lambda db: pool.disconnect())
    if changes.get("repository"):
        return current_data(lambda db: pool.connect(db, changes["repository"], changes.get("name")))
    pool.rename_computer(changes.get("name"))
    return current_data()


ACTIONS = {"/api/settings": change_settings, "/api/pool": change_pool}


class Handler(BaseHTTPRequestHandler):
    def is_local(self):
        # Stops other websites from reaching this server through the browser.
        return (self.headers.get("Host") or "").rsplit(":", 1)[0] in ("127.0.0.1", "localhost")

    def reply(self, status, body, kind="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", f"{kind}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", "default-src 'self'; img-src data:; style-src 'self' 'unsafe-inline'")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = self.path.split("?")[0]
        if not self.is_local():
            self.reply(403, {"error": "Only available on this computer"})
        elif path in PAGES:
            name, kind = PAGES[path]
            self.reply(200, (WEB / name).read_bytes(), kind)
        elif path == "/api/data":
            self.reply(200, current_data())
        else:
            self.reply(404, {"error": "Not found"})

    def do_POST(self):
        if not self.is_local() or self.headers.get("Content-Type") != "application/json":
            return self.reply(403, {"error": "Not allowed"})
        if self.path not in ACTIONS:
            return self.reply(404, {"error": "Not found"})
        try:
            changes = json.loads(self.rfile.read(min(int(self.headers.get("Content-Length") or 0), 1_000_000)))
            if not isinstance(changes, dict):
                raise ValueError("Expected an object")
            answer = ACTIONS[self.path](changes)
        except ValueError as e:
            return self.reply(400, {"error": str(e)})
        self.reply(200, answer)

    def log_message(self, *args):
        pass


class Server(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows this option would let a second copy share the port unnoticed.
    allow_reuse_address = os.name != "nt"


def already_running(url):
    try:
        with urllib.request.urlopen(url, timeout=3) as r:
            return b"<title>Claude usage</title>" in r.read()
    except OSError:
        return False


def estimate_from_git(folders, authors):
    db = scan.connect()
    try:
        scan.scan(db, extra_folders, progress)
        result = estimate.estimate(db, folders, authors, extra_folders)
    finally:
        db.close()
    estimate.save(result)
    c, low, high = result["central"], result["low"], result["high"]
    if not result["rows"]:
        print("Found no commits of yours that the session logs don't already explain. Nothing to estimate.")
        return
    rate = result["rate"]
    print(f"\nEstimated from {result['commits']} commits in {result['repositories']} repositories:\n"
          f"  {c['lines']:,} lines of code, {c['tokens'] / 1e6:,.0f}M tokens, about ${c['usd']:,.0f} at API prices\n"
          f"  likely range ${low['usd']:,.0f} to ${high['usd']:,.0f}\n"
          f"  {rate['tokens_per_line']:,} tokens per committed line, "
          + ("measured on your logged sessions" if rate["measured"] else "a typical figure: no logged session committed enough code to measure it")
          + f"\nSaved in {scan.data_dir() / 'estimates.json'}. Start or refresh the dashboard to see it.")


def main():
    p = argparse.ArgumentParser(description="Dashboard of Claude usage on your computers.")
    p.add_argument("--port", type=int, default=8377)
    p.add_argument("--no-browser", action="store_true", help="don't open the browser")
    p.add_argument("--connect", metavar="OWNER/NAME", help="combine computers through this private GitHub repository")
    p.add_argument("--name", help="what to call this computer, used with --connect")
    p.add_argument("--sync", action="store_true", help="upload this computer's results and exit")
    p.add_argument("--logs", action="append", default=[], metavar="FOLDER",
                   help="also read session logs from this folder (can be repeated)")
    p.add_argument("--estimate-from-git", nargs="*", metavar="FOLDER",
                   help="estimate usage whose logs were deleted, from the git repositories in these folders "
                        "(default: your home folder), then exit")
    p.add_argument("--author", action="append", default=[], metavar="NAME_OR_EMAIL",
                   help="with --estimate-from-git: also count commits by this name or email as yours, "
                        "besides git's user.name and user.email (can be repeated)")
    args = p.parse_args()
    extra_folders.extend(args.logs)
    if args.estimate_from_git is not None:
        return estimate_from_git(args.estimate_from_git or [str(Path.home())], args.author)

    folders = scan.log_folders(extra_folders)
    if not folders:
        print("No Claude session logs found on this computer. Looked in ~/.claude/projects.\n"
              "If yours are elsewhere, add: --logs FOLDER")
    if args.connect:
        try:
            current_data(lambda db: pool.connect(db, args.connect, args.name, ask="terminal"))
        except ValueError as e:
            sys.exit(f"{e}.")
        print(f"Connected to {args.connect}.")
    if args.sync:
        if not pool.connected():
            sys.exit("This computer isn't connected to a repository yet. Use --connect OWNER/NAME first.")
        problem = current_data()["pool"]["problem"]
        sys.exit(f"Not uploaded. {problem}." if problem else None)
    url = f"http://localhost:{args.port}"
    try:
        server = Server(("127.0.0.1", args.port), Handler)
    except OSError:
        if not already_running(url):
            sys.exit(f"Port {args.port} is used by another program. Try: --port {args.port + 1}")
        print(f"The dashboard is already running: {url}")
        if not args.no_browser:
            webbrowser.open(url)
        return
    current_data()
    print(f"Dashboard: {url}\nPress Ctrl+C to stop.")
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
