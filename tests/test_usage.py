"""Run with: python -m unittest discover tests"""
import contextlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))
from usage import estimate as from_git, report, scan
from usage.classify import guess
from usage.limits import WEEK, weeks
from usage.pricing import cost, normalise

NOW = int(time.time())


def stamp(seconds_ago):
    return time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(NOW - seconds_ago))


def reply(mid, out, ago=100, cwd="/home/me/proj", model="claude-opus-5-5", content=(), **usage):
    return {"type": "assistant", "sessionId": "s1", "cwd": cwd, "timestamp": stamp(ago), "uuid": f"{mid}-{out}",
            "message": {"id": mid, "model": model, "content": list(content),
                        "usage": {"input_tokens": 10, "output_tokens": out, **usage}}}


def call(tid, name, **args):
    return {"type": "tool_use", "id": tid, "name": name, "input": args}


def result(tid, error=False, **detail):
    return {"type": "user", "sessionId": "s1", "cwd": "/home/me/proj", "timestamp": stamp(90),
            "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": tid, "is_error": error, "content": ""}]},
            **({"toolUseResult": detail} if detail else {})}


class Logs(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.logs = self.dir / "projects"
        saved = {k: os.environ.get(k) for k in ("CLAUDE_DASHBOARD_HOME",)}
        os.environ["CLAUDE_DASHBOARD_HOME"] = str(self.dir / "home")
        self.addCleanup(lambda: [os.environ.pop(k, None) if v is None else os.environ.update({k: v}) for k, v in saved.items()])
        folders = scan.log_folders
        scan.log_folders = lambda extra=(): [self.logs]
        self.addCleanup(setattr, scan, "log_folders", folders)
        self.db = scan.connect()
        self.addCleanup(self.db.close)

    def write(self, records, name="-home-me-proj/s1.jsonl"):
        path = self.logs / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")
        return path

    def edits(self):
        return self.db.execute("SELECT ext, kind, added, removed, scratch FROM edits ORDER BY id").fetchall()

    def test_streamed_reply_counts_once_at_its_final_size(self):
        self.write([reply("m1", 5), reply("m1", 400), reply("m1", 80), reply("m2", 7)])
        scan.scan(self.db)
        self.assertEqual(self.db.execute("SELECT id, out FROM messages ORDER BY id").fetchall(), [("m1", 400), ("m2", 7)])

    def test_forked_session_does_not_double_count(self):
        self.write([reply("m1", 400)])
        self.write([{**reply("m1", 400), "sessionId": "s2"}], "-home-me-proj/s2.jsonl")
        scan.scan(self.db)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM messages").fetchone(), (1,))

    def test_history_survives_deleted_log(self):
        path = self.write([reply("m1", 400)])
        self.assertEqual(scan.scan(self.db), 1)
        self.assertEqual(scan.scan(self.db), 0)
        path.unlink()
        scan.scan(self.db)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM messages").fetchone(), (1,))

    def test_lines_from_diff_and_from_helper_agents(self):
        self.write([
            reply("m1", 5, content=[call("t1", "Edit", file_path="/p/a.py", old_string="x", new_string="y")]),
            result("t1", structuredPatch=[{"lines": ["-x", "+y", "+z", " same"]}]),
            reply("m2", 5, content=[call("t2", "Edit", file_path="/p/b.py", old_string="a\nb", new_string="a\nc\nd")]),
            result("t2"),
            reply("m3", 5, content=[call("t3", "Write", file_path="/p/n.md", content="one\ntwo\n")]),
            result("t3"),
            reply("m4", 5, content=[call("t4", "Write", file_path="/p/n.md", content="one\ntwo\nthree\n")]),
            result("t4"),
            reply("m5", 5, content=[call("t5", "Write", file_path="/p/failed.py", content="one")]),
            result("t5", error=True)])
        scan.scan(self.db)
        self.assertEqual(self.edits(), [(".py", "code", 2, 1, 0), (".py", "code", 2, 1, 0), (".md", "docs", 2, 0, 0), (".md", "docs", 1, 0, 0)])

    def test_files_written_through_the_shell(self):
        command = "T=/tmp/work\ncat > src/a.py <<'EOF'\nx = 1\ny = 2\nEOF\ncat <<EOF > \"$T/b.py\"\nz\nEOF\npython - <<'E'\nprint(1)\nE"
        self.write([reply("m1", 5, content=[call("t1", "Bash", command=command)]), result("t1")])
        scan.scan(self.db)
        self.assertEqual(self.edits(), [(".py", "code", 2, 0, 0), (".py", "code", 1, 0, 1)])

    def test_unlogged_requests_are_added_once(self):
        state = {"type": "cost-state", "sessionId": "s1", "startTime": (NOW - 200) * 1000, "modelUsage": {
            "claude-opus-5-5[1m]": {"inputTokens": 60, "outputTokens": 500, "cacheReadInputTokens": 0}}}
        self.write([reply("m1", 400), state])
        scan.scan(self.db)
        os.utime(self.logs / "-home-me-proj/s1.jsonl", (NOW + 5, NOW + 5))
        scan.scan(self.db)
        self.assertEqual(self.db.execute("SELECT SUM(inp), SUM(out), COUNT(*) FROM messages").fetchone(), (60, 500, 2))

    def test_report_and_type_override(self):
        self.write([reply("m1", 1_000_000, cwd="/home/me/proj/deep/er", cache_read_input_tokens=1_000_000), reply("m2", 5, model="claude-new-9")])
        self.write([reply("m3", 5, cwd="/home/me/proj")], "-home-me-proj/s3.jsonl")
        scan.scan(self.db)
        data = report.build(self.db)
        self.assertEqual([p["path"] for p in data["projects"]], ["/home/me/proj"])
        self.assertAlmostEqual(sum(r[8] for r in data["usage"]), 20.20014, places=3)
        self.assertEqual(list(data["unpriced"]), ["claude-new-9"])
        report.save_settings({"types": {"/home/me/proj": "firmware"}})
        self.assertEqual(report.build(self.db)["projects"][0]["type"], "firmware")
        for bad in ({"types": {"x": "nope"}}, {"plan_price": -1}, {"plan_price": "5"}, {"other": 1},
                    {"reading": {"percent": 150, "resets_at": NOW + 60}}, {"reading": {"percent": 10, "resets_at": NOW - 60}},
                    {"reading": {"percent": 10, "fable": 101, "resets_at": NOW + 60}}, {"reading": {"fable": 5, "resets_at": NOW + 60}}):
            with self.assertRaises(ValueError, msg=bad):
                report.save_settings(bad)

    def test_report_keeps_estimates_apart(self):
        self.write([reply("m1", 1000)])
        scan.scan(self.db)
        rows = [{"time": NOW - 40 * 86400, "project": "/home/me/old", "tokens": 5000, "usd": 2.5, "lines": 100, "docs": 10,
                 "exts": {".v": 100}}, {"time": "bad", "project": "/home/me/old"}]
        path = scan.data_dir() / "estimates.json"
        path.write_text(json.dumps({"rows": rows, "commits": 1, "rate": {"measured": True}}), encoding="utf-8")
        data = report.build(self.db)
        [[_, project, tokens, usd, lines, docs, _]] = data["estimated"]
        self.assertEqual((data["projects"][project]["path"], tokens, usd, lines, docs), ("/home/me/old", 5000, 2.5, 100, 10))
        self.assertEqual(data["projects"][project]["guess"], "firmware")  # from the estimated file types
        self.assertTrue(data["estimate"]["measured"])
        path.write_text("not json", encoding="utf-8")
        data = report.build(self.db)
        self.assertEqual((data["estimated"], data["estimate"]), ([], None))

    @unittest.skipUnless(shutil.which("git"), "needs git")
    def test_estimate_from_git(self):
        for name, stub in (("first_use", lambda commits: 0), ("claude_traces", lambda roots: set())):
            self.addCleanup(setattr, from_git, name, getattr(from_git, name))
            setattr(from_git, name, stub)
        repo = self.dir / "work" / "proj"
        repo.mkdir(parents=True)

        def git(*args, when=None):
            env = {**os.environ, **({"GIT_AUTHOR_DATE": f"@{when} +0000", "GIT_COMMITTER_DATE": f"@{when} +0000"} if when else {})}
            subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, env=env)

        def commit(name, lines, days_ago, message="Work", author="Me <me@example.com>"):
            (repo / name).write_text("x\n" * lines, encoding="utf-8")
            git("add", name)
            git("commit", "-q", "-m", message, f"--author={author}", when=NOW - days_ago * 86400)

        git("init", "-q")
        git("config", "user.name", "Me")
        git("config", "user.email", "me@example.com")
        commit("tagged.py", 120, 90, "Work\n\nCo-Authored-By: Claude <noreply@anthropic.com>")
        commit("plain.py", 80, 80)                                    # same repository, so probably Claude too
        commit("theirs.py", 70, 75, author="Other <other@example.com>")  # someone else's
        commit("logged.py", 1200, 70)                                 # made in a session that is still logged
        commit("recent.py", 60, 5)                                    # young enough that its log would still exist
        self.write([reply("m1", 120_000, ago=70 * 86400 + 30, cwd=str(repo), content=[call("t1", "Bash", command="git commit -m Work")])])
        scan.scan(self.db)

        result = from_git.estimate(self.db, [self.dir / "work"], ["Me"], now=NOW, progress=lambda *_: None)
        self.assertTrue(result["rate"]["measured"])
        self.assertEqual(result["rate"]["tokens_per_line"], 100)  # 120,010 tokens for 1,200 lines
        self.assertEqual([r["lines"] for r in result["rows"]], [120, 80])
        self.assertEqual([result[k]["lines"] for k in ("low", "central", "high")], [120, 200, 200])
        self.assertEqual(result["central"]["tokens"], 20_002)


    def test_temporary_folders_count_toward_the_session_project(self):
        self.write([reply("m1", 5), reply("m2", 5),
                    reply("m3", 7, cwd="/tmp/claude-1000/-home-me-proj/s1/scratchpad/fig1"),
                    reply("m4", 7, cwd="/tmp/claude-1000/-home-me-proj/s1/scratchpad/fig1",
                          content=[call("t1", "Write", file_path="/tmp/x/a.py", content="one")]), result("t1")])
        only = [{**reply("m5", 9, cwd="/home/me/tmp/trial"), "sessionId": "s2"}]
        self.write(only, "-home-me-tmp-trial/s2.jsonl")
        scan.scan(self.db)
        data = report.build(self.db)
        output = {}
        for row in data["usage"]:
            path = data["projects"][row[1]]["path"]
            output[path] = output.get(path, 0) + row[5]
        self.assertEqual(output, {"/home/me/proj": 24, "/home/me/tmp/trial": 9})

    def test_what_is_temporary(self):
        for path in ("/tmp", "/tmp/a", "/private/tmp/claude-501/x", "/var/folders/ab/cd/T/x", "C:/tmp", r"C:\Users\me\AppData", "~/AppData", r"D:\x\scratchpad"):
            self.assertTrue(report.is_temporary(path), path)
        for path in ("/home/me/temperature", "~/Desktop/tmp-analysis", r"C:\Users\me\AppData\Roaming\tool", "Sessions without a folder"):
            self.assertFalse(report.is_temporary(path), path)


class Projects(unittest.TestCase):
    def test_subfolders_worktrees_and_containers(self):
        find = report.project_finder([r"C:\Users\me\Desktop", r"C:\Users\me\Desktop\optics", r"E:\My model"])
        for cwd, expected in {
            r"C:\Users\me\Desktop\optics\src": r"C:\Users\me\Desktop\optics",
            r"c:\Users\me\Desktop\optics\.claude\worktrees\abc\src": r"c:\Users\me\Desktop\optics",
            r"C:\Users\me\Desktop\other\x": r"C:\Users\me\Desktop\other",
            r"C:\Users\me\Desktop": r"C:\Users\me\Desktop",
            r"E:\My model\analysis\rf": r"E:\My model",
        }.items():
            self.assertEqual(find(cwd), expected)
        self.assertEqual(scan.root_of(r"E:\My model\analysis", "E--My-model"), r"E:\My model")

    def test_guess(self):
        self.assertEqual(guess("low-frequency-amplifier", [], [], {".kicad_sch": 50}), "hardware")
        self.assertEqual(guess("spin-controller", [], ["firmware"], {".v": 80, ".py": 20}), "firmware")
        self.assertEqual(guess("misc", [], [], {}), "writing")


class Estimates(unittest.TestCase):
    def test_lines_skip_copies_generated_files_and_repeats(self):
        commits = [
            {"hash": "a", "time": 1, "files": [("src/a.py", 100), ("_legacy/other/b.py", 500), ("data/wave.csv", 9000),
                                                ("notes.md", 20), ("big.py", 5000)]},
            {"hash": "b", "time": 2, "files": [("copy/a.py", 100), ("small.py", 10), ("x/small.py", 10)]},
        ]
        self.assertEqual(from_git.written_lines(commits), {"a": (100, 20, {".py": 100}), "b": (20, 0, {".py": 20})})

    def test_extra_authors_add_to_the_usual_ones(self):
        with mock.patch.object(from_git, "my_identities", return_value=["Me", "me@home"]), \
                mock.patch.object(from_git, "find_repos", return_value=[]), \
                mock.patch.object(from_git, "logged_work", return_value=([], [])), \
                mock.patch.object(from_git, "calibrate", return_value={"tokens_per_line": 1, "usd_per_token": 1, "low": 1, "high": 1}), \
                mock.patch.object(from_git, "data_dir", return_value=Path("no such folder")), \
                contextlib.closing(sqlite3.connect(":memory:")) as db:
            db.execute("CREATE TABLE messages (ts, cwd)")
            result = from_git.estimate(db, [], ["me@work", "Me"], progress=lambda *_: None)
        self.assertEqual(result["authors"], ["Me", "me@home", "me@work"])

    def test_only_real_commits_link_a_session(self):
        for command in ('git add . && git commit -qm x', 'git -C "C:/a b/repo" commit -m x', "git -c user.name=me commit"):
            self.assertTrue(from_git._COMMIT_COMMAND.search(command), command)
        for command in ('re.compile(r"git (?:-C \\S+ )?commit")', 'git log --format=commit', 'echo git and commit',
                        'python dashboard.py --estimate-from-git commit'):
            self.assertFalse(from_git._COMMIT_COMMAND.search(command), command)

    def test_paths_compare_across_shells(self):
        self.assertEqual(from_git.path_key("/c/Users/me/Proj/"), from_git.path_key(r"C:\Users\me\Proj"))
        self.assertEqual(from_git.path_key(r"C:\Users\me\Proj\.claude\worktrees\x"), "c:/users/me/proj")


class Money(unittest.TestCase):
    def test_matches_a_total_recorded_by_claude(self):
        # Figures from a real session's own cost record: $11.496494
        self.assertAlmostEqual(cost("claude-fable-5-2", 7087, 153732, 3980471, 356, 280679), 11.496494, places=5)

    def test_multipliers_and_names(self):
        self.assertAlmostEqual(cost("claude-opus-5-5", 1e6, 0, 0, 0, 0, fast=True, us=True), 8.8)
        self.assertAlmostEqual(cost("claude-haiku-5-5", 1e6, 0, 0, 0, 0, long_prompt=True), 0.5)
        self.assertIsNone(cost("claude-unknown", 1, 1, 1, 1, 1))
        for name, expected in {"claude-opus-4-5-20251101": "claude-opus-4-5", "us.anthropic.claude-opus-4-5-20251101-v1:0": "claude-opus-4-5",
                               "claude-sonnet-4-20250514": "claude-sonnet-4", "claude-opus-5-5[1m]": "claude-opus-5-5", "claude-opus-5": "claude-opus-5"}.items():
            self.assertEqual(normalise(name), expected)


class Limits(unittest.TestCase):
    end = 1_800_000_000

    def test_weeks_run_from_the_first_reading_to_now(self):
        found = weeks({str(self.end - 3 * WEEK): [80, 5], str(self.end): [14, 50]}, {str(self.end): [15, 60]}, self.end - 9)
        self.assertEqual([(w["percent"], w["fable"], w["read_at"]) for w in found], [(80, None, 5), (None, None, None), (None, None, None), (14, 15, 60)])
        self.assertTrue(all(w["end"] - w["start"] == WEEK for w in found))

    def test_current_week_without_a_reading(self):
        found = weeks({str(self.end): [14, 50]}, {}, self.end + 1)
        self.assertEqual([(w["end"], w["percent"]) for w in found], [(self.end, 14), (self.end + WEEK, None)])
        self.assertEqual(weeks({}, {}, self.end), [])

    def test_readings_of_one_week_are_never_added_up(self):
        # Two computers can note a slightly different reset time for the same week. The newest reading counts.
        found = weeks({str(self.end): [20, 50], str(self.end - 60): [40, 70]}, {}, self.end - 100)
        self.assertEqual([w["percent"] for w in found], [40])


if __name__ == "__main__":
    unittest.main()
