"""python -m unittest discover -s tests"""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))

from agent_desk.desk import CONVENIENT_HEADINGS, QUESTIONS_HEADINGS
from agent_desk.hooks import display_path
from helpers import REPO, child_env, git, init_repo, run, session_start, write_task


class SessionStart(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.env = child_env(self.base)
        self.repo = init_repo(self.env, self.base / "myapp", branch="feature/login")
        self.desk = self.base / "desks" / "myapp"
        self.desk.mkdir(parents=True)
        git(self.env, self.repo, "config", "agent-desk.dir", self.desk.as_posix())

    def tearDown(self):
        self.tmp.cleanup()

    def context(self, cwd: Path | None = None) -> str | None:
        r, context = session_start(self.env, cwd or self.repo)
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stderr, "")
        return context

    def lines_with(self, context: str, prefix: str, task_id: str) -> list[str]:
        return [ln for ln in context.splitlines() if ln.startswith(prefix) and task_id in ln]

    def test_open_tasks_nested_under_parent(self):
        write_task(self.desk, "261016-auth", "인증", status="in_progress")
        write_task(self.desk, "261016-login", "로그인", status="todo", parent="261016-auth",
                   branches="[feature/login]")
        write_task(self.desk, "261016-done", "끝난 일", status="done")
        write_task(self.desk, "261016-orphan", "고아", status="on_hold", parent="261016-done")
        context = self.context()
        top = [ln for ln in context.splitlines() if ln.startswith("- ")]
        nested = [ln for ln in context.splitlines() if ln.startswith("  - ")]
        self.assertEqual([("261016-auth" in ln, "261016-orphan" in ln) for ln in top],
                         [(True, False), (False, True)])
        self.assertEqual(len(nested), 1)
        self.assertIn("261016-login", nested[0])
        self.assertNotIn("261016-done (", context)

    def test_listed_by_status_then_order_then_newest(self):
        write_task(self.desk, "261016-a", status="todo")
        write_task(self.desk, "261017-b", status="todo")
        write_task(self.desk, "261016-c", status="todo", order="10")
        write_task(self.desk, "261016-d", status="todo", order="2.5")
        write_task(self.desk, "261016-e", status="on_hold", order="1")
        write_task(self.desk, "261016-f", status="in_progress")
        write_task(self.desk, "261016-g", status="todo", order="soon")
        context = self.context()
        ids = [ln.split()[1] for ln in context.splitlines() if ln.startswith("- ")]
        self.assertEqual(ids, ["261016-f", "261016-d", "261016-c", "261017-b", "261016-g", "261016-a", "261016-e"])
        self.assertIn("Warning: 261016-g: order is not a number (soon)", context)

    def test_open_questions_are_marked(self):
        for lang in ("en", "ko"):
            template = (REPO / "templates" / lang / "state.md").read_text(encoding="utf-8")
            body = template.split("---\n", 2)[2]
            write_task(self.desk, f"261016-{lang}-empty", body=body)
            for name, headings in (("asked", QUESTIONS_HEADINGS), ("later", CONVENIENT_HEADINGS)):
                filled = "\n".join(ln + "\n- A or B?" if ln[3:] in headings else ln for ln in body.splitlines())
                self.assertIn("- A or B?", filled)
                write_task(self.desk, f"261016-{lang}-{name}", body=filled)
            context = self.context()
            self.assertIn("has open questions", self.lines_with(context, "- ", f"261016-{lang}-asked")[0])
            for name in ("empty", "later"):
                self.assertNotIn("open questions", self.lines_with(context, "- ", f"261016-{lang}-{name}")[0])

    def test_head_names_desk_and_branch(self):
        head = self.context().splitlines()[0]
        self.assertIn("myapp", head)
        self.assertIn("feature/login", head)
        self.assertIn("No open tasks.", self.context())

    def test_display_path_shortens_only_under_home(self):
        home = Path("/home/u") if sys.platform != "win32" else Path("C:/Users/u")
        with mock.patch.object(Path, "home", return_value=home):
            self.assertEqual(display_path(home / "a" / "b"), "~/a/b")
            self.assertEqual(display_path(home.parent / "other" / "b"),
                             (home.parent / "other" / "b").as_posix())

    def test_worktree_shares_registration(self):
        git(self.env, self.repo, "-c", "user.name=t", "-c", "user.email=t@example.com",
            "commit", "-q", "--allow-empty", "-m", "init")
        wt = self.base / "wt"
        git(self.env, self.repo, "worktree", "add", "-q", "-b", "fix/crash", str(wt))
        write_task(self.desk, "261016-crash", "크래시", branches="[fix/crash]")
        linked = self.lines_with(self.context(wt), "- ", "261016-crash")
        unlinked = self.lines_with(self.context(), "- ", "261016-crash")
        self.assertEqual(len(linked), 1)
        self.assertEqual(len(unlinked), 1)
        self.assertNotEqual(linked, unlinked)

    def test_default_branch_is_not_marked_current(self):
        write_task(self.desk, "261016-shared", "공용", branches="[main, feature/login]")
        git(self.env, self.repo, "-c", "user.name=t", "-c", "user.email=t@example.com",
            "commit", "-q", "--allow-empty", "-m", "init")
        git(self.env, self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        git(self.env, self.repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
        self.assertIn("on the current branch", self.lines_with(self.context(), "- ", "261016-shared")[0])
        git(self.env, self.repo, "checkout", "-q", "-b", "main")
        self.assertNotIn("on the current branch", self.lines_with(self.context(), "- ", "261016-shared")[0])

    def test_unreadable_and_stray_files_warn(self):
        bad = write_task(self.desk, "261016-bad")
        (bad / "state.md").write_text("---\ntitle: [a\n---\n", encoding="utf-8")
        write_task(self.desk, "261016-weird", status="started")
        ok = write_task(self.desk, "261016-ok")
        (ok / "state-PC2.md").write_text("x", encoding="utf-8")
        (self.desk / "261016-empty").mkdir()
        context = self.context()
        self.assertIn("Warning: 261016-bad: cannot read the state.md frontmatter", context)
        self.assertIn("Warning: 261016-weird: status is not one of", context)
        self.assertIn("Warning: 261016-empty: no state.md", context)
        self.assertIn("Warning: unexpected files in the 261016-ok folder (possibly sync conflict copies): state-PC2.md", context)
        self.assertNotIn("- 261016-bad", context)

    def test_long_state_of_an_open_task_warns(self):
        write_task(self.desk, "261016-long", body="가" * 8001)
        write_task(self.desk, "261016-short", body="가" * 7000)
        write_task(self.desk, "261016-closed", status="done", body="가" * 8001)
        context = self.context()
        self.assertIn("Warning: 261016-long: state.md is long", context)
        self.assertNotIn("Warning: 261016-short", context)
        self.assertNotIn("261016-closed", context)

    def test_missing_desk_folder(self):
        git(self.env, self.repo, "config", "agent-desk.dir", (self.base / "nowhere").as_posix())
        self.assertIn("points to does not exist", self.context())

    def test_legacy_desk_folder_asks_for_migrate(self):
        (self.desk / "tasks").mkdir()
        self.assertIn("`adesk migrate`", self.context())

    def test_unregistered_repo_is_silent(self):
        other = init_repo(self.env, self.base / "other")
        self.assertIsNone(self.context(other))

    def test_unregistered_repo_with_legacy_root_asks_for_migrate(self):
        other = init_repo(self.env, self.base / "other")
        legacy = self.base / "legacy"
        legacy.mkdir()
        (legacy / "desk.toml").write_text("schema_version = 3\n", encoding="utf-8")
        self.assertIn("`adesk migrate`", self.context(other))

    def test_not_a_repository_is_silent(self):
        plain = self.base / "plain"
        plain.mkdir()
        self.assertIsNone(self.context(plain))


class Entry(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = child_env(Path(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def test_event_of_an_older_hooks_json_is_ignored(self):
        r = run(self.env, "hook", "post-tool-use", stdin="{}")
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))

    def test_removed_command_explains(self):
        r = run(self.env, "focus", "261016-login")
        self.assertEqual(r.returncode, 2)
        self.assertIn("Edit the desk files directly", r.stderr)


if __name__ == "__main__":
    unittest.main()
