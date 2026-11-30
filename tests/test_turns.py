"""How turns are sent: what a seat that cannot search is told, the form its answer is held
to, and what is tried again."""

from __future__ import annotations

import threading
from typing import Any

import jsonschema
import pytest
from conftest import FakeAsk, Project, phase_of, simple_review
from crossby import api
from crossby.api import AskRequest, AskResult, AskStatus, CliProvenance, project_files

from comitia import engine, prompts, report, store
from comitia import findings as fd


def test_a_seat_that_cannot_search_is_given_the_projects_files(project: Project) -> None:
    project.write("docs/glossary.md", "# Terms\n")
    project.write("src/app.py", "print('hi')\n")

    _folder, state, ask = project.run(simple_review)

    assert state["status"] == "done"
    by_tool = {request.backend.tool.value: request.prompt for request in ask.asked}
    gemini, claude = by_tool["antigravity-cli"], by_tool["claude"]
    assert "You cannot list folders or search here" in gemini
    assert "- PRD.md" in gemini and "- docs/glossary.md" in gemini and "- src/app.py" in gemini
    # Claude Code can search on its own; it is not told.
    assert "You cannot list folders" not in claude


def test_a_seat_with_search_commands_is_not_given_the_list(project: Project) -> None:
    project.write(
        "recipes/review.yml",
        "participants:\n"
        "  - {id: claude, tool: claude, model: claude-opus-5-5, effort: high}\n"
        "  - {id: gemini, tool: antigravity-cli, model: gemini-4-argon, search_commands: true}\n"
        "providers: [anthropic, google]\n",
    )

    _folder, _state, ask = project.run(simple_review)

    assert all("You cannot list folders" not in request.prompt for request in ask.asked)


def test_the_file_list_is_capped_and_says_how_many_more(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    for index in range(12):
        project.write(f"notes/n{index:02}.md", "x\n")
    shown, total = project_files(project.root, 5)
    monkeypatch.setattr(engine, "FILE_LIST_LIMIT", 5)

    _folder, _state, ask = project.run(simple_review)

    gemini = next(r.prompt for r in ask.asked if r.backend.tool.value == "antigravity-cli")
    assert total >= 14 and shown[0] == "PRD.md"  # crossby's list, shallowest first
    assert all(f"- {path}" in gemini for path in shown)
    assert f"- ... and {total - 5} more" in gemini


def test_antigravity_is_held_to_each_answers_form_and_its_object_is_read(
    project: Project,
) -> None:
    folder, state, ask = project.run(simple_review)

    assert state["status"] == "done"
    forms = {
        (phase_of(request.prompt), request.backend.tool.value): request.response_schema
        for request in ask.asked
    }
    assert forms["first", "antigravity-cli"] == prompts.FIRST_VIEW_FORM
    # Claude Code answers in the form the prompt asks for; its tool is not given one.
    assert forms["first", "claude"] is None and forms["writer", "claude"] is None
    # Gemini's own point came from the object its tool returned.
    assert "No rollback plan" in {finding.title for finding in fd.load(folder).findings}


def test_each_form_takes_the_answer_its_prompt_describes() -> None:
    written = simple_review("writer", "claude", "")
    jsonschema.validate(written, prompts.WRITER_FORM)
    jsonschema.validate(simple_review("first", "claude", ""), prompts.FIRST_VIEW_FORM)
    jsonschema.validate(
        {"verdicts": [{"id": "F1", "verdict": "still_open"}]}, prompts.SECOND_LOOK_FORM
    )
    for form in (prompts.FIRST_VIEW_FORM, prompts.POINTS_FORM, prompts.WRITER_FORM):
        assert not jsonschema.Draft202012Validator(form).is_valid({"answer": "prose"})
    wrong = {"findings": [{**written["findings"][0], "severity": "critical"}]}
    assert not jsonschema.Draft202012Validator(prompts.WRITER_FORM).is_valid(wrong)


def test_an_answer_its_tool_could_not_fit_to_the_form_is_tried_again_then_lost(
    project: Project,
) -> None:
    def prose_from_gemini(phase: str, tool: str, prompt: str) -> Any:
        if phase == "first" and tool == "antigravity-cli":
            return "### 1. Evidence posture\n\nA long review in prose."
        return simple_review(phase, tool, prompt)

    folder, state, ask = project.run(prose_from_gemini)

    assert state["status"] == "partial"
    tried = [request for request in ask.asked if request.backend.tool.value == "antigravity-cli"]
    assert len(tried) == 2
    [failure] = fd.load(folder).failures
    assert failure.who == "gemini" and "invalid_output" in failure.cause


def test_a_turn_that_ran_out_of_time_is_not_tried_again(project: Project) -> None:
    plan, inputs = project.plan()
    folder = engine.prepare(project.root, plan, inputs)
    seen: list[str] = []
    lock = threading.Lock()
    fake = FakeAsk(simple_review)

    def ask(request: AskRequest, *, cancel: threading.Event | None = None) -> AskResult:
        tool = request.backend.tool.value
        if tool == "antigravity-cli":
            with lock:
                seen.append(tool)
            return AskResult(
                status=AskStatus.TIMED_OUT,
                error="antigravity-cli session ended with status timed_out",
                duration_seconds=900.0,
                provenance=CliProvenance(tool=request.backend.tool, installed_version="1.0.0"),
                delivery="prompt",
            )
        return fake(request, cancel=cancel)

    state = engine.execute(folder, ask=ask)

    assert seen == ["antigravity-cli"]
    assert state["status"] == "partial"
    [failure] = fd.load(folder).failures
    assert failure.who == "gemini" and "not tried again" in failure.cause


# -- a refusal crossby says may pass -----------------------------------------------------


def _refusing(phase: str, times: int, error: Exception) -> tuple[Any, list[float]]:
    """``simple_review``, but ``phase``'s first ``times`` asks are refused with ``error``."""
    fake = FakeAsk(simple_review)
    left = [times]

    def ask(request: AskRequest, *, cancel: threading.Event | None = None) -> AskResult:
        if phase_of(request.prompt) == phase and left[0] > 0:
            left[0] -= 1
            raise error
        return fake(request, cancel=cancel)

    return ask, []


def _run_with(project: Project, ask: Any, slept: list[float]) -> tuple[store.RunFolder, Any]:
    plan, inputs = project.plan()
    folder = engine.prepare(project.root, plan, inputs)
    return folder, engine.execute(folder, ask=ask, sleep=slept.append)


PROBE = api.AskPreflightError("the version probe timed out", retryable=True)


def test_a_retryable_refusal_is_started_again_once(project: Project) -> None:
    ask, slept = _refusing("writer", 1, PROBE)

    folder, state = _run_with(project, ask, slept)

    assert state["status"] == "done", state
    assert slept == [engine.RETRY_PAUSE_SECONDS] == [5]
    data = report.build(folder)
    assert data["notes"] == [
        "the report writer's session was refused before it started (the version probe "
        "timed out); it was started again"
    ]
    assert "Notes:\n  - the report writer's session was refused" in report.render_text(data)
    assert data["failures"] == []


def test_a_retryable_refusal_twice_falls_back_as_before(project: Project) -> None:
    ask, slept = _refusing("writer", 2, PROBE)

    folder, _state = _run_with(project, ask, slept)

    assert slept == [5]
    outcome = fd.load(folder)
    [failure] = outcome.failures
    assert (failure.who, failure.phase) == ("the report writer", "report")
    assert failure.cause.startswith("refused before it started: the version probe timed out")
    # Unmerged, one per statement, as when the writer fails today.
    assert len(outcome.findings) == 4


def test_a_refusal_that_cannot_pass_is_not_tried_again(project: Project) -> None:
    ask, slept = _refusing("writer", 1, api.AskUnsupportedError("this build cannot run it"))

    folder, _state = _run_with(project, ask, slept)

    assert slept == []
    assert fd.load(folder).notes == []
    [failure] = fd.load(folder).failures
    assert failure.cause.startswith("refused before it started: this build cannot run it")
