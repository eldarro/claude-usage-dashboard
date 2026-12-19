"""Run with: python -m unittest discover tests"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))
from usage import merge, pool, report, scan

NOW = int(time.time())
REPO = "github.com/me/optics"


def setUpModule():
    """Keep the real data folder (settings, estimates) out of these tests."""
    global _home
    _home = tempfile.TemporaryDirectory()
    env = mock.patch.dict(os.environ, {"CLAUDE_DASHBOARD_HOME": _home.name})
    env.start()
    unittest.addModuleCleanup(env.stop)
    unittest.addModuleCleanup(_home.cleanup)


def computer(cid, projects, replies=(), edits=(), totals=(), sessions=None, settings=None):
    """replies: (id, seconds ago, session, project, output)"""
    return {
        "id": cid, "name": cid.upper(), "updated": NOW, "settings": settings or {}, "sessions": sessions or {},
        "projects": {k: {"path": p, "repository": r} for k, (p, r) in projects.items()},
        "replies": {i: (i, NOW - ago, s, p, "claude-opus-5-5", 0, out, 0, 0, 0, 0, 0, 0, 0) for i, ago, s, p, out in replies},
        "edits": {i: (i, NOW - ago, s, p, ".py", "code", n, 0, 0, "") for i, ago, s, p, n in edits},
        "totals": {(s, NOW - ago, "claude-opus-5-5"): (s, NOW - ago, NOW, "claude-opus-5-5", p, 0, out, 0, 0, 0, 0) for s, ago, p, out in totals},
    }


def combined(*computers):
    db, choices, groups, shared = merge.merge(list(computers))
    data = merge.build(db, merge.settings_for(choices, groups), list(computers), groups, shared)
    db.close()
    return data


def output(data, computer=None):
    return sum(r[5] for r in data["usage"] if computer is None or r[10] == computer)


class Sessions(unittest.TestCase):
    def test_session_continued_on_another_computer_counts_once(self):
        old = computer("old", {"p": ("~/optics", REPO)}, [("m1", 900, "s", "p", 10), ("m2", 800, "s", "p", 20)], [("t1", 850, "s", "p", 7)],
                       sessions={"s": ["First title", 1]})
        new = computer("new", {"q": ("~/optics", REPO)}, [("m1", 900, "s", "q", 10), ("m2", 800, "s", "q", 20), ("m3", 100, "s", "q", 400)],
                       [("t1", 850, "s", "q", 7), ("t2", 90, "s", "q", 5)], sessions={"s": ["Title I chose", 2]})
        for order in ((old, new), (new, old)):
            data = combined(*order)
            i = order.index(old)
            self.assertEqual((output(data), output(data, i), output(data, 1 - i)), (430, 30, 400))
            self.assertEqual(sum(e[4] for e in data["edits"]), 12)
            self.assertEqual(data["sessions"], ["Title I chose"])
            self.assertEqual(data["shared"], {"sessions": 1, "replies": 2})

    def test_shared_sessions_belong_to_the_computer_in_use_at_the_time(self):
        place = {"p": ("~/x", "")}
        main = computer("main", place, [("m0", 900, "r", "p", 1), ("m1", 800, "s", "p", 10)])
        copy = computer("copy", place, [("m1", 800, "s", "p", 10)])
        self.assertEqual(output(combined(main, copy), 1), 0)  # one session copied over
        old = computer("old", place, [("m0", 900, "r", "p", 1), ("m1", 800, "s", "p", 10)])
        new = computer("new", place, [("m0", 900, "r", "p", 1), ("m1", 800, "s", "p", 10), ("m2", 100, "t", "p", 100)])
        self.assertEqual(output(combined(new, old), 1), 11)  # everything moved to a new computer
        theirs = computer("theirs", {"p": ("C:/Users/me/x", "")}, [("m1", 800, "s", "p", 10)])
        self.assertEqual(output(combined(theirs, computer("mine", place, [("m1", 800, "s", "p", 10), ("m2", 700, "s", "p", 1)])), 0), 0)

    def test_session_run_over_ssh_stays_on_the_computer_that_ran_it(self):
        tmp = "/tmp/claude-1000/-home-me-daq/s/scratchpad/paper"
        replies = [("m1", 800, "s", "p", 10), ("m2", 700, "s", "p", 10), ("m3", 600, "s", "t", 5)]
        lab = computer("lab", {"p": ("~/daq", ""), "t": (tmp, "")}, replies)
        laptop = computer("laptop", {"p": ("/home/me/daq", ""), "t": (tmp, ""), "x": ("~/paper", "")}, [("m0", 900, "r", "x", 1), *replies[:1], replies[2]])
        data = combined(lab, laptop)
        self.assertEqual((output(data, 0), output(data, 1)), (25, 1))
        self.assertEqual(sorted(p["path"] for p in data["projects"]), ["~/daq", "~/paper"])
        self.assertEqual(sorted(m["path"] for m in data["matches"]), ["~/daq", "~/paper"])

    def test_half_written_copy_uses_the_complete_one(self):
        a = computer("a", {"p": ("~/x", "")}, [("m1", 900, "s", "p", 3)])
        b = computer("b", {"p": ("~/x", "")}, [("m1", 900, "s", "p", 300)])
        self.assertEqual(output(combined(a, b)), 300)

    def test_both_computers_running_the_same_session(self):
        a = computer("a", {"p": ("~/x", "")}, [("m0", 900, "s", "p", 1), ("a1", 500, "s", "p", 10)])
        b = computer("b", {"p": ("~/x", "")}, [("m0", 900, "s", "p", 1), ("b1", 500, "s", "p", 100)])
        data = combined(a, b)
        self.assertEqual((output(data), len(data["sessions"])), (111, 1))

    def test_running_totals(self):
        place = {"p": ("~/x", "")}
        # A copied total is not added twice, and replies missing from one copy are found in the other.
        a = computer("a", place, [("m1", 500, "s", "p", 100)], totals=[("s", 600, "p", 150)])
        b = computer("b", place, [("m1", 500, "s", "p", 100), ("m2", 400, "s", "p", 30)], totals=[("s", 600, "p", 150)])
        self.assertEqual(output(combined(a, b)), 150)
        # Work at the same time on another computer doesn't hide what is missing from this log.
        c = computer("c", place, [("m9", 400, "s", "p", 1000)])
        self.assertEqual(output(combined(a, c)), 1150)

    def test_one_computer_gives_the_same_figures_as_before(self):
        a = computer("a", {"p": ("~/x", "")}, [("m1", 500, "s", "p", 100), ("m2", 400, "z", "p", 9)], totals=[("s", 600, "p", 150)])
        self.assertEqual(output(combined(a)), 159)


def estimates(*rows):
    """rows: (commit hash, seconds ago, project, USD)"""
    return {"summary": {"central": {"usd": sum(r[3] for r in rows)}, "low": {"usd": 1}, "high": {"usd": 9}, "measured": True},
            "rows": [{"hash": h, "time": NOW - ago, "project": p, "tokens": 10, "usd": usd, "lines": 5, "docs": 0}
                     for h, ago, p, usd in rows]}


class Estimates(unittest.TestCase):
    def test_every_computers_estimate_counts_once(self):
        day = 86400
        a = computer("a", {"p": ("~/optics", REPO)}, [("m1", 100, "s", "p", 10)])
        a["estimates"] = estimates(("c1", 90 * day, "~/optics", 1.0),            # joins the project a has logged
                                   ("c2", 80 * day, "~/Desktop/new-thing", 2.0))  # only estimated: keeps its folder
        b = computer("b", {"q": ("~/code/optics", REPO)}, [("m2", 70 * day, "s2", "q", 10)])
        b["estimates"] = estimates(("c1", 90 * day, "~/code/optics", 1.0),       # a estimated it too
                                   ("c3", 70 * day + 60, "~/code/optics", 4.0))  # b logged work a minute later
        data = combined(a, b)
        rows = sorted((r[3], r[6], data["projects"][r[1]]["path"]) for r in data["estimated"])
        self.assertEqual([(usd, where) for usd, where, _ in rows], [(1.0, 0), (2.0, 0)])
        self.assertEqual(rows[0][2], data["projects"][data["usage"][0][1]]["path"])
        self.assertEqual(rows[1][2], "~/Desktop/new-thing")
        self.assertEqual((data["estimate"]["central"]["usd"], data["estimate"]["low"]["usd"]), (3.0, 1))

    def test_export_writes_home_as_tilde(self):
        home, folder = scan.data_dir(), scan.data_dir() / "out"
        folder.mkdir()
        self.addCleanup(shutil.rmtree, folder)
        rows = [{"hash": "c1", "time": NOW, "project": str(home / "optics"), "repo": "optics", "tokens": 1, "usd": 0.5,
                 "lines": 2, "docs": 0}]
        (home / "estimates.json").write_text(json.dumps({"rows": rows}), encoding="utf-8")
        self.addCleanup((home / "estimates.json").unlink)
        self.assertTrue(merge.export_estimates(folder, home))
        self.assertFalse(merge.export_estimates(folder, home))  # unchanged, so nothing to upload
        saved = json.loads((folder / "estimates.json").read_text(encoding="utf-8"))["rows"]
        self.assertEqual(saved, [{"hash": "c1", "time": NOW, "project": "~/optics", "tokens": 1, "usd": 0.5, "lines": 2, "docs": 0}])


class Matching(unittest.TestCase):
    def groups(self, *computers, choices=None):
        group = merge.match_projects(computers, choices or {})
        found = {}
        for (c, key), g in group.items():
            found.setdefault(g, set()).add(c + key)
        return sorted(map(sorted, found.values()))

    def test_repository_folder_and_name(self):
        a = computer("a", {"1": ("~/Desktop/optics", REPO), "2": ("~/OneDrive/trap", ""), "3": ("E:/Noise in Detectors", ""), "4": ("~/notes", "")})
        b = computer("b", {"1": ("/data/renamed", REPO), "2": ("~/onedrive/trap", ""), "3": ("~/code/noise-in_detectors", ""), "4": ("~/other", "")})
        self.assertEqual(self.groups(a, b), [["a1", "b1"], ["a2", "b2"], ["a3", "b3"], ["a4"], ["b4"]])

    def test_same_name_is_not_enough_when_unclear(self):
        a = computer("a", {"1": ("~/one/analysis", ""), "2": ("~/two/analysis", "")})
        b = computer("b", {"1": ("~/three/analysis", "")})
        self.assertEqual(self.groups(a, b), [["a1"], ["a2"], ["b1"]])
        a = computer("a", {"1": ("~/code/test", "github.com/me/test")}, [("m1", 9, "s", "1", 1)])
        b = computer("b", {"1": ("~/code/test", "github.com/lab/test")}, [("m2", 9, "z", "1", 1)])
        self.assertEqual(self.groups(a, b), [["a1"], ["b1"]])
        self.assertEqual(len(combined(a, b)["projects"]), 2)

    def test_choices_of_the_user(self):
        a = computer("a", {"1": ("~/x/draft", ""), "2": ("~/new name", "")})
        b = computer("b", {"1": ("~/y/draft", ""), "2": ("~/old-name", "")})
        self.assertEqual(self.groups(a, b), [["a1", "b1"], ["a2"], ["b2"]])
        choices = {"match/a:~/x/draft": ["a:~/x/draft", 5], "match/b:~/y/draft": ["b:~/y/draft", 5],
                   "match/a:~/new name": ["n", 5], "match/b:~/old-name": ["n", 5]}
        self.assertEqual(self.groups(a, b, choices=choices), [["a1"], ["a2", "b2"], ["b1"]])

    def test_settings_newest_wins_and_follow_the_project(self):
        a = computer("a", {"1": ("~/optics", REPO)}, [("m1", 9, "s", "1", 1)], settings={"types/" + REPO: ["software", 10], "plan_price": [100, 9]})
        b = computer("b", {"1": ("/d/optics2", REPO)}, [("m2", 9, "z", "1", 1)], settings={"types/" + REPO: ["hardware", 20], "plan_price": [None, 5]})
        data = combined(a, b)
        self.assertEqual([p["type"] for p in data["projects"]], ["hardware"])
        self.assertEqual(data["settings"]["plan_price"], 100)

    def test_repository_names_carry_no_secrets(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".git").mkdir()
            for url in ("https://me:ghp_secret@github.com/Me/Optics.git", "git@github.com:me/optics.git", "ssh://git@github.com/me/optics", "https://github.com/me/optics/"):
                (Path(tmp) / ".git/config").write_text(f'[core]\n\tbare = false\n[remote "origin"]\n\turl = {url}\n\tfetch = x\n')
                self.assertEqual(merge.repository(tmp), REPO)

    def test_home_folder(self):
        self.assertEqual(merge.short_path(r"C:\Users\Me\Desktop\x", r"c:\users\me"), "~/Desktop/x")
        self.assertEqual(merge.short_path(r"C:\Users\Megan\x", r"C:\Users\Me"), "C:/Users/Megan/x")
        self.assertEqual(merge.short_path("/home/me", "/home/me"), "~")


class Addresses(unittest.TestCase):
    def test_only_github_repositories_reach_git(self):
        for text in ("me/data", " https://github.com/me/data.git ", "https://github.com/me/data/"):
            self.assertEqual(pool.parse(text), ("me/data", "https://github.com/me/data.git"))
        self.assertEqual(pool.parse("git@github.com:me/data.git")[1], "git@github.com:me/data.git")
        for text in ("", None, "data", "--upload-pack=x/y", "ext::sh -c x/y", "https://evil.example/me/data", "me/../x", "me/..",
                     "https://token@github.com/me/data", "file:///tmp/x", "me/data\n--x"):
            with self.assertRaises(ValueError, msg=text):
                pool.parse(text)

    def test_uploads_only_when_github_hides_the_page(self):
        def error(code):
            return mock.patch("urllib.request.urlopen", side_effect=urllib.error.HTTPError("", code, "", {}, None))
        with error(404):
            pool.check_private("me/data")
        with error(500), self.assertRaisesRegex(ValueError, "didn’t confirm"):
            pool.check_private("me/data")
        with mock.patch("urllib.request.urlopen", side_effect=OSError), self.assertRaisesRegex(ValueError, "reach"):
            pool.check_private("me/data")
        with mock.patch("urllib.request.urlopen"), self.assertRaisesRegex(ValueError, "is public"):
            pool.check_private("me/data")


class TwoComputers(unittest.TestCase):
    """Two home folders and one shared repository, all on this disk."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True) if sys.version_info >= (3, 10) else tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.remote = self.dir / "remote.git"
        subprocess.run(["git", "init", "-q", "--bare", str(self.remote)], check=True)
        self.private = mock.Mock()
        for target, value in ((("parse"), lambda r: ("me/data", str(self.remote))), ("check_private", self.private)):
            patch = mock.patch.object(pool, target, value)
            patch.start()
            self.addCleanup(patch.stop)
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(pool._last.update, online=0, problem=None, groups={}, settings={})

    def at(self, name):
        os.environ["CLAUDE_DASHBOARD_HOME"] = str(self.dir / name)
        pool._last.update(online=0, problem=None)
        db = scan.connect()
        self.addCleanup(db.close)
        return db

    def add(self, db, mid, out):
        db.execute("INSERT INTO messages VALUES(?,?,?,?,?,0,?,0,0,0,0,0,0,0)", (mid, NOW - 50, "s", "/srv/optics", "claude-opus-5-5", out))
        db.execute("INSERT OR IGNORE INTO roots VALUES('/srv/optics')")
        db.commit()

    def test_everything_arrives_on_both(self):
        a = self.at("a")
        self.add(a, "m1", 10)
        pool.connect(a, "me/data", "Laptop")
        b = self.at("b")
        self.add(b, "m1", 10)
        self.add(b, "m2", 500)
        pool.connect(b, "me/data", "Lab PC")
        data = pool.build(b)
        self.assertEqual((output(data), data["pool"]["problem"]), (510, None))
        self.assertEqual(sorted(c["name"] for c in data["computers"]), ["Lab PC", "Laptop"])
        pool.save_settings({"types": {"/srv/optics": "hardware"}, "plan_price": 100, "reading": {"percent": 20, "fable": 30, "resets_at": NOW + 5000}})
        self.assertIsNone(pool.go_online())
        a = self.at("a")  # has not seen the other upload yet, and has new results of its own
        self.add(a, "m3", 1000)
        data = pool.build(a)
        self.assertEqual((output(data), data["pool"]["problem"]), (1510, None))
        self.assertEqual((data["projects"][0]["type"], data["settings"]["plan_price"]), ("hardware", 100))
        pool.save_settings({"reading": {"percent": 25, "resets_at": NOW + 5000}})  # a later reading on this computer
        week, = pool.build(a, online=False)["limits"]
        self.assertEqual((week["percent"], week["fable"]), (25, 30))  # not 45: it is one limit for the whole account
        with self.assertRaises(ValueError):
            pool.save_settings({"types": {"/srv/unknown": "hardware"}})
        with self.assertRaises(ValueError):
            pool.save_settings({"plan_price": -5})

    def test_separate_combine_and_undo(self):
        dbs = {}
        for name in "abc":
            dbs[name] = self.at(name)
            self.add(dbs[name], "m" + name, 10)
            pool.connect(dbs[name], "me/data", name)
        db = dbs["c"]
        db.execute("INSERT INTO messages SELECT 'other', ts, session, '/srv/trap', model, 0,1,0,0,0,0,0,0,0 FROM messages")
        db.execute("INSERT INTO roots VALUES('/srv/trap')")
        db.commit()

        def after(**match):
            if match:
                pool.save_settings({"match": match})
            return sorted((len(m["members"]), m["why"]) for m in pool.build(db)["matches"])
        start = [(1, "Same folder"), (3, "Same folder")]
        self.assertEqual(after(), start)
        self.assertEqual(after(separate=["/srv/optics"]), [(1, "Same folder")] + [(1, "Your choice")] * 3)
        self.assertEqual(after(reset=["/srv/optics"]), start)
        self.assertEqual(after(combine=["/srv/optics", "/srv/trap"]), [(4, "Your choice")])
        self.assertEqual(after(reset=["/srv/trap"]), start)

    def test_two_uploads_at_the_same_moment(self):
        a, b = self.at("a"), None
        self.add(a, "m1", 10)
        pool.connect(a, "me/data", "Laptop")
        b = self.at("b")
        pool.connect(b, "me/data", "Lab PC")
        self.add(b, "m2", 20)
        pool.save_results(b)
        self.at("a")
        self.add(a, "m3", 30)
        pool.save_results(a)
        real, raced = pool.git, []

        def git(*args, **kw):
            if args[0] == "push" and not raced:  # the other computer gets in first
                raced.append(1)
                here = os.environ["CLAUDE_DASHBOARD_HOME"]
                os.environ["CLAUDE_DASHBOARD_HOME"] = str(self.dir / "b")
                pool.sync()
                os.environ["CLAUDE_DASHBOARD_HOME"] = here
            return real(*args, **kw)
        with mock.patch.object(pool, "git", git):
            pool.sync()
        self.assertEqual(output(pool.build(a)), 60)

    def test_history_survives_a_lost_database(self):
        a = self.at("a")
        self.add(a, "m1", 10)
        pool.connect(a, "me/data", "Laptop")
        a.execute("DELETE FROM messages")
        a.commit()
        self.add(a, "m2", 5)
        self.assertEqual(output(pool.build(a)), 15)

    def test_reconnecting_and_recovering_from_an_old_copy(self):
        a = self.at("a")
        self.add(a, "m1", 10)
        pool.connect(a, "me/data", "Laptop")
        old = pool.git("rev-parse", "HEAD").stdout.strip()
        pool.disconnect()
        self.add(a, "m2", 20)
        pool.connect(a, "me/data", "Laptop")
        self.assertEqual(output(pool.build(a)), 30)
        pool.git("reset", "-q", "--hard", old)  # as if restored from a backup
        a.execute("DELETE FROM messages WHERE id='m2'")
        a.commit()
        self.add(a, "m3", 40)
        pool._last["online"] = 0
        self.assertRegex(pool.build(a)["pool"]["problem"], "out of date")
        data = pool.build(a)
        self.assertEqual((output(data), data["pool"]["problem"]), (70, None))

    def test_offline_still_shows_the_dashboard(self):
        a = self.at("a")
        self.add(a, "m1", 10)
        pool.connect(a, "me/data", "Laptop")
        self.add(a, "m2", 5)
        pool._last["online"] = 0
        self.private.side_effect = pool.Problem("Can’t reach GitHub")
        data = pool.build(a)
        self.assertEqual((output(data), data["pool"]["problem"]), (15, "Can’t reach GitHub"))

    def test_public_or_wrong_repository_is_refused(self):
        a = self.at("a")
        self.private.side_effect = pool.Problem("public")
        with self.assertRaises(ValueError):
            pool.connect(a, "me/data")
        self.assertFalse(pool.connected())
        self.private.side_effect = None
        work = self.dir / "work"
        subprocess.run(["git", "clone", "-q", str(self.remote), str(work)], check=True, stderr=subprocess.DEVNULL)
        (work / "main.py").write_text("x")
        run = ["git", "-C", str(work), "-c", "user.name=x", "-c", "user.email=x@localhost", "-c", "commit.gpgsign=false"]
        subprocess.run([*run, "add", "."], check=True)
        subprocess.run([*run, "commit", "-qm", "x"], check=True)
        subprocess.run([*run, "push", "-q", "origin", "HEAD"], check=True)
        with self.assertRaisesRegex(ValueError, "already holds other files"):
            pool.connect(a, "me/data")
        self.assertFalse(pool.connected())

    def test_nothing_is_committed_when_nothing_changed(self):
        a = self.at("a")
        self.add(a, "m1", 10)
        pool.connect(a, "me/data", "Laptop")
        before = pool.git("rev-parse", "HEAD").stdout
        pool._last["online"] = 0
        pool.build(a)
        self.assertEqual(pool.git("rev-parse", "HEAD").stdout, before)
        pool.disconnect()
        self.assertFalse(pool.folder().exists())


if __name__ == "__main__":
    unittest.main()
