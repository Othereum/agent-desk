"""python -m unittest discover -s tests"""

import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))

from agent_desk.core import DeskError
from agent_desk.view import code_fingerprint, desk_names, make_handler, resolve_root, start_server
from http.server import ThreadingHTTPServer
from helpers import child_env, git, init_repo, run, write_task


class Desks(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve() / "desk"
        self.app = self.root / "myapp"
        write_task(self.app, "261016-login", "로그인", status="in_progress")
        write_task(self.root / "other", "261016-x", "x", status="done")
        (self.root / "notes").mkdir()
        (self.root / "notes" / "a.md").write_text("x", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def test_desk_folder_shows_its_siblings_first(self):
        self.assertEqual(resolve_root(str(self.app), Path.cwd()), (self.root, "myapp"))
        self.assertEqual(desk_names(self.root, "myapp"), ["myapp", "other"])

    def test_folder_of_desks(self):
        self.assertEqual(resolve_root(str(self.root), Path.cwd()), (self.root, None))

    def test_folder_without_desks_is_an_error(self):
        with self.assertRaises(DeskError):
            resolve_root(str(self.root / "notes"), Path.cwd())

    def test_empty_current_desk_is_still_listed(self):
        (self.root / "new").mkdir()
        self.assertEqual(desk_names(self.root, "new"), ["new", "myapp", "other"])

    def test_registered_desk_of_the_repository(self):
        env = child_env(Path(self.tmp.name))
        repo = init_repo(env, Path(self.tmp.name) / "repo")
        git(env, repo, "config", "agent-desk.dir", self.app.as_posix())
        with mock.patch.dict("os.environ", env, clear=True):
            self.assertEqual(resolve_root(None, repo), (self.root, "myapp"))

    def test_unregistered_repository_is_an_error(self):
        env = child_env(Path(self.tmp.name))
        repo = init_repo(env, Path(self.tmp.name) / "repo")
        r = run(env, "view", "--no-open", cwd=repo)
        self.assertEqual(r.returncode, 1)
        self.assertIn("agent-desk.dir", r.stderr)


class Server(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve() / "desk"
        self.task = write_task(self.root / "myapp", "261016-login", "로그인", body="## 목표\n이메일 로그인\n")
        (self.task / "decisions.md").write_text("# 결정\n", encoding="utf-8")
        (self.task / "files").mkdir()
        (self.task / "files" / "trace.txt").write_text("evidence", encoding="utf-8")
        (self.root / "secret.txt").write_text("no", encoding="utf-8")
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.root, "myapp", "tok"))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def get(self, path: str) -> tuple[int, bytes]:
        try:
            with urllib.request.urlopen(self.base + path) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            with e:
                return e.code, e.read()

    def test_desks_and_task(self):
        code, body = self.get("/tok/api/desks")
        self.assertEqual(code, 200)
        data = json.loads(body)
        self.assertEqual(data["current"], "myapp")
        self.assertEqual(data["desks"][0]["tasks"][0]["title"], "로그인")
        code, body = self.get("/tok/api/task?desk=myapp&id=261016-login")
        task = json.loads(body)
        self.assertEqual(task["files"]["state.md"], "## 목표\n이메일 로그인\n")
        self.assertIsNone(task["files"]["log.md"])
        self.assertEqual(task["attachments"], ["trace.txt"])
        self.assertEqual(self.get("/tok/file?desk=myapp&id=261016-login&name=trace.txt"), (200, b"evidence"))

    def test_what_waits_on_the_user_in_open_tasks(self):
        body = ("## Open questions\n<!-- hint -->\n1. A or B?\n\n### More\n- C?\n\n"
                "## When convenient\n<!-- hint -->\n- try it\n\n## Links\n- x\n")
        write_task(self.root / "myapp", "261017-ask", body=body)
        write_task(self.root / "myapp", "261017-closed", status="done", body=body)
        tasks = {t["id"]: (t["questions"], t["convenient"])
                 for t in json.loads(self.get("/tok/api/desks")[1])["desks"][0]["tasks"]}
        self.assertEqual(tasks, {"261017-ask": ("1. A or B?\n\n### More\n- C?", "- try it"),
                                 "261017-closed": ("", ""), "261016-login": ("", "")})

    def test_places_count_per_status_and_parent(self):
        desk = self.root / "myapp"
        write_task(desk, "261017-second", status="todo", order="2.5")
        write_task(desk, "261017-first", status="todo", order="2")
        write_task(desk, "261017-unordered", status="todo")
        write_task(desk, "261017-held", status="on_hold", order="7")
        write_task(desk, "261017-child", status="todo", parent="261016-login", order="9")
        write_task(desk, "261017-orphan", status="todo", parent="261017-closed", order="3")
        write_task(desk, "261017-closed", status="done", order="1")
        tasks = json.loads(self.get("/tok/api/desks")[1])["desks"][0]["tasks"]
        self.assertEqual({t["id"]: t["rank"] for t in tasks if t["rank"]},
                         {"261017-first": 1, "261017-second": 2, "261017-orphan": 3, "261017-held": 1,
                          "261017-child": 1})

    def test_attachments_in_subfolders(self):
        (self.task / "files" / "shots" / "v2").mkdir(parents=True)
        (self.task / "files" / "shots" / "v2" / "a.png").write_bytes(b"png")
        task = json.loads(self.get("/tok/api/task?desk=myapp&id=261016-login")[1])
        self.assertEqual(task["attachments"], ["shots/v2/a.png", "trace.txt"])
        self.assertEqual(self.get("/tok/file?desk=myapp&id=261016-login&name=shots/v2/a.png"), (200, b"png"))
        self.assertEqual(self.get("/tok/file?desk=myapp&id=261016-login&name=shots/../trace.txt")[0], 404)

    def test_page_and_live_reads(self):
        code, body = self.get("/tok/")
        self.assertEqual(code, 200)
        self.assertNotIn(b"__POLL_MS__", body)
        (self.task / "log.md").write_text("# log\n", encoding="utf-8")
        task = json.loads(self.get("/tok/api/task?desk=myapp&id=261016-login")[1])
        self.assertEqual(task["files"]["log.md"], "# log\n")

    def test_refuses_wrong_token_and_paths_outside_the_desks(self):
        self.assertEqual(self.get("/other/api/desks")[0], 404)
        self.assertEqual(self.get("/api/desks")[0], 404)
        self.assertEqual(self.get("/tok/api/task?desk=..&id=desk")[0], 404)
        self.assertEqual(self.get("/tok/api/task?desk=myapp&id=..")[0], 404)
        self.assertEqual(self.get("/tok/file?desk=myapp&id=261016-login&name=../state.md")[0], 404)

    def test_ping_reports_the_code_fingerprint(self):
        self.assertEqual(self.get("/tok/api/ping"), (200, code_fingerprint().encode("ascii")))


class Start(unittest.TestCase):
    def test_detached_server_is_reused_and_restarts_at_the_same_address(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve() / "desk"
            write_task(root / "myapp", "261016-login", "로그인")
            procs = []
            with mock.patch("agent_desk.view.STATE_DIR", Path(tmp) / "state"):
                try:
                    url, proc = start_server(root, "myapp")
                    procs.append(proc)
                    with urllib.request.urlopen(url + "api/desks") as r:
                        self.assertEqual(json.loads(r.read())["desks"][0]["name"], "myapp")
                    self.assertEqual(start_server(root, "myapp"), (url, None))
                    proc.kill()
                    proc.wait()
                    again, proc = start_server(root, "myapp")
                    procs.append(proc)
                    self.assertIsNotNone(proc)
                    self.assertEqual(again, url)
                    with mock.patch("agent_desk.view.code_fingerprint", return_value="other code"):
                        replaced, new = start_server(root, "myapp")
                    procs.append(new)
                    self.assertIsNotNone(new)
                    self.assertEqual(replaced, url)
                    self.assertEqual(proc.wait(5), 0)
                finally:
                    for p in procs:
                        p.kill()
                        p.wait()


if __name__ == "__main__":
    unittest.main()
