"""Reading a desk folder: one folder per task, holding state.md (frontmatter: title, status,
parent, branches, order), decisions.md, log.md and files/."""

from __future__ import annotations

import re
from pathlib import Path

from .core import FILES_DIR, OPEN_STATUSES, CLOSED_STATUSES, TASK_FILES, DeskError, read_text
from .frontmatter import parse_frontmatter

STATUS_ORDER = ("in_progress", "todo", "on_hold")
# The headings of the state.md sections waiting on the user, in each template language.
QUESTIONS_HEADINGS = ("Open questions", "미해결 질문")
CONVENIENT_HEADINGS = ("When convenient", "편할 때 볼 것")
_COMMENT = re.compile(r"<!--.*?-->", re.S)


class Task:
    def __init__(self, dir: Path, meta: dict, error: str = "", state: str = ""):
        self.dir, self.meta, self.error = dir, meta, error
        self.state = state  # the text of state.md

    @property
    def id(self) -> str:
        return self.dir.name

    @property
    def title(self) -> str:
        return str(self.meta.get("title", ""))

    @property
    def status(self) -> str:
        return str(self.meta.get("status", ""))

    @property
    def parent(self) -> str:
        return str(self.meta.get("parent") or "")

    @property
    def branches(self) -> list[str]:
        value = self.meta.get("branches") or []
        return value if isinstance(value, list) else [value]

    @property
    def order(self) -> float | None:
        """Place among the tasks of the same status (lower first), None when unset or not a number."""
        value = str(self.meta.get("order") or "")
        return float(value) if re.fullmatch(r"-?\d+(\.\d+)?", value) else None

    @property
    def questions(self) -> str:
        """What is stuck until the user answers, as Markdown; "" when nothing is."""
        return self._section(QUESTIONS_HEADINGS)

    @property
    def convenient(self) -> str:
        """What the user can answer or try at any time, with nothing stuck on it, as Markdown; "" when nothing is."""
        return self._section(CONVENIENT_HEADINGS)

    def _section(self, headings: tuple[str, ...]) -> str:
        m = re.search(rf"^## +(?:{'|'.join(headings)})[ \t]*$(.*?)(?=^##? |\Z)", _COMMENT.sub("", self.state),
                      re.M | re.S | re.I)
        return m.group(1).strip() if m else ""

    @property
    def is_open(self) -> bool:
        return self.status in OPEN_STATUSES


def load_tasks(desk: Path) -> list[Task]:
    """Every task folder, in the order lists show them. A folder without a readable state.md comes back with an error."""
    tasks = []
    for d in (p for p in desk.iterdir() if p.is_dir() and not p.name.startswith(".")):
        state = d / "state.md"
        if not state.is_file():
            tasks.append(Task(d, {}, "no state.md"))
            continue
        try:
            text = read_text(state)
            meta = parse_frontmatter(text)
        except (DeskError, OSError, UnicodeDecodeError) as e:
            tasks.append(Task(d, {}, f"cannot read the state.md frontmatter ({e})"))
            continue
        task = Task(d, meta, state=text)
        if task.status not in OPEN_STATUSES + CLOSED_STATUSES:
            task.error = f"status is not one of {', '.join(OPEN_STATUSES + CLOSED_STATUSES)} ({task.status or 'missing'})"
        tasks.append(task)
    return in_order(tasks)


def in_order(tasks: list[Task]) -> list[Task]:
    """By status (unreadable tasks after the open ones, closed ones last), then `order`, then newest first."""
    def key(t: Task):
        if t.error:
            return len(STATUS_ORDER), True, 0
        if not t.is_open:
            return len(STATUS_ORDER) + 1, True, 0
        return STATUS_ORDER.index(t.status), t.order is None, t.order or 0
    return sorted(sorted(tasks, key=lambda t: t.id, reverse=True), key=key)


def ranks(tasks: list[Task]) -> dict[str, int]:
    """The place (1, 2, ...) of each open task that has an `order`, given tasks as in_order returns them.
    Places count per status, among the subtasks of one open parent or among the other open tasks."""
    open_ids = {t.id for t in tasks if t.is_open and not t.error}
    counts: dict[tuple[str, str], int] = {}
    places = {}
    for t in tasks:
        if t.id in open_ids and t.order is not None:
            group = (t.parent if t.parent in open_ids else "", t.status)
            places[t.id] = counts[group] = counts.get(group, 0) + 1
    return places


def stray_files(task: Task) -> list[str]:
    """What the task folder holds besides its files and the attachments folder: a sync conflict
    copy, or a file put in the wrong place (a folder ends with /)."""
    return sorted(p.name + "/" if p.is_dir() else p.name for p in task.dir.iterdir()
                  if not (p.is_file() and (p.name in TASK_FILES or p.name.endswith(".tmp")))
                  and not (p.is_dir() and p.name == FILES_DIR))


def is_legacy(desk: Path) -> bool:
    """A project folder of the format before 0.13 (tasks/ and archive/, project.toml)."""
    return (desk / "project.toml").is_file() or (desk / "tasks").is_dir()
