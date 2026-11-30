"""Importing an earlier `crossby converse` consultation as a run with a report."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from conftest import FakeAsk, Project, fake_preflight
from test_discussion import points
from typer.testing import CliRunner

from comitia import cli, engine, report, store
from comitia import findings as fd
from comitia import plan as planning
from comitia.discussion.journal import EventType, Journal

runner = CliRunner()


def write_consultation(path: Path, *, same_tool: bool = False) -> Path:
    """A finished consultation's journal, as `crossby converse` writes it."""
    journal = Journal("c", path=path)
    responder = "claude" if same_tool else "codex"
    journal.emit(
        EventType.CONVERSATION_STARTED,
        goal="Is gate 1 ready to ship?",
        participants=[
            {
                "role": "asker",
                "tool": "claude",
                "model": "claude-opus-5-5",
                "effort": "high",
                "folder": "/p",
            },
            {
                "role": "responder",
                "tool": responder,
                "model": "gpt-6",
                "effort": None,
                "folder": "/p",
            },
        ],
        max_rounds=5,
        started_at="2026-11-01T10:00:00+00:00",
    )
    for number, (role, tool, text, next_) in enumerate(
        [
            ("asker", "claude", "Who owns gate 1?", "ASK"),
            ("responder", responder, "Nobody: the spec names no owner.", None),
            ("asker", "claude", "Gate 1 needs an owner before it ships.", "DONE"),
        ],
        start=1,
    ):
        journal.emit(
            EventType.MESSAGE_COMMITTED, turn=number, role=role, tool=tool, text=text, next=next_
        )
    journal.emit(EventType.CONVERSATION_FINISHED, stop_reason="answered", rounds=1)
    journal.close()
    return path


def answers(phase: str, tool: str, prompt: str) -> Any:
    if phase == "points":
        if tool == "claude":
            return points(("Gate 1 has no owner", "blocker", ["t1", "t3"]))
        return points(("No owner named for gate 1", "blocker", ["t2"]))
    if phase == "writer":
        return {
            "findings": [
                {
                    "title": "Gate 1 has no owner",
                    "summary": "Both say so.",
                    "severity": "blocker",
                    "sources": ["claude-1", "codex-1"],
                }
            ],
            "disagreements": [],
        }
    raise AssertionError(phase)


def _plan(project: Project, journal: Path) -> tuple[planning.Plan, planning.Inputs]:
    return planning.build_import(
        project.root, journal, [Path("PRD.md")], preflight=fake_preflight, env={}, home=project.home
    )


def test_the_plan_takes_the_sides_from_the_journal(project: Project, tmp_path: Path) -> None:
    journal = write_consultation(tmp_path / "events.jsonl")
    plan, _inputs = _plan(project, journal)

    assert plan.refusals == []
    assert [(s.id, s.tool, s.model, s.effort) for s in plan.participants] == [
        ("claude", "claude", "claude-opus-5-5", "high"),
        ("codex", "codex", "gpt-6", None),
    ]
    assert plan.lead == "claude" and plan.writer.tool == "claude"
    assert plan.recipe == planning.IMPORT_RECIPE and plan.goal == "Is gate 1 ready to ship?"
    assert plan.recipe_sha == store.sha256(journal.read_bytes())
    # The discussion is not run again: each side lists its points, then the report.
    assert plan.max_sessions == (2 + 1) * 2
    shown = planning.render(plan)
    assert "an imported consultation led by claude" in shown.splitlines()[0]
    assert "it is not run again" in shown

    same = write_consultation(tmp_path / "same.jsonl", same_tool=True)
    ids = [seat.id for seat in _plan(project, same)[0].participants]
    assert ids == ["claude-asker", "claude-responder"]


def test_an_imported_consultation_becomes_a_run_with_a_report(
    project: Project, tmp_path: Path
) -> None:
    journal = write_consultation(tmp_path / "events.jsonl")
    plan, inputs = _plan(project, journal)
    folder = engine.prepare(project.root, plan, inputs)
    (folder.path / planning.IMPORTED_FILE).write_bytes(journal.read_bytes())

    fake = FakeAsk(answers)
    state = engine.execute(folder, ask=fake)

    assert state["status"] == "done", state
    # Only the points and the report ran; nobody discussed it again.
    assert [phase for phase, _tool, _prompt in fake.requests] == ["points", "points", "writer"]
    [finding] = fd.load(folder).findings
    cited = {(ref.participant, ref.turn) for ref in finding.turns}
    assert {("claude", "t1"), ("claude", "t3"), ("codex", "t2")} <= cited
    data = report.build(folder)
    assert data["talk"] == "an imported consultation led by claude"
    assert [(item["participant"], item["final"]) for item in data["discussion"]] == [
        ("claude", False),
        ("codex", False),
        ("claude", True),
    ]


def test_import_shows_its_plan_then_needs_the_users_approval(
    project: Project, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    journal = write_consultation(tmp_path / "events.jsonl")
    plan, _inputs = _plan(project, journal)
    original = planning.build_import
    monkeypatch.setattr(
        cli.planning,
        "build_import",
        lambda root, path, material: original(
            root, path, material, preflight=fake_preflight, env={}, home=project.home
        ),
    )
    shown = runner.invoke(
        cli.app, ["import-journal", str(journal), "--material", "PRD.md", "--check"]
    )
    assert shown.exit_code == 0, shown.output
    assert f"--plan {plan.plan_id}" in shown.output

    monkeypatch.setattr(cli, "_interactive", lambda: False)
    refused = runner.invoke(
        cli.app, ["import-journal", str(journal), "--material", "PRD.md", "--plan", plan.plan_id]
    )
    assert refused.exit_code == cli.EXIT_NOT_APPROVED
    assert store.run_ids(project.root) == []

    unshown = runner.invoke(
        cli.app, ["import-journal", str(journal), "--material", "PRD.md", "--plan", "0" * 12]
    )
    assert unshown.exit_code == cli.EXIT_NOT_APPROVED
    assert "not the plan that was shown" in unshown.output


def test_a_journal_written_by_crossby_converse_still_imports(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Written by crossby 0.63's own consultation engine: see fixtures/make_crossby_journal.py.
    journal = Path(__file__).parent / "fixtures" / "crossby-0.63-journal.jsonl"
    plan, inputs = _plan(project, journal)
    assert plan.refusals == []
    assert plan.goal == "Is gate 1 ready to ship?"
    assert [(s.id, s.tool, s.model, s.effort) for s in plan.participants] == [
        ("claude", "claude", "claude-opus-5-5", "high"),
        ("codex", "codex", "gpt-6", None),
    ]
    original = planning.build_import
    monkeypatch.setattr(
        cli.planning,
        "build_import",
        lambda root, path, material: original(
            root, path, material, preflight=fake_preflight, env={}, home=project.home
        ),
    )
    shown = runner.invoke(
        cli.app, ["import-journal", str(journal), "--material", "PRD.md", "--check"]
    )
    assert shown.exit_code == 0, shown.output
    assert f"--plan {plan.plan_id}" in shown.output

    folder = engine.prepare(project.root, plan, inputs)
    (folder.path / planning.IMPORTED_FILE).write_bytes(journal.read_bytes())
    assert engine.execute(folder, ask=FakeAsk(answers))["status"] == "done"
    assert [
        (item["participant"], item["final"]) for item in report.build(folder)["discussion"]
    ] == [
        ("claude", False),
        ("codex", False),
        ("claude", True),
    ]


def test_an_import_records_its_approval(
    project: Project, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    journal = write_consultation(tmp_path / "events.jsonl")
    original = planning.build_import
    monkeypatch.setattr(
        cli.planning,
        "build_import",
        lambda root, path, material: original(
            root, path, material, preflight=fake_preflight, env={}, home=project.home
        ),
    )
    real_execute = engine.execute
    monkeypatch.setattr(
        cli.engine, "execute", lambda run, **kwargs: real_execute(run, ask=FakeAsk(answers))
    )
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    monkeypatch.setattr(cli, "_confirm", lambda question: True)

    result = runner.invoke(cli.app, ["import-journal", str(journal), "--material", "PRD.md"])

    assert result.exit_code == 0, result.output
    state = store.find_run(project.root, 1).read_state()
    assert (state["approval"], state["approved_via"]) == ("host", "the terminal")


def test_a_file_that_is_not_a_consultation_is_refused(project: Project, tmp_path: Path) -> None:
    other = tmp_path / "panel.jsonl"
    journal = Journal("p", path=other)
    journal.emit(EventType.CONVERSATION_STARTED, goal="g", kind="panel", participants=[])
    journal.close()
    with pytest.raises(planning.PlanError, match="not a crossby converse journal"):
        _plan(project, other)


def test_an_interrupted_import_resumes_with_every_turn_of_the_journal(
    project: Project, tmp_path: Path
) -> None:
    journal = write_consultation(tmp_path / "events.jsonl")
    plan, inputs = _plan(project, journal)
    folder = engine.prepare(project.root, plan, inputs)
    (folder.path / planning.IMPORTED_FILE).write_bytes(journal.read_bytes())
    # The process died after logging the first message of the consultation.
    log = store.EventLog(folder.events, run_id=str(folder.id))
    log.emit(
        EventType.MESSAGE_COMMITTED,
        turn="t1",
        participant="claude",
        phase="discussion",
        text="Who owns gate 1?",
        recipients=["codex"],
        final=False,
        imported=1,
    )
    folder.update_state(status="stopped", reason="the run was stopped before it ended")

    fake = FakeAsk(answers)
    state = engine.execute(folder, ask=fake, resume=True)

    assert state["status"] == "done", state
    logged = [
        e.data["imported"]
        for e in store.read_events(folder.events)
        if e.type.value == "message.committed" and e.data["phase"] == "discussion"
    ]
    assert logged == [1, 2, 3]
    points = fake.prompts("points")[0]
    assert "[t1] @claude → @codex:\nWho owns gate 1?" in points
    assert "Nobody: the spec names no owner." in points
    assert "@claude → final answer:\nGate 1 needs an owner" in points


def test_check_again_with_prior_last_finds_an_imported_consultation(
    project: Project, tmp_path: Path
) -> None:
    journal = write_consultation(tmp_path / "events.jsonl")
    plan, inputs = _plan(project, journal)
    folder = engine.prepare(project.root, plan, inputs)
    (folder.path / planning.IMPORTED_FILE).write_bytes(journal.read_bytes())
    assert engine.execute(folder, ask=FakeAsk(answers))["status"] == "done"

    again, _inputs = project.plan(prior="last")

    assert again.prior == folder.id
