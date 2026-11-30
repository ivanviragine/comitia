"""Resuming a stopped run: what it committed is kept, only what is missing runs."""

from __future__ import annotations

import threading
from typing import Any

import pytest
from conftest import FakeAsk, Project, ScriptedPanel, fake_preflight, simple_review
from crossby import api
from crossby.api import AskRequest, AskResult, AskStatus, CliProvenance
from test_discussion import CONSULTATION, consultation_answers
from typer.testing import CliRunner

from comitia import cli, engine, host, store
from comitia import findings as fd
from comitia import plan as planning

runner = CliRunner()


def _stopped_after_claude(project: Project) -> tuple[store.RunFolder, FakeAsk]:
    """An `answers` run stopped while Gemini answers, after Claude's first view is in."""
    plan, inputs = project.plan()
    folder = engine.prepare(project.root, plan, inputs)
    fake = FakeAsk(simple_review)
    cancel = threading.Event()
    claude_done = threading.Event()

    def ask(request: AskRequest, *, cancel: threading.Event | None = None) -> AskResult:
        if request.backend.tool.value == "antigravity-cli":
            claude_done.wait(5)
            stop.set()
            return AskResult(
                status=AskStatus.CANCELLED,
                duration_seconds=1.0,
                provenance=CliProvenance(tool=request.backend.tool, installed_version="1.0.0"),
                delivery="prompt",
            )
        result = fake(request, cancel=cancel)
        claude_done.set()
        return result

    stop = cancel
    state = engine.execute(folder, ask=ask, cancel=cancel)
    assert state["status"] == "stopped", state
    return folder, fake


def test_only_what_is_missing_runs_when_a_run_resumes(project: Project) -> None:
    folder, _first = _stopped_after_claude(project)

    assert engine.resumable(folder) is None
    left = engine.remaining(folder)
    assert left.kept == ["claude's first view"]
    assert left.todo == ["gemini's first view", "the report"]
    assert left.max_sessions == 2 + 2

    fake = FakeAsk(simple_review)
    state = engine.execute(folder, ask=fake, resume=True)

    assert state["status"] == "done", state
    # Claude is not asked again: its first view from before is kept.
    asked = [(phase, tool) for phase, tool, _prompt in fake.requests]
    assert ("first", "claude") not in asked and ("first", "antigravity-cli") in asked
    outcome = fd.load(folder)
    assert {finding.title for finding in outcome.findings} >= {"Gate 1 has no owner"}
    # Turn numbers go on after the ones used, and the run says it continued.
    events = store.read_events(folder.events)
    assert any(event.type.value == "conversation.continued" for event in events)
    turns = [str(e.data["turn"]) for e in events if e.type.value == "turn.started"]
    assert len(turns) == len(set(turns))
    assert engine.resumable(folder) is not None


def test_a_run_with_its_report_or_still_running_is_not_resumed(project: Project) -> None:
    folder, _state, _ask = project.run(simple_review)
    assert "ended with its report" in str(engine.resumable(folder))
    folder.update_state(status="running", pid=__import__("os").getpid())
    assert "still running" in str(engine.resumable(folder))


def test_a_tool_update_is_shown_and_any_other_change_refuses(project: Project) -> None:
    folder, _ask = _stopped_after_claude(project)
    plan = planning.Plan.model_validate(store.read_json(folder.plan))
    inputs = planning.Inputs.model_validate(store.read_json(folder.inputs))

    same = planning.recheck(plan, inputs, preflight=fake_preflight, env={}, home=project.home)
    assert same.refusals == [] and same.changes == []

    def upgraded(request: AskRequest, **kwargs: Any) -> Any:
        report = fake_preflight(request, **kwargs)
        if request.backend.tool.value == "antigravity-cli":
            return report.model_copy(
                update={
                    "provenance": report.provenance.model_copy(
                        update={"installed_version": "2.0.0"}
                    )
                }
            )
        return report

    # A tool that only updated itself is shown, not refused.
    updated = planning.recheck(plan, inputs, preflight=upgraded, env={}, home=project.home)
    assert updated.refusals == []
    assert updated.changes == ["gemini: antigravity-cli 1.0.0 is now 2.0.0"]

    # One whose restrictions changed no longer matches the plan the user approved.
    def loosened(request: AskRequest, **kwargs: Any) -> Any:
        report = fake_preflight(request, **kwargs)
        if request.backend.tool.value != "antigravity-cli":
            return report
        changed = tuple(
            item.model_copy(update={"state": api.RestrictionState.NOT_ENFORCED})
            if item.channel is api.RestrictionChannel.SHELL_WRITES
            else item
            for item in report.restrictions
        )
        return report.model_copy(update={"restrictions": changed})

    refused = planning.recheck(plan, inputs, preflight=loosened, env={}, home=project.home)
    assert len(refused.refusals) == 1
    assert refused.refusals[0].startswith("gemini: its restrictions changed since the plan")


def test_a_stopped_discussion_carries_on_in_its_own_sessions(project: Project) -> None:
    project.write("recipes/review.yml", CONSULTATION)
    panel = ScriptedPanel(
        {
            "lead": ["What is wrong with gate 1?\nNEXT: ASK", "Gate 1 needs an owner.\nNEXT: DONE"],
            "gemini": ["Nobody owns it, and there is no rollback plan."],
        }
    )
    cancel = threading.Event()
    panel.cancel_on = ("gemini", cancel)
    folder, state, _ask = project.run(consultation_answers, panel=panel, cancel=cancel)
    assert state["status"] == "stopped"

    left = engine.remaining(folder)
    # One of 3 messages was sent: the lead may send 2 more, and Gemini still owes a reply.
    assert (
        left.todo[0] == "the discussion, from where it stopped (the lead may send 2 more messages)"
    )
    assert left.max_sessions == (2 + 1) + 1 * (2 + 1) + 2 * 2 + 2

    panel.cancel_on = None
    fake = FakeAsk(consultation_answers)
    state = engine.execute(folder, ask=fake, panel=panel, continue_panel=panel.resume, resume=True)

    assert state["status"] == "done", state
    # The lead resumed its own session; Gemini was asked the question it had not answered.
    lead, gemini = panel.requests["lead"], panel.requests["gemini"]
    assert lead[-1].resume_id == "lead-session"
    assert "What is wrong with gate 1?" in gemini[-1].prompt
    said = [
        (e.data["turn"], e.data["participant"])
        for e in store.read_events(folder.events)
        if e.type.value == "message.committed" and e.data["phase"] == "discussion"
    ]
    # The lead's first message keeps its turn; the new ones come after the stopped attempt.
    assert said[0] == ("t1", "claude")
    assert [who for _turn, who in said] == ["claude", "gemini", "claude"]
    assert len({turn for turn, _who in said}) == 3


def test_resume_shows_what_it_keeps_and_asks_the_user(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder, _ask = _stopped_after_claude(project)
    monkeypatch.setattr(cli.planning, "recheck", lambda plan, inputs: planning.Recheck())

    shown = runner.invoke(cli.app, ["resume", str(folder.id), "--check"])
    assert shown.exit_code == 0, shown.output
    assert f"Resume run {folder.id}" in shown.output
    assert "Keeps     claude's first view" in shown.output
    assert "Sessions: at most 4 more" in shown.output
    assert f"comitia resume {folder.id}" in shown.output

    # Nobody to ask: refused, and nothing ran.
    monkeypatch.setattr(cli, "_interactive", lambda: False)
    refused = runner.invoke(cli.app, ["resume", str(folder.id)])
    assert refused.exit_code == cli.EXIT_NOT_APPROVED
    assert folder.read_state()["status"] == "stopped"

    # The user says no at the terminal.
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    asked: list[str] = []
    monkeypatch.setattr(cli, "_confirm", lambda question: asked.append(question) or False)
    declined = runner.invoke(cli.app, ["resume", str(folder.id)])
    assert declined.exit_code == cli.EXIT_NOT_APPROVED
    assert asked == [f"Resume run {folder.id} (4 sessions at most)?"]

    # Yes: it resumes, and the state records how it was approved.
    monkeypatch.setattr(cli, "_confirm", lambda question: True)
    ran: list[bool] = []
    monkeypatch.setattr(
        cli.engine,
        "execute",
        lambda run, **kwargs: (
            ran.append(kwargs["resume"]) or {"status": "stopped", "reason": "test"}
        ),
    )
    runner.invoke(cli.app, ["resume", str(folder.id)])
    assert ran == [True]
    assert folder.read_state()["resumes"][-1]["approved_via"] == "the terminal"


def test_two_resumptions_approved_at_once_start_the_run_once(project: Project) -> None:
    folder, _ask = _stopped_after_claude(project)
    outcomes: list[str] = []
    gate = threading.Barrier(2)

    def claim(via: str) -> None:
        gate.wait()
        try:
            engine.claim_resume(folder, via)
            outcomes.append("claimed")
        except engine.ResumeError as exc:
            outcomes.append(str(exc))

    threads = [threading.Thread(target=claim, args=(via,)) for via in ("page", "terminal")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert set(outcomes) == {"claimed", f"Run {folder.id} is still starting."}
    assert len(folder.read_state()["resumes"]) == 1


def test_a_resumption_takes_the_stricter_of_its_plans_preset_and_the_projects(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder, _ask = _stopped_after_claude(project)  # planned under `host`
    monkeypatch.setattr(cli.planning, "recheck", lambda plan, inputs: planning.Recheck())
    monkeypatch.setattr(cli, "_interactive", lambda: False)
    monkeypatch.setattr(host, "under_agent", lambda env=None: True)
    monkeypatch.setattr(host, "refusal", lambda *_args, **_kwargs: "no ask rule here")
    project.write(".comitia.yml", "approval: strict\n")

    refused = runner.invoke(cli.app, ["resume", str(folder.id)])

    assert refused.exit_code == cli.EXIT_NOT_APPROVED and "no ask rule here" in refused.output
    assert folder.read_state()["status"] == "stopped"
