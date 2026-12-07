"""A stand-in for crossby's engine, so the whole flow runs without calling a model."""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import jsonschema
import pytest
from crossby.api import (
    AskRequest,
    AskResult,
    AskStatus,
    CliProvenance,
    JsonOutput,
    PreflightReport,
    Restriction,
    RestrictionChannel,
    RestrictionState,
    TextOutput,
    UsageReport,
)

from comitia import engine, host, recipe, store
from comitia import plan as planning

RECIPE = """\
format: answers
participants:
  - {id: claude, tool: claude, model: claude-opus-5-5, effort: high}
  - {id: gemini, tool: antigravity-cli, model: gemini-4-argon, effort: high}
report_instructions: Build blockers first.
providers: [anthropic, google]
"""


def fake_preflight(request: AskRequest, *, resumed: bool = False) -> PreflightReport:
    # As in crossby: only Antigravity changes its profile when search commands are allowed.
    loosened = request.allow_search_commands and request.backend.tool.value == "antigravity-cli"
    writes = RestrictionState.NOT_ENFORCED if loosened else RestrictionState.ENFORCED
    restrictions = (
        Restriction(channel=RestrictionChannel.FILE_EDITS, state=RestrictionState.ENFORCED),
        Restriction(channel=RestrictionChannel.SHELL_WRITES, state=writes),
        Restriction(
            channel=RestrictionChannel.READS_OUTSIDE_WORKSPACE,
            state=RestrictionState.NOT_ENFORCED,
            mechanism="the read tool opens any path",
        ),
    )
    return PreflightReport(
        provenance=CliProvenance(tool=request.backend.tool, installed_version="1.0.0"),
        restrictions=restrictions,
        unmet=tuple(
            item
            for item in restrictions
            if item.channel in request.require_blocked and not item.enforced
        ),
    )


def phase_of(prompt: str) -> str:
    if prompt.startswith("You are one of several independent reviewers"):
        return "first"
    if prompt.startswith("You reviewed a revised document"):
        return "verdicts"
    if prompt.startswith("You write the report"):
        return "writer"
    if prompt.startswith("You took part in a discussion"):
        return "points"
    raise AssertionError(f"unexpected prompt: {prompt[:80]}")


class ScriptedPanel:
    """comitia's own panel engine, with each seat's replies scripted; ``None`` fails a turn.

    Seats are ``lead`` and each member's id. It records every spec and request.
    """

    def __init__(self, script: dict[str, list[str | None]]) -> None:
        self.script = {key: list(value) for key, value in script.items()}
        self.specs: list[Any] = []
        self.requests: dict[str, list[Any]] = {key: [] for key in script}
        self.cancel_on: tuple[str, threading.Event] | None = None
        self.folders: dict[str, dict[str, str]] = {}

    def __call__(
        self,
        spec: Any,
        *,
        on_event: Any = None,
        events_path: Path | None = None,
        cancel: threading.Event | None = None,
    ) -> Any:
        from comitia.discussion.journal import Journal
        from comitia.discussion.panel import run_panel

        self.specs.append(spec)
        # What a member in a folder of its own finds there, while the panel runs.
        for member in spec.members:
            where = getattr(member.workspace, "path", None)
            if where is not None and where.is_dir() and where != Path.cwd():
                self.folders[member.id] = {
                    str(path.relative_to(where)): path.read_text(encoding="utf-8")
                    for path in sorted(where.rglob("*"))
                    if path.is_file()
                }
        journal = Journal("test", path=events_path, sinks=[on_event] if on_event else [])
        try:
            return run_panel(spec, runner=self, journal=journal, cancel=cancel)
        finally:
            journal.close()

    def resume(
        self,
        spec: Any,
        events_path: Path,
        *,
        on_event: Any = None,
        cancel: threading.Event | None = None,
        added_rounds: int | None = None,
    ) -> Any:
        """``comitia.discussion.api.continue_panel``, on the same scripted seats."""
        from comitia.discussion.journal import Journal
        from comitia.discussion.panel import result_from_journal, run_panel

        self.specs.append(spec)
        journal, events = Journal.reopen(events_path, sinks=[on_event] if on_event else [])
        try:
            return run_panel(
                spec,
                runner=self,
                journal=journal,
                cancel=cancel,
                resume=result_from_journal(spec, events),
                added_rounds=added_rounds,
            )
        finally:
            journal.close()

    def preflight(self, tool: Any, request: Any) -> None:
        return None

    def run(
        self, tool: Any, request: Any, cancel_event: threading.Event, on_event: Any = None
    ) -> Any:
        import re

        from crossby.ai_tools import (
            HeadlessEvent,
            HeadlessEventKind,
            HeadlessSessionResult,
            HeadlessTerminalStatus,
        )

        if request.resume_id:
            who = request.resume_id.removesuffix("-session")
        elif request.prompt.startswith("Goal:"):
            who = "lead"
        else:
            found = re.search(r"You are @([a-z0-9-]+)", request.prompt)
            assert found is not None, request.prompt[:200]
            who = found.group(1)
        self.requests[who].append(request)
        if self.cancel_on is not None and self.cancel_on[0] == who:
            self.cancel_on[1].set()
            reply: str | None = None
            status = HeadlessTerminalStatus.CANCELLED
        else:
            reply = self.script[who].pop(0)
            status = (
                HeadlessTerminalStatus.SUCCEEDED
                if reply is not None
                else HeadlessTerminalStatus.FAILED
            )
        return HeadlessSessionResult(
            tool=tool,
            version="1.0.0",
            status=status,
            events=(
                HeadlessEvent(sequence=1, kind=HeadlessEventKind.TERMINAL, terminal_status=status),
            ),
            final_text=reply,
            session_id=f"{who}-session",
            duration_seconds=0.1,
        )


def no_panel(*_args: Any, **_kwargs: Any) -> Any:
    raise AssertionError("this run should not hold a discussion")


Answer = Callable[[str, str, str], Any]


def _json_or_none(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError:
        return None


class FakeAsk:
    """Answers each ask from ``answer(phase, tool, prompt)``; records every request.

    ``answer`` returns the reply (a dict is sent as JSON), or ``None`` to fail the turn.
    """

    def __init__(self, answer: Answer) -> None:
        self.answer = answer
        self.requests: list[tuple[str, str, str]] = []
        self.asked: list[AskRequest] = []
        # Tool steps to report per tool; a tool left out reports none, as some do.
        self.tool_steps: dict[str, int] = {}
        self._lock = threading.Lock()

    def __call__(self, request: AskRequest, *, cancel: threading.Event | None = None) -> AskResult:
        phase = phase_of(request.prompt)
        tool = request.backend.tool.value
        with self._lock:
            self.requests.append((phase, tool, request.prompt))
            self.asked.append(request)
        reply = self.answer(phase, tool, request.prompt)
        provenance = CliProvenance(tool=request.backend.tool, installed_version="1.0.0")
        if reply is None:
            return AskResult(
                status=AskStatus.FAILED,
                error=f"{tool} session ended with status failed: not signed in",
                duration_seconds=0.5,
                provenance=provenance,
                delivery="prompt",
            )
        text = reply if isinstance(reply, str) else json.dumps(reply)
        steps = self.tool_steps.get(tool)
        usage = None if steps is None else UsageReport(tool_steps=steps, source=f"{tool} result")
        output: TextOutput | JsonOutput = TextOutput(text=text)
        if request.response_schema is not None:
            # As crossby: the tool checked the form, and gives the object or fails the turn.
            value = _json_or_none(text)
            if not jsonschema.Draft202012Validator(request.response_schema).is_valid(value):
                return AskResult(
                    status=AskStatus.INVALID_OUTPUT,
                    error=f"{tool} session ended with status invalid_output",
                    duration_seconds=0.5,
                    provenance=provenance,
                    delivery="prompt",
                )
            output = JsonOutput(value=value)
        return AskResult(
            status=AskStatus.SUCCEEDED,
            output=output,
            usage=usage,
            duration_seconds=1.0,
            provenance=provenance,
            delivery="prompt",
        )

    def prompts(self, phase: str) -> list[str]:
        return [prompt for seen, _tool, prompt in self.requests if seen == phase]


class Project:
    def __init__(self, root: Path, home: Path) -> None:
        self.root = root
        self.home = home

    def write(self, name: str, text: str) -> Path:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def plan(
        self,
        material: str = "PRD.md",
        *,
        name: str = "review",
        prior: str | None = None,
        goal: str | None = None,
    ) -> tuple[planning.Plan, planning.Inputs]:
        return planning.build(
            self.root,
            recipe.load(self.root, name),
            [Path(material)],
            goal=goal,
            prior=prior,
            preflight=fake_preflight,
            env={},
            home=self.home,
        )

    def run(
        self,
        answer: Answer,
        material: str = "PRD.md",
        *,
        name: str = "review",
        prior: str | None = None,
        tool_steps: dict[str, int] | None = None,
        panel: Any = None,
        cancel: threading.Event | None = None,
    ) -> tuple[store.RunFolder, dict[str, Any], FakeAsk]:
        plan, inputs = self.plan(material, name=name, prior=prior)
        assert plan.refusals == []
        folder = engine.prepare(self.root, plan, inputs)
        ask = FakeAsk(answer)
        ask.tool_steps = tool_steps or {}
        state = engine.execute(folder, ask=ask, panel=panel or no_panel, cancel=cancel)
        return folder, state, ask


@pytest.fixture(autouse=True)
def _isolate_usage(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    state = str(tmp_path_factory.getbasetemp() / "crossby-state")
    monkeypatch.setenv("XDG_STATE_HOME", state)
    monkeypatch.setenv("LOCALAPPDATA", state)


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Project:
    root = tmp_path / "proj"
    (root / ".git").mkdir(parents=True)
    home = tmp_path / "userhome"
    home.mkdir()
    monkeypatch.setenv(store.HOME_ENV, str(tmp_path / "comitia-home"))
    monkeypatch.delenv("CLAUDECODE", raising=False)
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
    monkeypatch.delenv("CODEX_SANDBOX", raising=False)
    # As when an agent runs the plain command Claude Code's rule matches, in a
    # Claude Code started in this project, on a machine with no managed settings.
    monkeypatch.setattr(host, "_invocation", lambda: ("/usr/local/bin/comitia", "/bin/zsh"))
    monkeypatch.setattr(
        host,
        "_host",
        lambda: host.Host(root.resolve()) if os.environ.get("CLAUDECODE") == "1" else None,
    )
    monkeypatch.setattr(host, "_MANAGED", ())
    # No agent above the tests unless one says so; Claude Code's own checks still apply.
    # Nor any unread parent: the tests' answers never depend on what runs them.
    monkeypatch.setattr(host, "nearest_agent", lambda: None)
    monkeypatch.setattr(host, "agent_ancestors", lambda: ())
    monkeypatch.setattr(host, "_parents_unreadable", lambda: False)
    monkeypatch.setattr(host, "under_agent", lambda env=None: False)
    # setup never touches the real Codex configuration.
    monkeypatch.setattr(host, "setup_codex", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(host, "setup_antigravity", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(host, "setup_cursor", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(host, "on_path", lambda: True)
    monkeypatch.chdir(root)
    made = Project(root, home)
    made.write("recipes/review.yml", RECIPE)
    made.write("PRD.md", "# Spec\n\nGate 1 ships when ready.\nPanels are in release 1.\n")
    return made


def findings(*items: tuple[str, str]) -> dict[str, Any]:
    return {
        "findings": [
            {"title": title, "detail": f"{title} matters.", "severity": severity, "quote": ""}
            for title, severity in items
        ]
    }


def simple_review(phase: str, tool: str, prompt: str) -> Any:
    """Claude raises two points, Gemini one of the same and one of its own; the writer merges."""
    if phase == "first":
        if tool == "claude":
            return findings(
                ("Gate 1 has no owner", "blocker"), ("Panels are out of scope", "advice")
            )
        return findings(("Nobody owns gate 1", "blocker"), ("No rollback plan", "advice"))
    if phase == "writer":
        return {
            "findings": [
                {
                    "title": "Gate 1 has no owner",
                    "summary": "Both say gate 1 lacks an owner.",
                    "severity": "blocker",
                    "sources": ["claude-1", "gemini-1"],
                    "same_as": "",
                },
                {
                    "title": "Panels are out of scope",
                    "summary": "Drop panels.",
                    "severity": "advice",
                    "sources": ["claude-2"],
                    "same_as": "",
                },
                {
                    "title": "No rollback plan",
                    "summary": "Add one.",
                    "severity": "advice",
                    "sources": ["gemini-2"],
                    "same_as": "",
                },
            ],
            "disagreements": [],
        }
    raise AssertionError(phase)
