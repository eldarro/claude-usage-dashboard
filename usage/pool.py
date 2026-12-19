"""Share results between computers through a private GitHub repository of the user's own.

The dashboard never sees a key or password: it runs Git, which uses the GitHub sign-in
already set up on the computer. Before every upload it checks that the repository is
private, and it uploads nothing if it can't tell.
"""
import json
import os
import platform
import re
import secrets
import shutil
import stat
import subprocess
import time
import urllib.error
import urllib.request

from . import merge, report
from .scan import data_dir

ONLINE_EVERY = 60  # seconds between exchanges with GitHub while the page is being refreshed
OWN_FILES = {".git", ".gitignore", ".gitattributes", "README.md", "LICENSE", "computers"}
README = """# Claude usage on my computers

[claude-usage-dashboard](https://github.com/eldarro/claude-usage-dashboard) saves its results here and combines them into one dashboard. Each computer has its own folder in `computers`.

**Keep this repository private.** It holds project folder names, session titles, and token and line counts. It doesn't hold messages or code.

- **Add a computer:** start the dashboard there, select **Combine computers** and enter the name of this repository.
- **Remove a computer:** disconnect it in the dashboard, then delete its folder here.
"""
_last = {"online": 0, "problem": None, "groups": {}, "settings": {}}


def folder():
    return data_dir() / "pool"


def connected():
    return (folder() / ".git").is_dir()


def this_computer():
    """The id stays the same for good, so a new host name doesn't look like a new computer."""
    path = data_dir() / "computer.json"
    me = merge.read_json(path, None)
    if not me:
        name = platform.node().split(".")[0] or "computer"
        me = {"id": re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") + "-" + secrets.token_hex(2), "name": name}
        merge.write(path, merge.to_json(me))
    return me


def rename_computer(name):
    name = " ".join(str(name or "").split())
    if len(name) > 60:
        raise ValueError("The computer name can have up to 60 characters")
    if name:
        merge.write(data_dir() / "computer.json", merge.to_json({**this_computer(), "name": name}))


# ---------------------------------------------------------------- Git and GitHub

def git(*args, cwd=None, ask=None, timeout=120):
    """Run Git. `ask` says how it may ask for a sign-in: not at all, in a "window" or in the "terminal"."""
    env = {**os.environ, "LC_ALL": "C", "GIT_TERMINAL_PROMPT": "1" if ask == "terminal" else "0"}
    if not ask:
        env["GCM_INTERACTIVE"] = "never"
    if ask != "terminal":
        env.setdefault("GIT_SSH_COMMAND", "ssh -o BatchMode=yes")
    try:
        return subprocess.run(
            ["git", "-c", "core.autocrlf=false", "-c", "commit.gpgsign=false", "-c", "user.name=Claude usage dashboard",
             "-c", "user.email=dashboard@localhost", *args],
            cwd=str(cwd or folder()), env=env, timeout=300 if ask else timeout, encoding="utf-8", errors="replace",
            stdin=None if ask == "terminal" else subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except subprocess.TimeoutExpired:
        raise Problem("Git took too long to answer")
    except FileNotFoundError:
        raise Problem("Git isn’t installed on this computer. Get it from https://git-scm.com, then try again")


class Problem(ValueError):
    """Something the user can act on, in words for the page."""


def parse(repository):
    """(web name, address for Git) from 'owner/name' or a GitHub address. Nothing else is passed on to Git."""
    m = re.match(r"(https://github\.com/|git@github\.com:|ssh://git@github\.com/)?([A-Za-z0-9][A-Za-z0-9-]*)/"
                 r"([\w.-]+?)(?:\.git)?/?$", str(repository or "").strip(), re.A)
    if not m or m[3] in (".", ".."):
        raise Problem("Enter the repository as owner/name, for example your-name/pooled-claude-usage")
    name = f"{m[2]}/{m[3]}"
    ssh = "git@" in (m[1] or "")
    return name, f"git@github.com:{name}.git" if ssh else f"https://github.com/{name}.git"


def check_private(name):
    """Ask GitHub for the page without signing in. Only a page that strangers can't see is private."""
    request = urllib.request.Request(f"https://github.com/{name}", method="HEAD")
    try:
        with urllib.request.urlopen(request, timeout=15):
            pass
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return
        raise Problem(f"GitHub didn’t confirm that {name} is private (error {e.code}), so nothing was uploaded")
    except OSError:
        raise Problem("Can’t reach GitHub")
    raise Problem(f"{name} is public, so nothing was uploaded. Make it private in the repository’s settings on GitHub")


def explain(result, name):
    text = re.sub(r"//[^/@\s]+@", "//", result.stderr.strip())
    if re.search(r"not found|403|denied|could not read|authentication|terminal prompts|cannot prompt", text, re.I):
        return (f"Git can’t open {name} on GitHub. Check the name, and that Git on this computer is signed in "
                "to a GitHub account that can change it")
    if re.search(r"could not resolve|unable to access|timed out|connection", text, re.I):
        return "Can’t reach GitHub"
    return "Git reported: " + (text.splitlines() or ["unknown error"])[-1][:200]


def remove(path):
    if path.exists():
        for file in path.rglob("*"):
            if file.is_file():
                os.chmod(str(file), stat.S_IREAD | stat.S_IWRITE)  # Git's read-only files can't be deleted on Windows
        shutil.rmtree(str(path))


def repository_name():
    return parse(git("config", "--get", "remote.origin.url").stdout.strip())[0]


def sync(ask=None):
    """Commit this computer's folder and exchange commits with GitHub. Raises Problem if that fails."""
    name = repository_name()
    git("add", "--all", "--", ".", ":!*.tmp")
    if git("diff", "--cached", "--quiet").returncode:
        done = git("commit", "--quiet", "-m", f"Update {this_computer()['name']}")
        if done.returncode:
            raise Problem(explain(done, name))
    check_private(name)
    branch = git("symbolic-ref", "--short", "HEAD").stdout.strip()
    for _ in range(4):  # another computer may upload between the two steps
        got = git("fetch", "--quiet", "origin", ask=ask)
        if got.returncode:
            raise Problem(explain(got, name))
        if not git("rev-parse", "--verify", "--quiet", f"origin/{branch}").returncode:
            moved = git("rebase", "--quiet", f"origin/{branch}")
            if moved.returncode:
                # Only an old copy of this computer's own folder can clash. Saving again adds back what is missing.
                git("rebase", "--abort")
                git("reset", "--quiet", "--hard", f"origin/{branch}")
                raise Problem("This computer’s copy was out of date and has been replaced. Refresh to upload again")
            if git("rev-parse", "HEAD").stdout == git("rev-parse", f"origin/{branch}").stdout:
                return
        sent = git("push", "--quiet", "origin", f"HEAD:refs/heads/{branch}", ask=ask)
        if not sent.returncode:
            return
        if not re.search(r"rejected|fetch first|cannot lock ref", sent.stderr):
            break
    raise Problem(explain(sent, name))


# ---------------------------------------------------------------- what the dashboard calls

def connect(db, repository, name=None, ask="window"):
    """Link this computer to a private repository and upload its results."""
    web_name, address = parse(repository)
    rename_computer(name)
    check_private(web_name)
    fresh = data_dir() / "pool.new"
    remove(fresh)
    try:
        got = git("clone", "--quiet", "-c", "core.autocrlf=false", address, str(fresh), cwd=data_dir(), ask=ask)
        if got.returncode:
            raise Problem(explain(got, web_name))
        others = sorted(p.name for p in fresh.iterdir() if p.name not in OWN_FILES)
        if others:
            raise Problem(f"{web_name} already holds other files, such as {others[0]}. Use a new, empty repository")
        if git("rev-parse", "--verify", "--quiet", "HEAD", cwd=fresh).returncode:
            git("symbolic-ref", "HEAD", "refs/heads/main", cwd=fresh)
            git("reset", "--quiet", "--hard", "origin/main", cwd=fresh)  # does nothing in an empty repository
        if not (fresh / "README.md").exists():
            merge.write(fresh / "README.md", README)
    except Problem:
        remove(fresh)
        raise
    remove(folder())
    os.replace(str(fresh), str(folder()))
    try:
        save_results(db)
        sync(ask)
    except Problem:
        disconnect()
        raise
    _last.update(online=time.time(), problem=None)


def disconnect():
    """Forget the link on this computer. What it uploaded stays in the repository."""
    remove(folder())
    _last.update(online=0, problem=None)


def save_results(db):
    me = this_computer()
    merge.export(db, folder() / "computers" / me["id"], me["name"], report.load_settings())


def go_online(ask=None):
    try:
        sync(ask)
        _last.update(online=time.time(), problem=None)
    except Problem as e:
        _last["problem"] = str(e)
    return _last["problem"]


def build(db, online=True):
    """Save this computer's results, fetch the others and return the combined report."""
    save_results(db)
    if online and time.time() - _last["online"] > ONLINE_EVERY:
        go_online()
    computers, problems = [], [_last["problem"]]
    for path in sorted((folder() / "computers").iterdir()):
        if (path / "computer.json").exists():
            try:
                computers.append(merge.load(path))
            except ValueError as e:
                problems.append(f"{path.name} is left out: {e}")
    merged, choices, groups, shared = merge.merge(computers)
    try:
        settings = merge.settings_for(choices, groups)
        _last.update(groups=groups, settings=settings)
        data = merge.build(merged, settings, computers, groups, shared)
    finally:
        merged.close()
    data["pool"] = {"repository": repository_name(), "this": this_computer()["id"], "online": int(_last["online"]),
                    "problem": ". ".join(filter(None, problems)) or None}
    return data


def save_settings(changes):
    """Save changed settings in this computer's folder, where the other computers pick them up."""
    changes, now, entries = dict(changes), int(time.time()), {}
    by_path = {g["path"]: g for g in _last["groups"].values()}

    def identities(path, which="identities"):
        if not isinstance(path, str) or path not in by_path:
            raise ValueError("That project is no longer in the list. Refresh the page and try again")
        return by_path[path][which]

    for action, paths in (changes.pop("match", None) or {}).items():
        if action not in ("combine", "separate", "reset") or not isinstance(paths, list):
            raise ValueError("Unknown way to match projects")
        found = [i for path in paths for i in identities(path, "undo" if action == "reset" else "identities")]
        for i in found:
            entries["match/" + i] = [{"combine": found[0], "separate": i, "reset": None}[action], now]
    result = report.apply_changes(_last["settings"], changes)
    for key, value in changes.items():
        if key == "types":
            entries.update({"types/" + i: [kind, now] for path, kind in value.items() for i in identities(path)})
        elif key == "reading":
            end = str(int(value["resets_at"]))
            entries.update({f"{name}/{end}": [result[name][end], now] for name in ("readings", "fable") if end in result[name]})
        else:
            entries[key] = [result[key], now]
    path = folder() / "computers" / this_computer()["id"] / "settings.json"
    merge.write(path, merge.to_json({**merge.read_json(path, {}), **entries}))
