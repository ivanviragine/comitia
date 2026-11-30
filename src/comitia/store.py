"""Where runs live: plain files in a per-user folder, outside the project.

Keeping run history out of the project means a reviewer reading the workspace
does not come across earlier findings. Each run has one folder holding the
plan the user approved, a copy of the exact material it saw, its event
journal (crossby's event format), its findings and its report. A run writes
nowhere else.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import stat
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from comitia.discussion.journal import ConversationEvent, EventType

HOME_ENV = "COMITIA_HOME"
_RUN_REF = re.compile(r"(?:run\s*|r)?(\d+)", re.IGNORECASE)


class StoreError(Exception):
    """A run or its files cannot be found or read."""


def home() -> Path:
    override = os.environ.get(HOME_ENV, "").strip()
    return Path(override).expanduser() if override else Path.home() / ".comitia"


def project_root(start: Path | None = None) -> Path:
    """The project a command runs in: the enclosing Git repository, else the folder."""
    here = (start or Path.cwd()).resolve()
    for candidate in (here, *here.parents):
        if (candidate / ".git").exists():
            return candidate
    return here


def project_store(root: Path) -> Path:
    digest = hashlib.sha256(str(root.resolve()).encode()).hexdigest()[:10]
    name = re.sub(r"[^A-Za-z0-9_.-]", "_", root.name) or "project"
    return home() / "projects" / f"{name}-{digest}"


def prepare_project_store(root: Path) -> Path:
    """Create or secure the per-user project store before writing review data."""
    folder = project_store(root)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name == "posix":
        # Work on the directory itself without changing the target of an existing symlink.
        fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            mode = stat.S_IMODE(os.fstat(fd).st_mode)
            if mode & 0o077:
                os.fchmod(fd, mode & ~0o077)
        finally:
            os.close(fd)
    return folder


def now() -> str:
    return datetime.now(tz=UTC).isoformat(timespec="seconds")


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def write_json(path: Path, value: Any) -> None:
    """Replace ``path`` atomically, so a reader never sees half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    temporary.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise StoreError(f"Cannot read {path}: {exc}") from None


class RunFolder:
    """The files of one run."""

    def __init__(self, root: Path, run_id: int) -> None:
        self.root = root
        self.id = run_id
        self.path = project_store(root) / "runs" / str(run_id)
        self.plan = self.path / "plan.json"
        self.inputs = self.path / "inputs.json"
        self.material = self.path / "material"
        self.events = self.path / "events.jsonl"
        self.state = self.path / "state.json"
        self.findings = self.path / "findings.json"
        self.author = self.path / "author.jsonl"
        self.report_json = self.path / "report.json"
        self.report_md = self.path / "report.md"
        self.report_html = self.path / "report.html"
        self.participants = self.path / "participants"

    def exists(self) -> bool:
        return self.plan.is_file()

    def read_state(self) -> dict[str, Any]:
        if not self.state.is_file():
            return {"status": "unknown"}
        value = read_json(self.state)
        return value if isinstance(value, dict) else {"status": "unknown"}

    def update_state(self, **changes: Any) -> dict[str, Any]:
        state = self.read_state() if self.state.is_file() else {}
        state.update(changes)
        write_json(self.state, state)
        return state

    def material_text(self) -> str:
        """This run's copy of the material, every file, in plan order."""
        plan = read_json(self.plan)
        parts = []
        for item in plan["material"]:
            parts.append((self.material / item["copy_name"]).read_text(encoding="utf-8"))
        return "\n\n".join(parts)


def run_ids(root: Path) -> list[int]:
    folder = project_store(root) / "runs"
    if not folder.is_dir():
        return []
    return sorted(int(entry.name) for entry in folder.iterdir() if entry.name.isdigit())


def create_run(root: Path) -> RunFolder:
    """A new, empty run folder with the next number; safe against a concurrent run."""
    folder = prepare_project_store(root) / "runs"
    folder.mkdir(parents=True, exist_ok=True)
    number = max(run_ids(root), default=0) + 1
    while True:
        try:
            (folder / str(number)).mkdir()
            return RunFolder(root, number)
        except FileExistsError:
            number += 1


def find_run(root: Path, reference: str | int) -> RunFolder:
    """A run by number (``3``, ``r3``, ``run 3``) or ``last``."""
    ids = run_ids(root)
    if isinstance(reference, str) and reference.strip().lower() in {"last", "latest"}:
        if not ids:
            raise StoreError("This project has no runs yet.")
        return RunFolder(root, ids[-1])
    match = _RUN_REF.fullmatch(str(reference).strip())
    if not match:
        raise StoreError(f"`{reference}` is not a run; use its number, or `last`.")
    run = RunFolder(root, int(match[1]))
    if not run.exists():
        known = ", ".join(str(item) for item in ids) or "none"
        raise StoreError(f"No run {match[1]} in this project (runs: {known}).")
    return run


class EventLog:
    """Appends crossby journal events to a run's ``events.jsonl``; safe from any thread."""

    def __init__(self, path: Path, run_id: str) -> None:
        self.path = path
        self.run_id = run_id
        self._lock = threading.Lock()
        self._seq = len(read_events(path)) if path.is_file() else 0

    def emit(self, type_: EventType, **data: Any) -> ConversationEvent:
        with self._lock:
            self._seq += 1
            event = ConversationEvent(
                run_id=self.run_id,
                seq=self._seq,
                ts=datetime.now(tz=UTC),
                type=type_,
                data=data,
            )
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(event.model_dump_json() + "\n")
        return event


def read_events(path: Path) -> list[ConversationEvent]:
    """Every complete event in a journal; an unfinished last line is ignored."""
    if not path.is_file():
        return []
    events: list[ConversationEvent] = []
    for line in path.read_text(encoding="utf-8").split("\n"):
        if not line.strip():
            continue
        with contextlib.suppress(ValueError):
            events.append(ConversationEvent.model_validate(json.loads(line)))
    return events


def turns(run: RunFolder) -> dict[str, dict[str, Any]]:
    """Every committed message of a run, by turn id."""
    found: dict[str, dict[str, Any]] = {}
    for event in read_events(run.events):
        if event.type is EventType.MESSAGE_COMMITTED:
            found[str(event.data["turn"])] = dict(event.data)
    return found


# -- plans shown to the user ------------------------------------------------


def record_shown(root: Path, plan_id: str) -> None:
    """Remember that ``check`` showed this plan, so ``run --plan`` can require it."""
    path = prepare_project_store(root) / "shown" / plan_id
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(now() + "\n", encoding="utf-8")


def was_shown(root: Path, plan_id: str) -> bool:
    return (project_store(root) / "shown" / plan_id).is_file()
