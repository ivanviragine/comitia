"""Consultations and panels: a lead questions the others, everyone read-only."""

from __future__ import annotations

import threading
from typing import Any

import pytest
from conftest import Project, ScriptedPanel, fake_preflight, findings, phase_of

from comitia import engine, prompts, recipe, report, store
from comitia import findings as fd
from comitia import plan as planning

CONSULTATION = """\
format: consultation
participants:
  - {id: claude, tool: claude, model: claude-opus-5-5, effort: high, instructions: Be exacting.}
  - {id: gemini, tool: antigravity-cli, model: gemini-4-argon, effort: high}
limits: {turn_timeout: 10m, max_rounds: 3}
providers: [anthropic, google]
"""

PANEL = """\
format: panel
lead: claude
visibility: shared
participants:
  - {id: claude, tool: claude, model: claude-opus-5-5}
  - {id: gemini, tool: antigravity-cli, model: gemini-4-argon}
  - {id: codex, tool: codex, model: gpt-6}
limits: {max_rounds: 2}
providers: [anthropic, google, openai]
"""


def points(*items: tuple[str, str, list[str]]) -> dict[str, Any]:
    """A points-raised answer: (title, severity, the turns cited)."""
    return {
        "findings": [
            {
                "title": title,
                "detail": f"{title} matters.",
                "severity": severity,
                "quote": "",
                "turns": turns,
            }
            for title, severity, turns in items
        ]
    }


def consultation_answers(phase: str, tool: str, prompt: str) -> Any:
    # t1 claude asks, t2 gemini answers, t3 claude's final answer; then the points turns.
    if phase == "points":
        if tool == "claude":
            return points(("Gate 1 has no owner", "blocker", ["t3", "t2"]))
        return points(("Nobody owns gate 1", "blocker", ["t2"]), ("No rollback plan", "advice", []))
    if phase == "writer":
        return {
            "findings": [
                {
                    "title": "Gate 1 has no owner",
                    "summary": "Both say so.",
                    "severity": "blocker",
                    "sources": ["claude-1", "gemini-1"],
                }
            ],
            "disagreements": [],
        }
    raise AssertionError(phase)


def consultation_panel() -> ScriptedPanel:
    return ScriptedPanel(
        {
            "lead": ["What is wrong with gate 1?\nNEXT: ASK", "Gate 1 needs an owner.\nNEXT: DONE"],
            "gemini": ["Nobody owns it, and there is no rollback plan."],
        }
    )


# -- recipes ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("format: consultation\nparticipants: [{id: a, tool: claude}]\n", "not 1"),
        (
            "format: consultation\nparticipants: [{id: a, tool: claude}, {id: b, tool: codex},"
            " {id: c, tool: codex}]\n",
            "is a `panel`",
        ),
        (
            "format: panel\nparticipants: [{id: a, tool: claude}, {id: b, tool: codex}]\n",
            "a `consultation`",
        ),
        (
            "format: consultation\nlead: z\n"
            "participants: [{id: a, tool: claude}, {id: b, tool: codex}]\n",
            "names no participant",
        ),
        (
            "format: consultation\nparticipants: [{id: a_1, tool: claude}, {id: b, tool: codex}]\n",
            "lowercase letters, digits and -",
        ),
        (
            "format: consultation\nparticipants: [{id: a, tool: claude, persona: personas/a},"
            " {id: b, tool: codex}]\n",
            "`persona` is not for the lead yet",
        ),
        (
            "format: consultation\nparticipants: [{id: a, tool: claude}, {id: b,"
            " tool: antigravity-cli, search_commands: true}]\n",
            "`search_commands` is not for a consultation yet",
        ),
        (
            "format: consultation\nvisibility: shared\n"
            "participants: [{id: a, tool: claude}, {id: b, tool: codex}]\n",
            "`visibility` is for a panel",
        ),
        ("format: answers\nlead: a\nparticipants: [{id: a, tool: claude}]\n", "`answers` has none"),
        (
            "format: consultation\nrequire_blocked: [reads_outside_workspace]\n"
            "participants: [{id: a, tool: claude}, {id: b, tool: codex}]\n",
            "isolation",
        ),
    ],
)
def test_a_discussion_recipe_must_be_coherent(text: str, problem: str) -> None:
    with pytest.raises(recipe.RecipeError, match=problem):
        recipe.parse(text, name="r")


def test_the_lead_is_the_first_participant_and_writes_the_report_by_default() -> None:
    parsed = recipe.parse(CONSULTATION, name="r")
    lead = parsed.lead_participant
    assert lead is not None and lead.id == "claude"
    assert parsed.writer.model == "claude-opus-5-5"
    named = recipe.parse(PANEL.replace("lead: claude", "lead: codex"), name="r")
    assert named.writer.tool.value == "codex"
    rendered = recipe.render(recipe.parse(PANEL, name="r"))
    assert "lead: claude" in rendered and "visibility: shared" in rendered
    assert "max_rounds: 2" in rendered


# -- the plan --------------------------------------------------------------------------


def test_the_plan_names_the_lead_counts_the_discussion_and_checks_resuming(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    project.write("recipes/review.yml", PANEL)
    resumed: dict[str, bool] = {}

    def watching(request: Any, *, resumed_flag: bool = False, **kwargs: Any) -> Any:
        flag = bool(kwargs.get("resumed", resumed_flag))
        resumed[request.backend.tool.value + ("" if flag else "-fresh")] = flag
        return fake_preflight(request, resumed=flag)

    plan, _inputs = planning.build(
        project.root,
        recipe.load(project.root, "review"),
        [project.root / "PRD.md"],
        preflight=watching,
        env={},
        home=project.home,
    )

    assert plan.refusals == []
    assert (plan.lead, plan.max_rounds, plan.visibility) == ("claude", 2, "shared")
    # Every participant is checked as the resumed session its later turns are; the
    # report writer, a single ask, is not.
    assert resumed == {
        "claude": True,
        "antigravity-cli": True,
        "codex": True,
        "claude-fresh": False,
    }
    # Points raised and the report, each tried twice; then the discussion, never retried:
    # 2 messages and a final one from the lead, and a reply from each of 2 others to each.
    assert plan.max_sessions == (3 + 1) * 2 + (2 + 1) + 2 * 2
    shown = planning.render(plan)
    assert "· a panel led by claude" in shown.splitlines()[0]
    assert "claude questions gemini and codex, sending at most 2 messages" in shown
    assert "each also sees the others' replies" in shown
    assert "claude (lead) · claude" in shown


def test_a_tool_whose_resume_is_unverified_is_refused_before_approval(project: Project) -> None:
    from crossby import api

    project.write("recipes/review.yml", CONSULTATION)

    def refuses_resume(request: Any, *, resumed: bool = False) -> Any:
        if resumed and request.backend.tool.value == "antigravity-cli":
            raise api.AskUnsupportedError("unattended resume is not verified on this build")
        return fake_preflight(request)

    plan, _inputs = planning.build(
        project.root,
        recipe.load(project.root, "review"),
        [project.root / "PRD.md"],
        preflight=refuses_resume,
        env={},
        home=project.home,
    )
    assert any("gemini: antigravity-cli cannot run this" in item for item in plan.refusals)


# -- running ---------------------------------------------------------------------------


def test_listing_the_points_raised_is_not_a_new_review(project: Project) -> None:
    project.write("recipes/review.yml", CONSULTATION)

    _folder, state, ask = project.run(consultation_answers, panel=consultation_panel())

    assert state["status"] == "done", state
    listed = {
        request.backend.tool.value: request
        for request in ask.asked
        if phase_of(request.prompt) == "points"
    }
    assert listed["antigravity-cli"].response_schema == prompts.POINTS_FORM
    assert listed["claude"].response_schema is None
    for request in listed.values():
        # Told it may read files, Gemini 4 Neon spent minutes reviewing the project again.
        assert "This turn is not a new review" in request.prompt
        assert "do not open any file" in request.prompt
        assert "Reading and searching files is fine" not in request.prompt


def test_discussion_usage_reaches_the_run_report(project: Project) -> None:
    project.write("recipes/review.yml", CONSULTATION)
    panel = consultation_panel()

    def counted_panel(spec: Any, **kwargs: Any) -> Any:
        sink = kwargs["on_event"]

        def counted(event: Any) -> None:
            if event.type.value == "turn.finished":
                event = event.model_copy(
                    update={
                        "data": {
                            **event.data,
                            "attempt_id": f"comitia:test-panel:{event.data['turn']}",
                            "usage": {"input_tokens": 123},
                        },
                    }
                )
                sink(event)
            sink(event)

        return panel(spec, **{**kwargs, "on_event": counted})

    folder, state, _ = project.run(consultation_answers, panel=counted_panel)
    assert state["status"] == "done", state
    counts = report.build(folder)["sessions"]["tokens_by_tool"]
    assert counts["claude"]["input_tokens"] == 246
    assert counts["antigravity-cli"]["input_tokens"] == 123


def test_a_consultation_runs_read_only_and_every_point_keeps_its_turns(project: Project) -> None:
    project.write("recipes/review.yml", CONSULTATION)
    panel = consultation_panel()

    folder, state, ask = project.run(consultation_answers, panel=panel)

    assert state["status"] == "done", state
    [spec] = panel.specs
    # Everyone is read-only, the lead included, with the run's required channels.
    assert spec.lead.read_only and spec.lead.folder == project.root
    assert {channel.value for channel in spec.require_blocked} >= {"file_edits", "shell_writes"}
    assert spec.max_rounds == 3 and spec.turn_timeout_seconds == 600
    # The lead holds the material and its own instructions; the critic gets the material
    # with its first message.
    assert spec.goal.startswith(
        "Be exacting.\n\nYou lead a review of the material below with @gemini."
    )
    assert "Gate 1 ships when ready." in spec.goal
    first = panel.requests["gemini"][0].prompt
    assert "led by @claude, who will question you" in first and "Gate 1 ships when ready." in first
    assert all(request.read_only for requests in panel.requests.values() for request in requests)

    # Each participant listed its points from the discussion, in a fresh ask.
    asked = [request.prompt for request in ask.asked]
    assert all(prompt.startswith("You took part in a discussion") for prompt in asked[:2])
    assert "[t2] @gemini → final answer" not in asked[0]
    assert "[t1] @claude → @gemini:\nWhat is wrong with gate 1?" in asked[0]

    outcome = fd.load(folder)
    by_title = {item.title: item for item in outcome.findings}
    merged = by_title["Gate 1 has no owner"]
    cited = {(ref.participant, ref.turn) for ref in merged.turns}
    # Where each raised it in the discussion (claude's t2 citation is not its own turn, so
    # it is dropped), then where each listed it.
    assert ("claude", "t3") in cited and ("gemini", "t2") in cited
    assert ("claude", "t2") not in cited
    assert merged.raised_by == ["claude", "gemini"]
    # A point listed with no turn still has its source: the turn where it was listed.
    rollback = by_title["No rollback plan"]
    assert [ref.participant for ref in rollback.turns] == ["gemini"]

    data = report.build(folder)
    assert data["talk"] == "a consultation led by claude"
    assert [(item["participant"], item["final"]) for item in data["discussion"]] == [
        ("claude", False),
        ("gemini", False),
        ("claude", True),
    ]
    assert "a consultation led by claude" in report.render_text(data)
    page = folder.report_html.read_text(encoding="utf-8")
    assert "<h2>The discussion</h2>" in page and "@gemini → the lead" not in page
    assert "@claude → @gemini" in page and "@claude → final answer" in page
    # The discussion's own journal stays in the run, for continuing it.
    assert (folder.path / engine.DISCUSSION_FILE).is_file()
    committed = [
        event.data
        for event in store.read_events(folder.events)
        if event.type.value == "message.committed" and event.data["phase"] == "discussion"
    ]
    assert committed[0]["recipients"] == ["gemini"] and committed[0]["version"] is None


def test_a_member_that_does_not_answer_leaves_the_run_partial(project: Project) -> None:
    project.write("recipes/review.yml", PANEL)
    panel = ScriptedPanel(
        {
            "lead": ["Views?\nNEXT: ASK @all", "Done.\nNEXT: DONE"],
            "gemini": ["Gate 1 has no owner."],
            "codex": [None],
        }
    )

    def answers(phase: str, tool: str, prompt: str) -> Any:
        if phase == "points":
            return findings(("Gate 1 has no owner", "blocker")) if tool != "codex" else findings()
        return {"findings": [], "disagreements": []}

    folder, state, _ask = project.run(answers, panel=panel)

    assert state["status"] == "partial"
    [failure] = [item for item in fd.load(folder).failures if item.phase == "discussion"]
    assert failure.who == "codex" and "gave no answer to message 1" in failure.cause


def test_a_lead_that_fails_fails_the_run(project: Project) -> None:
    project.write("recipes/review.yml", CONSULTATION)
    panel = ScriptedPanel({"lead": [None], "gemini": []})

    _folder, state, ask = project.run(consultation_answers, panel=panel)

    assert state["status"] == "failed"
    assert state["reason"].startswith("the discussion failed: lead turn 1")
    assert ask.asked == []


def test_a_stopped_discussion_stops_the_run(project: Project) -> None:
    project.write("recipes/review.yml", CONSULTATION)
    panel = consultation_panel()
    cancel = threading.Event()
    panel.cancel_on = ("gemini", cancel)

    _folder, state, ask = project.run(consultation_answers, panel=panel, cancel=cancel)

    assert state["status"] == "stopped"
    assert ask.asked == []


@pytest.mark.parametrize("starter", ["deep-review", "decision-debate"])
def test_the_discussion_starters_plan(project: Project, starter: str) -> None:
    plan, _inputs = planning.build(
        project.root,
        recipe.load(project.root, starter),
        [project.root / "PRD.md"],
        preflight=fake_preflight,
        env={},
        home=project.home,
    )
    assert plan.refusals == [], plan.refusals
    assert plan.lead == "claude"
    assert plan.writer.tool == "claude"


def test_a_persona_participant_joins_from_a_folder_of_its_own(project: Project) -> None:
    project.write("personas/skeptic/instructions.md", "You doubt every estimate.\n")
    project.write("personas/skeptic/notes.md", "Past launches slipped by a month.\n")
    project.write(
        "recipes/review.yml",
        CONSULTATION.replace(
            "  - {id: gemini, tool: antigravity-cli, model: gemini-4-argon, effort: high}",
            "  - {id: gemini, tool: antigravity-cli, model: gemini-4-argon, effort: high,"
            " persona: personas/skeptic}",
        ),
    )
    panel = consultation_panel()

    folder, state, _ask = project.run(consultation_answers, panel=panel)

    assert state["status"] == "done", state
    [member] = panel.specs[0].members
    # Its own folder for the discussion, which may also read the project.
    assert member.workspace.path == folder.participants / "gemini.discussion"
    assert member.readable_dirs == (project.root.resolve(),)
    # Told its part in that folder's files: its persona, the discussion and the material,
    # beside its reference files.
    files = panel.folders["gemini"]
    told = "\n".join(files.values())
    assert "You doubt every estimate." in told
    assert "led by @claude, who will question you" in told
    assert "Gate 1 ships when ready." in told
    assert f"The project the material belongs to is at {project.root}" in told
    assert any(name.endswith("notes.md") for name in files)
    # Antigravity reads any path, so nothing is granted on its command line.
    assert panel.requests["gemini"][0].trusted_dirs == ()
    # The folder is cleaned up when the run ends.
    assert not any(member.workspace.path.rglob("*.md"))


def test_a_disagreement_cites_where_each_side_argued_it_once(project: Project) -> None:
    project.write("recipes/review.yml", CONSULTATION)

    def answers(phase: str, tool: str, prompt: str) -> Any:
        if phase == "points":
            if tool == "claude":
                return points(
                    ("Gate 1 is a blocker", "blocker", ["t1", "t3"]), ("Ship it", "advice", ["t3"])
                )
            return points(("Gate 1 is advice", "advice", ["t2"]))
        return {
            "findings": [],
            "disagreements": [
                {
                    "topic": "Whether gate 1 blocks",
                    "positions": [
                        {
                            "participant": "claude",
                            "position": "It blocks.",
                            "sources": ["claude-1", "claude-2"],
                        },
                        {
                            "participant": "gemini",
                            "position": "It does not.",
                            "sources": ["gemini-1"],
                        },
                    ],
                }
            ],
        }

    folder, state, _ask = project.run(answers, panel=consultation_panel())

    assert state["status"] == "done", state
    [disagreement] = fd.load(folder).disagreements
    claude, gemini = disagreement.positions
    # Its own discussion turns first, then where it listed the point, each once (the
    # points turns run side by side, so their numbers come in either order).
    listed = {
        e.data["participant"]: e.data["turn"]
        for e in store.read_events(folder.events)
        if e.type.value == "message.committed" and e.data["phase"] == "points raised"
    }
    assert [ref.turn for ref in claude.turns] == ["t1", "t3", listed["claude"]]
    assert [ref.turn for ref in gemini.turns] == ["t2", listed["gemini"]]
