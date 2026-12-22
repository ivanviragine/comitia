"""The plan the user approves, what gets refused before it starts, and the commands."""

from __future__ import annotations

import functools
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
from conftest import FakeAsk, Project, fake_preflight, simple_review
from crossby.api import AgentProcess, AIToolID
from typer.testing import CliRunner

from comitia import cli, engine, host, recipe, store
from comitia import findings as fd
from comitia import plan as planning

runner = CliRunner()


# -- the plan ---------------------------------------------------------------------


def test_the_plan_names_everyone_every_company_and_what_they_read(project: Project) -> None:
    plan, _inputs = project.plan()

    assert [seat.id for seat in plan.seats] == ["claude", "gemini", "writer"]
    assert plan.writer.model == "claude-opus-5-5" and plan.writer.role == "report writer"
    assert plan.companies == ["anthropic", "google"]
    assert plan.max_sessions == 6
    text = planning.render(plan)
    assert "claude (participant) · claude 1.0.0 · claude-opus-5-5 (high)" in text
    assert "sends the material to: Google" in text
    assert "files such as .env included" in text
    assert "Sessions: at most 6, each up to 15m" in text
    assert project.plan(prior=None)[0].plan_id == plan.plan_id  # stable


@pytest.mark.parametrize(
    "change",
    ["material", "recipe", "goal", "approval"],
)
def test_any_change_to_the_plan_changes_its_id(project: Project, change: str) -> None:
    before = project.plan()[0].plan_id
    goal = None
    if change == "material":
        project.write("PRD.md", "# Spec\n\nChanged.\n")
    elif change == "recipe":
        text = (project.root / "recipes/review.yml").read_text()
        project.write("recipes/review.yml", text.replace("effort: high}", "effort: low}", 1))
    elif change == "approval":
        project.write(".comitia.yml", "approval: strict\n")
    else:
        goal = "Is it ready?"

    assert project.plan(goal=goal)[0].plan_id != before


def test_a_company_outside_the_list_is_refused(project: Project) -> None:
    text = (project.root / "recipes/review.yml").read_text()
    project.write("recipes/review.yml", text.replace("[anthropic, google]", "[anthropic]"))

    plan, _inputs = project.plan()

    assert plan.refusals == [
        "gemini: would send the material to Google, which the recipe's `providers` does not list."
    ]
    assert "This plan is refused, and nothing will run" in planning.render(plan)


UNROUTED = "participants:\n  - {id: claude, tool: claude}\n  - {id: cursor, tool: cursor}\n"


def test_an_undetermined_route_is_refused(project: Project) -> None:
    # The recipe limits the companies, and Cursor with no model set might reach any.
    project.write("recipes/review.yml", UNROUTED + "providers: [anthropic, cursor]\n")

    plan, _inputs = project.plan()

    assert any("cursor: its route cannot be determined" in reason for reason in plan.refusals)
    assert plan.providers == ["anthropic", "cursor"] and "anthropic" in plan.companies
    assert plan.warnings == []


def test_an_undetermined_route_only_warns_when_the_recipe_limits_nothing(
    project: Project,
) -> None:
    project.write("recipes/review.yml", UNROUTED)

    plan, _inputs = project.plan()

    assert plan.refusals == [] and plan.providers is None
    [warning] = plan.warnings
    assert warning.startswith("cursor: its route cannot be determined (")
    assert warning.endswith("so this plan cannot say which companies it reaches.")
    assert plan.seat("cursor").companies == [] and "anthropic" in plan.companies
    text = planning.render(plan)
    assert f"Warnings:\n  - {warning}" in text
    assert "This plan is refused" not in text


def test_a_tool_that_cannot_isolate_is_refused(project: Project) -> None:
    text = (project.root / "recipes/review.yml").read_text()
    project.write("recipes/review.yml", text + "require_blocked: [reads_outside_workspace]\n")

    plan, _inputs = project.plan()

    assert len(plan.refusals) == 3  # both participants and the report writer
    assert "cannot keep its reads inside its own folder" in plan.refusals[0]


def test_a_panel_needs_a_lead_and_two_others(project: Project) -> None:
    project.write("recipes/debate.yml", "format: panel\nparticipants:\n  - {id: a, tool: claude}\n")

    with pytest.raises(recipe.RecipeError, match="at least two others"):
        recipe.load(project.root, "debate")


def test_the_plan_shows_its_approval_preset(project: Project) -> None:
    plan, _inputs = project.plan()
    assert plan.approval == "host"
    assert "Approval: host (the host's own permission flow decides)" in planning.render(plan)

    text = (project.root / "recipes/review.yml").read_text()
    project.write("recipes/review.yml", text + "approval: strict\n")
    tightened, _inputs = project.plan()
    assert tightened.approval == "strict"
    assert "Approval: strict (only your own prompt counts)" in planning.render(tightened)

    # A recipe cannot loosen what the project's file sets; the file can.
    project.write("recipes/review.yml", text + "approval: none\n")
    project.write(".comitia.yml", "approval: strict\n")
    assert project.plan()[0].approval == "strict"
    project.write(".comitia.yml", "approval: none\n")
    loosened, _inputs = project.plan()
    assert loosened.approval == "none"
    assert "Approval: none (runs without asking)" in planning.render(loosened)


def test_an_invalid_settings_file_refuses_the_plan(project: Project) -> None:
    project.write(".comitia.yml", "approval: maybe\n")

    plan, _inputs = project.plan()

    [reason] = plan.refusals
    assert f"{project.root / '.comitia.yml'} is not valid: approval:" in reason
    assert plan.approval == "strict"
    assert "This plan is refused, and nothing will run" in planning.render(plan)


def test_a_recipe_keeps_its_approval_when_written_back() -> None:
    plain = "participants:\n  - {id: a, tool: claude}\n"
    tightened = recipe.parse(plain + "approval: strict\n", name="r")
    assert tightened.approval == "strict"
    assert recipe.parse(recipe.render(tightened), name="r").approval == "strict"
    assert "approval" not in recipe.render(recipe.parse(plain, name="r"))
    with pytest.raises(recipe.RecipeError, match="approval"):
        recipe.parse(plain + "approval: maybe\n", name="r")


def test_prior_last_names_the_recent_runs_when_the_material_moved(project: Project) -> None:
    project.run(simple_review)
    project.run(simple_review)
    project.write("PRD-2.md", "# Spec\n\nGate 1 is owned by Ivan.\n")

    with pytest.raises(planning.PlanError) as raised:
        project.plan("PRD-2.md", prior="last")

    message = str(raised.value)
    assert "on this material (`PRD-2.md`)" in message
    assert "name a run with `--prior <number>`" in message
    assert message.endswith("Recent runs of `review`: 2 (`PRD.md`), 1 (`PRD.md`).")
    # The same path still picks the latest run with a report.
    assert project.plan(prior="last")[0].prior == 2


def test_prior_last_with_no_earlier_run_says_so(project: Project) -> None:
    with pytest.raises(planning.PlanError) as raised:
        project.plan(prior="last")

    assert str(raised.value).endswith("This recipe has no earlier run with a report.")


@pytest.mark.parametrize("name", ["pr-review", "pr-review-light"])
def test_the_pr_review_starters_hold_each_reviewer_to_the_same_rules(name: str) -> None:
    starter = recipe.parse(recipe.starters()[name], name=name)
    ids = [item.id for item in starter.participants]

    assert "operations" not in ids and "tests" in ids
    assert ("security" in ids) is (name == "pr-review")
    models = {item.id: item.model for item in starter.participants}
    assert models["correctness"] == "gpt-6.2-sol"
    assert models["tests"] == "claude-sonnet-5.6"
    if name == "pr-review":
        assert models["security"] == "claude-opus-5.6"
    for item in starter.participants:
        assert "Report only what this change should change" in str(item.instructions)
        assert "a dismissed finding stays dismissed" in str(item.instructions)
    assert "Count as a blocker only what a reviewer showed" in str(starter.report_instructions)


def test_starters_are_valid_recipes() -> None:
    shipped = recipe.starters()
    assert {
        "prd-review",
        "pr-review",
        "pr-review-light",
        "message-test",
        "deep-review",
        "decision-debate",
    } <= set(shipped)
    for name, text in shipped.items():
        recipe.parse(text, name=name)


# -- evidence -----------------------------------------------------------------------


def test_evidence_is_checked_against_both_copies() -> None:
    prior, current = "Gate 1 ships when ready.\nPanels are in.", "Gate 1 ships on 1 March."
    check = functools.partial(fd.check_evidence, current=current, prior=prior)

    assert check("quote", "“Gate 1 ships   on 1 March.”") == (True, None)
    assert check("deletion", "Panels are in.") == (True, None)
    assert (
        check("quote", "Gate 1 ships on 2 March")[1] == "the quote is not in the revised material"
    )
    assert (
        check("quote", "Gate 1 ships")[1] == "the quoted text was already in the earlier material"
    )
    assert check("deletion", "Gate 1 ships")[0] is False
    assert check("quote", "1 March")[0] is False  # too short to be evidence
    assert fd.check_evidence("quote", current, current=current, prior=current)[0] is False
    assert fd.check_evidence("quote", current, current=current, prior=None)[0] is False


def _diff(*hunks: str) -> str:
    """A unified diff of README.md with these hunk bodies."""
    return "diff --git a/README.md b/README.md\n--- a/README.md\n+++ b/README.md\n" + "".join(
        f"@@ -1 +1 @@\n{body}" for body in hunks
    )


def test_a_quote_may_wrap_across_lines_of_one_hunk() -> None:
    prior = _diff("-Tests run.\n+Tests run offline.\n")
    current = _diff(
        "-Tests run.\n+Tests run offline. Without a source the contract\n"
        "+test is skipped; run it before review.\n",
        " Keep this context line\n+and this added line together.\n",
    )
    check = functools.partial(fd.check_evidence, current=current, prior=prior)

    assert check(
        "quote", "Without a source the contract test is skipped; run it before review."
    ) == (
        True,
        None,
    )
    assert check("quote", "+test is skipped; run it before review.") == (True, None)
    assert check("quote", "Keep this context line and this added line together.") == (True, None)
    assert (
        check("quote", "Tests run offline.")[1]
        == "the quoted text was already in the earlier material"
    )


def test_a_diff_quote_cannot_join_hunks_or_use_removed_lines() -> None:
    prior = _diff("+Other text.\n")
    current = _diff(
        "+aaaa bbbb cccc\n", "+dddd eeee ffff\n", "-Contract test is skipped without source.\n"
    )
    check = functools.partial(fd.check_evidence, current=current, prior=prior)

    assert check("quote", "bbbb cccc dddd eeee")[1] == "the quote is not in the revised material"
    # Context lines of two hunks stay apart too: a hunk header sits between them.
    context = _diff(" alpha one ends here\n", " beta two starts here\n")
    assert (
        fd.check_evidence(
            "quote", "alpha one ends here beta two starts here", current=context, prior=prior
        )[1]
        == "the quote is not in the revised material"
    )
    assert (
        check("quote", "Contract test is skipped without source.")[1]
        == "the quote is not in the revised material"
    )


def test_a_deletion_may_be_cited_from_diff_material() -> None:
    # Added text the revision took out again, cited as it wrapped in the earlier diff.
    prior = _diff("+Panels are in for\n+release one.\n")
    current = _diff("+Panels ship later.\n")
    assert fd.check_evidence(
        "deletion", "Panels are in for release one.", current=current, prior=prior
    ) == (
        True,
        None,
    )
    # Text that is still on an added or a context line is not deleted.
    for line in ("+Panels are in for release one.\n", " Panels are in for release one.\n"):
        assert (
            fd.check_evidence(
                "deletion", "Panels are in for release one.", current=_diff(line), prior=prior
            )[1]
            == "the text cited as deleted is still in the material"
        )
    # Text the revision removed, which the current diff shows on a removed line.
    prior = _diff(" Gate one ships when ready.\n+Other text.\n")
    current = _diff("-Gate one ships when ready.\n+Other text.\n")
    assert fd.check_evidence(
        "deletion", "Gate one ships when ready.", current=current, prior=prior
    ) == (
        True,
        None,
    )


def test_material_that_is_not_a_diff_is_read_as_written() -> None:
    # A "+" that starts a line, or a stray "@@ " line, is part of the text.
    for current in ("Gate 1 ships\n+on 1 March.", "@@ notes\nGate 1 ships\n+on 1 March."):
        assert (
            fd.check_evidence(
                "quote", "Gate 1 ships on 1 March.", current=current, prior="Gate 1."
            )[1]
            == "the quote is not in the revised material"
        )


# -- the commands --------------------------------------------------------------------


@pytest.fixture
def commands(project: Project, monkeypatch: pytest.MonkeyPatch) -> Project:
    """The CLI wired to the stand-in engine, as an agent sees it: no terminal."""
    build = functools.partial(planning.build, preflight=fake_preflight, env={}, home=project.home)
    monkeypatch.setattr(cli.planning, "build", build)
    execute = functools.partial(engine.execute, ask=FakeAsk(simple_review))
    monkeypatch.setattr(cli.engine, "execute", execute)
    monkeypatch.setattr(cli, "_interactive", lambda: False)
    monkeypatch.setattr(host.Path, "home", lambda: project.home)
    return project


def _strict(project: Project) -> None:
    """Only the user's own prompt counts, as before the presets: Claude Code's ask rule."""
    project.write(".comitia.yml", "approval: strict\n")


def _check(*extra: str) -> dict[str, Any]:
    result = runner.invoke(cli.app, ["check", "review", "--material", "PRD.md", "--json", *extra])
    assert result.exit_code == 0, result.output
    return json.loads(result.output)


def test_check_json_carries_the_plans_warnings(commands: Project) -> None:
    commands.write("recipes/review.yml", UNROUTED)

    shown = _check()

    assert shown["refusals"] == []
    [warning] = shown["warnings"]
    assert warning.startswith("cursor: its route cannot be determined")


def test_check_shows_the_plan_and_the_command_to_run(commands: Project) -> None:
    result = runner.invoke(cli.app, ["check", "review", "--material", "PRD.md"])

    assert result.exit_code == 0
    assert "Companies the material reaches: Anthropic, Google" in result.output
    plan_id = _check()["plan_id"]
    assert f"comitia run review --material PRD.md --plan {plan_id}" in result.output


def test_an_agent_cannot_run_without_the_users_approval(commands: Project) -> None:
    _strict(commands)
    plan_id = _check()["plan_id"]

    no_plan = runner.invoke(cli.app, ["run", "review", "--material", "PRD.md"])
    no_host = runner.invoke(cli.app, ["run", "review", "--material", "PRD.md", "--plan", plan_id])

    assert no_plan.exit_code == cli.EXIT_NOT_APPROVED and "comitia check" in no_plan.output
    assert no_host.exit_code == cli.EXIT_NOT_APPROVED and "comitia setup" in no_host.output
    assert runner.invoke(cli.app, ["runs", "--json"]).output.strip() == '{\n  "runs": []\n}'


def test_from_one_sentence_under_claude_code(
    commands: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    _strict(commands)
    assert runner.invoke(cli.app, ["setup"]).exit_code == 0
    assert runner.invoke(cli.app, ["setup"]).output.strip() == "Already set up; nothing changed."
    settings = json.loads((commands.root / ".claude/settings.json").read_text())
    assert "Bash(comitia run:*)" in settings["permissions"]["ask"]
    assert "Bash(comitia run:*)" not in settings["permissions"]["allow"]
    assert settings["sandbox"]["excludedCommands"] == ["comitia"]
    assert (commands.root / ".claude/skills/discuss/SKILL.md").is_file()
    monkeypatch.setenv("CLAUDECODE", "1")
    plan_id = _check()["plan_id"]

    result = runner.invoke(cli.app, ["run", "review", "--material", "PRD.md", "--plan", plan_id])

    assert result.exit_code == 0, result.output
    assert "F1 [blocker]  Gate 1 has no owner" in result.output
    assert "report.html" in result.output
    status = json.loads(runner.invoke(cli.app, ["status", "--json"]).output)
    assert status["status"] == "done"
    assert {seat["state"] for seat in status["seats"]} == {"answered"}
    listed = json.loads(runner.invoke(cli.app, ["runs", "--json"]).output)["runs"]
    assert [(row["run"], row["recipe"], row["status"]) for row in listed] == [(1, "review", "done")]


@pytest.mark.parametrize(
    ("argv0", "parent"),
    [
        pytest.param("/venv/lib/python3.12/site-packages/comitia/__main__.py", "zsh", id="-m"),
        pytest.param("/proj/.venv/bin/comitia", "/opt/homebrew/bin/uv", id="uv-run"),
        pytest.param("/home/u/.local/bin/comitia", "python3.12", id="pipx-run"),
        pytest.param("/usr/local/bin/comitia", None, id="parent-unknown"),
    ],
)
def test_host_approval_needs_the_command_its_rule_matches(
    commands: Project, monkeypatch: pytest.MonkeyPatch, argv0: str, parent: str | None
) -> None:
    _strict(commands)
    runner.invoke(cli.app, ["setup"])
    monkeypatch.setenv("CLAUDECODE", "1")
    plan_id = _check()["plan_id"]
    monkeypatch.setattr(host, "_invocation", lambda: (argv0, parent))

    result = runner.invoke(cli.app, ["run", "review", "--material", "PRD.md", "--plan", plan_id])

    assert result.exit_code == cli.EXIT_NOT_APPROVED
    assert "not started as the plain `comitia` command" in result.output
    assert json.loads(runner.invoke(cli.app, ["runs", "--json"]).output)["runs"] == []


def test_setup_under_host_says_it_leaves_the_asking_to_the_host(commands: Project) -> None:
    shown = runner.invoke(cli.app, ["setup"])
    data = json.loads(runner.invoke(cli.app, ["setup", "--json"]).output)

    assert shown.exit_code == 0, shown.output
    assert "approval is `host`: comitia follows your host's own permission settings" in shown.output
    assert data["approval"] == "host" and "`approval: strict`" in data["note"]
    settings = json.loads((commands.root / ".claude/settings.json").read_text())
    assert "ask" not in settings["permissions"]


def test_skill_only_setup_leaves_strict_host_settings_alone(commands: Project) -> None:
    _strict(commands)
    options = ["setup", "--skill-only", "--host", "codex", "--json"]
    result = runner.invoke(cli.app, options)
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["skill_only"]
    skill = commands.root / ".agents" / "skills" / "discuss" / "SKILL.md"
    assert skill.read_text(encoding="utf-8") == host.skill_text()
    assert not (commands.root / ".claude").exists()
    assert not (commands.root / ".codex").exists()

    skill.write_text("local edits", encoding="utf-8")
    result = runner.invoke(cli.app, options)
    assert result.exit_code == 0, result.output
    assert skill.read_text(encoding="utf-8") == "local edits"
    result = runner.invoke(cli.app, [*options, "--force"])
    assert result.exit_code == 0, result.output
    assert skill.read_text(encoding="utf-8") == host.skill_text()


def test_setup_and_check_say_when_an_agent_run_would_be_refused(
    commands: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    _strict(commands)
    monkeypatch.setattr(host, "on_path", lambda: False)
    setup = json.loads(runner.invoke(cli.app, ["setup", "--json"]).output)
    assert setup["changes"] and "is not on PATH" in setup["warnings"][0]
    assert host.INSTALL in setup["warnings"][0]

    # Outside Claude Code, check has nothing to warn about.
    assert _check()["warnings"] == []
    # Under it, check started some other way says the run would be refused, and how to fix it.
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setattr(host, "_invocation", lambda: ("/proj/.venv/bin/comitia", "uv"))
    [warning] = _check()["warnings"]
    assert "would be refused" in warning and host.INSTALL in warning
    shown = runner.invoke(cli.app, ["check", "review", "--material", "PRD.md"]).output
    assert f"! {warning}" in shown and "To run exactly this plan" in shown
    # Started as the plain command, it is quiet.
    monkeypatch.setattr(host, "on_path", lambda: True)
    monkeypatch.setattr(host, "_invocation", lambda: ("/usr/local/bin/comitia", "zsh"))
    assert _check()["warnings"] == []


def test_a_changed_plan_voids_the_approval(
    commands: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner.invoke(cli.app, ["setup"])
    monkeypatch.setenv("CLAUDECODE", "1")
    plan_id = _check()["plan_id"]
    commands.write("PRD.md", "# Spec\n\nEdited after the plan was shown.\n")

    result = runner.invoke(cli.app, ["run", "review", "--material", "PRD.md", "--plan", plan_id])

    assert result.exit_code == cli.EXIT_NOT_APPROVED
    assert "The plan changed since it was shown" in result.output
    never_shown = runner.invoke(
        cli.app, ["run", "review", "--material", "PRD.md", "--plan", "0123456789ab"]
    )
    assert never_shown.exit_code == cli.EXIT_NOT_APPROVED


def test_the_same_without_an_agent(commands: Project, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    asked: list[str] = []
    monkeypatch.setattr(cli, "_confirm", lambda question: asked.append(question) or False)

    declined = runner.invoke(cli.app, ["run", "review", "--material", "PRD.md"])
    assert declined.exit_code == cli.EXIT_NOT_APPROVED
    assert "Companies the material reaches" in declined.output  # the same plan, shown first

    monkeypatch.setattr(cli, "_confirm", lambda question: True)
    result = runner.invoke(cli.app, ["run", "review", "--material", "PRD.md"])

    assert asked == ["Run this plan (6 sessions at most)?"]
    assert result.exit_code == 0 and "Findings, most important first" in result.output


def test_a_run_records_its_approval(commands: Project, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    monkeypatch.setattr(cli, "_confirm", lambda question: True)
    commands.write(".comitia.yml", "approval: strict\n")

    result = runner.invoke(cli.app, ["run", "review", "--material", "PRD.md"])

    assert result.exit_code == 0, result.output
    state = store.find_run(commands.root, 1).read_state()
    assert (state["approval"], state["approved_via"]) == ("strict", "the terminal")
    shown = runner.invoke(cli.app, ["report"])
    assert "Approval: strict, approved via the terminal" in shown.output


def _under_claude_code(monkeypatch: pytest.MonkeyPatch, *, refuses: bool = True) -> None:
    """comitia run by Claude Code, whose own setup comitia would refuse under `strict`."""
    agent = AgentProcess(30, AIToolID.CLAUDE, ("claude",), Path("/"))
    monkeypatch.setattr(host, "under_agent", lambda env=None: True)
    monkeypatch.setattr(host, "nearest_agent", lambda: agent)
    if refuses:
        monkeypatch.setattr(host, "refusal", lambda *_args, **_kwargs: "no ask rule here")


def test_under_host_an_agents_own_permission_flow_approves_the_run(
    commands: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan_id = _check()["plan_id"]
    _under_claude_code(monkeypatch)

    result = runner.invoke(cli.app, ["run", "review", "--material", "PRD.md", "--plan", plan_id])

    assert result.exit_code == 0, result.output
    state = store.find_run(commands.root, 1).read_state()
    assert state["approved_via"] == "the host's own permission flow (Claude Code)"
    assert state["approval"] == "host"


def test_under_host_the_terminal_still_asks(
    commands: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    monkeypatch.setattr(cli, "_confirm", lambda question: False)

    declined = runner.invoke(cli.app, ["run", "review", "--material", "PRD.md"])

    assert declined.exit_code == cli.EXIT_NOT_APPROVED
    assert store.run_ids(commands.root) == []


def test_under_host_nobody_to_ask_is_refused_and_told_of_none(commands: Project) -> None:
    plan_id = _check()["plan_id"]

    result = runner.invoke(cli.app, ["run", "review", "--material", "PRD.md", "--plan", plan_id])

    assert result.exit_code == cli.EXIT_NOT_APPROVED
    flat = " ".join(result.output.split())
    assert "no terminal and no coding agent" in flat and "Set `approval: none`" in flat
    assert store.run_ids(commands.root) == []


def test_under_none_nobody_is_asked_even_in_a_terminal(
    commands: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    commands.write(".comitia.yml", "approval: none\n")
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    monkeypatch.setattr(cli, "_confirm", pytest.fail)

    result = runner.invoke(cli.app, ["run", "review", "--material", "PRD.md"])

    assert result.exit_code == 0, result.output
    state = store.find_run(commands.root, 1).read_state()
    assert state["approved_via"] == "approval: none (.comitia.yml)"


def test_under_host_an_agent_dismisses_without_the_ask_rule(
    commands: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    monkeypatch.setattr(cli, "_confirm", lambda question: True)
    assert runner.invoke(cli.app, ["run", "review", "--material", "PRD.md"]).exit_code == 0
    monkeypatch.setattr(cli, "_interactive", lambda: False)
    _under_claude_code(monkeypatch)

    result = runner.invoke(cli.app, ["dismiss", "F2", "--note", "Panels stay."])

    assert result.exit_code == 0, result.output
    commands.write(".comitia.yml", "approval: strict\n")
    refused = runner.invoke(cli.app, ["dismiss", "F1", "--note", "Not now."])
    assert refused.exit_code == cli.EXIT_NOT_APPROVED and "no ask rule here" in refused.output


def test_check_warns_of_a_refused_run_only_under_strict(
    commands: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setattr(host, "_invocation", lambda: ("/proj/.venv/bin/comitia", "uv"))
    assert _check()["warnings"] == []
    _strict(commands)
    [warning] = _check()["warnings"]
    assert "would be refused" in warning


def test_a_refused_plan_starts_nothing(commands: Project) -> None:
    text = (commands.root / "recipes/review.yml").read_text()
    commands.write("recipes/review.yml", text.replace("[anthropic, google]", "[anthropic]"))

    checked = runner.invoke(cli.app, ["check", "review", "--material", "PRD.md"])
    ran = runner.invoke(cli.app, ["run", "review", "--material", "PRD.md"])

    assert checked.exit_code == cli.EXIT_REFUSED and ran.exit_code == cli.EXIT_REFUSED
    assert "which the recipe's `providers` does not list" in ran.output
    assert "To run exactly this plan" not in checked.output


def test_dismissing_needs_the_author(commands: Project, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    monkeypatch.setattr(cli, "_confirm", lambda question: True)
    runner.invoke(cli.app, ["run", "review", "--material", "PRD.md"])
    monkeypatch.setattr(cli, "_interactive", lambda: False)

    by_agent = runner.invoke(cli.app, ["dismiss", "F2", "--note", "not needed"])
    noted = runner.invoke(cli.app, ["note", "F1", "--text", "named an owner"])
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    by_author = runner.invoke(cli.app, ["dismiss", "f2", "--note", "Panels stay."])
    shown = runner.invoke(cli.app, ["report"])

    assert by_agent.exit_code == cli.EXIT_NOT_APPROVED
    assert noted.exit_code == 0 and "stays open until a check finds evidence" in noted.output
    assert by_author.exit_code == 0
    assert "– Dismissed F2  Panels are out of scope  [author's note: Panels stay.]" in shown.output
    assert "author's note: named an owner" in shown.output


def _reviewed(commands: Project, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """A run with findings F1-F3, in the user's terminal; returns each question asked."""
    asked: list[str] = []
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    monkeypatch.setattr(cli, "_confirm", lambda question: asked.append(question) or True)
    assert runner.invoke(cli.app, ["run", "review", "--material", "PRD.md"]).exit_code == 0
    asked.clear()
    return asked


def _dismissals(commands: Project) -> dict[str, str | None]:
    outcome = fd.load(store.find_run(commands.root, "last"))
    return {
        item.id: item.dismissal.note if item.dismissal else None
        for item in outcome.findings
        if item.status == "dismissed"
    }


def test_one_approval_dismisses_several_findings_for_one_reason(
    commands: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked = _reviewed(commands, monkeypatch)

    result = runner.invoke(cli.app, ["dismiss", "F1", "F2", "F3", "--note", "Out of scope."])

    assert result.exit_code == 0, result.output
    [question] = asked
    assert question.startswith("Dismiss these 3 findings?")
    assert "F2 “Panels are out of scope”: Out of scope." in question
    assert _dismissals(commands) == dict.fromkeys(["F1", "F2", "F3"], "Out of scope.")


def test_a_file_dismisses_each_finding_with_its_own_note(
    commands: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked = _reviewed(commands, monkeypatch)
    listed = commands.write(
        "dismiss.txt", "# why each one goes\nF1: Owned since March.\n\nf3: Not this release.\n"
    )

    result = runner.invoke(cli.app, ["dismiss", "--from-file", str(listed)])

    assert result.exit_code == 0, result.output
    assert len(asked) == 1
    assert _dismissals(commands) == {"F1": "Owned since March.", "F3": "Not this release."}


@pytest.mark.parametrize(
    ("args", "said"),
    [
        (["F1", "F8", "F9", "--note", "x"], "No finding F8, F9 in run 1; nothing was changed."),
        (["F1", "f1", "--note", "x"], "F1 given more than once."),
        (["F1"], "Give one or more finding IDs with --note TEXT, or --from-file PATH."),
    ],
)
def test_a_batch_with_a_problem_changes_nothing(
    commands: Project, monkeypatch: pytest.MonkeyPatch, args: list[str], said: str
) -> None:
    asked = _reviewed(commands, monkeypatch)

    result = runner.invoke(cli.app, ["dismiss", *args])

    assert result.exit_code == 1 and said in " ".join(result.output.split())
    assert asked == [] and _dismissals(commands) == {}


@pytest.mark.parametrize(
    ("text", "said"),
    [
        ("F1: Owned.\nF1: Again.\n", "line 2: F1 is on line 1 too."),
        ("F1 Owned.\n", "line 1: write `ID: text`."),
    ],
)
def test_a_dismissal_file_with_a_bad_line_names_it(
    commands: Project, monkeypatch: pytest.MonkeyPatch, text: str, said: str
) -> None:
    asked = _reviewed(commands, monkeypatch)
    listed = commands.write("dismiss.txt", text)

    result = runner.invoke(cli.app, ["dismiss", "--from-file", str(listed)])

    assert result.exit_code == 1 and said in " ".join(result.output.split())
    assert asked == [] and _dismissals(commands) == {}


def test_json_prints_one_finding_as_before_and_several_as_a_list(
    commands: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    _reviewed(commands, monkeypatch)

    one = json.loads(runner.invoke(cli.app, ["dismiss", "F1", "--note", "x", "--json"]).output)
    several = json.loads(
        runner.invoke(cli.app, ["note", "F2", "F3", "--text", "y", "--json"]).output
    )

    assert one["id"] == "F1" and one["status"] == "dismissed"
    assert [item["id"] for item in several] == ["F2", "F3"]


@pytest.mark.parametrize("command", [["dismiss", "--note", "x"], ["note", "--text", "x"]])
def test_a_run_with_no_report_yet_is_an_error_not_a_crash(
    commands: Project, command: list[str]
) -> None:
    plan, inputs = commands.plan()
    engine.prepare(commands.root, plan, inputs)  # started, so no findings yet
    verb, flag, text = command

    result = runner.invoke(cli.app, [verb, "F1", flag, text, "--json"])

    assert result.exit_code == 1
    assert result.exception is None or isinstance(result.exception, SystemExit)
    assert json.loads(result.output)["error"]


def test_several_findings_are_noted_at_once_without_approval(
    commands: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked = _reviewed(commands, monkeypatch)

    result = runner.invoke(cli.app, ["note", "F1", "F2", "--text", "Named an owner."])

    assert result.exit_code == 0, result.output
    assert asked == []
    outcome = fd.load(store.find_run(commands.root, "last"))
    assert [item.notes[-1].text for item in outcome.findings[:2]] == ["Named an owner."] * 2


def test_a_recipe_for_a_job_no_starter_covers(commands: Project) -> None:
    made = runner.invoke(cli.app, ["recipe", "new", "decision", "--from", "prd-review"])
    again = runner.invoke(cli.app, ["recipe", "new", "decision"])
    listed = json.loads(runner.invoke(cli.app, ["recipe", "list", "--json"]).output)

    assert made.exit_code == 0 and (commands.root / "recipes/decision.yml").is_file()
    assert again.exit_code == cli.EXIT_ERROR and "already exists" in again.output
    assert listed["recipes"] == ["decision", "review"] and "prd-review" in listed["starters"]
    plan = json.loads(
        runner.invoke(
            cli.app,
            [
                "check",
                "decision",
                "--material",
                "PRD.md",
                "--goal",
                "Assess each option.",
                "--json",
            ],
        ).output
    )
    assert plan["goal"] == "Assess each option." and plan["refusals"] == []


def _git(root: Path, *arguments: str) -> None:
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
    subprocess.run(["git", "-C", str(root), *identity, *arguments], check=True, capture_output=True)


def test_a_diff_is_material_and_the_run_gets_the_one_that_was_shown(commands: Project) -> None:
    _git(commands.root, "init", "-q")
    _git(commands.root, "add", "-A")
    _git(commands.root, "commit", "-qm", "first")
    commands.write("PRD.md", "# Spec\n\nTokens are single-use.\n")

    result = runner.invoke(cli.app, ["check", "review", "--diff", "HEAD", "--json"])

    assert result.exit_code == 0, result.output
    shown = json.loads(result.output)
    [item] = shown["material"]
    assert item["copy_name"] == "1-diff-HEAD.diff"
    assert "+Tokens are single-use." in Path(item["path"]).read_text()
    assert str(commands.root) not in item["path"]  # kept out of the working tree
    assert f"--material {item['path']}" in shown["run_command"]

    nothing = runner.invoke(cli.app, ["check", "review", "--diff", "HEAD~0..HEAD"])
    assert nothing.exit_code == 1 and "is empty" in nothing.output
    option = runner.invoke(cli.app, ["check", "review", "--diff", "--output=x"])
    assert option.exit_code == 1 and "one Git range" in option.output


SKILLED = """\
participants:
  - {id: claude, tool: claude, skills: [skills/threat-model]}
  - {id: gemini, tool: antigravity-cli}
"""


def test_a_participant_gets_the_skills_the_plan_showed(project: Project) -> None:
    project.write("recipes/skilled.yml", SKILLED)
    project.write(
        "skills/threat-model/SKILL.md", "---\nname: threat-model\n---\nList the assets.\n"
    )
    project.write("skills/threat-model/checklist.md", "- secrets\n")

    plan, inputs = project.plan(name="skilled")

    assert plan.refusals == []
    claude, gemini = plan.seat("claude"), plan.seat("gemini")
    assert claude.folder == "own" and gemini.folder == "project" and gemini.skills == []
    # Its own folder is where the tool finds the skill, not a wall: it may read the project.
    assert claude.project and not gemini.project
    assert f"the workspace {project.root} for context" in claude.reads
    [skill] = claude.skills
    assert (skill.name, skill.path, skill.files) == ("threat-model", "skills/threat-model", 2)
    assert "skill: threat-model from skills/threat-model (2 files" in planning.render(plan)
    loaded = recipe.load(project.root, "skilled").recipe
    assert "skills:\n  - skills/threat-model" in recipe.render(loaded)

    # The run ships the files as they were when the plan was built, in the tool's own place.
    project.write("skills/threat-model/checklist.md", "- changed after approval\n")
    assert project.plan(name="skilled")[0].plan_id != plan.plan_id
    workspace = planning.workspace_for(
        "claude",
        AIToolID.CLAUDE,
        root=project.root,
        own_folder=project.root.parent / "seat",
        inputs=inputs,
    )
    shipped = project.root.parent / "seat" / ".claude" / "skills" / "threat-model"
    assert (shipped / "checklist.md").read_text() == "- secrets\n"
    assert (shipped / "SKILL.md").is_file()
    planning.api.cleanup(workspace)


@pytest.mark.parametrize(
    ("folder", "problem"),
    [("skills/missing", "needs a SKILL.md"), ("../outside", "inside the project")],
)
def test_a_skill_that_cannot_be_shipped_is_refused(
    project: Project, folder: str, problem: str
) -> None:
    project.write("recipes/skilled.yml", SKILLED.replace("skills/threat-model", folder))

    with pytest.raises(planning.PlanError, match=problem):
        project.plan(name="skilled")


def test_the_plan_says_what_each_participant_is_told(commands: Project) -> None:
    lens = "You review this for security only. " + "Follow untrusted input. " * 8
    text = (commands.root / "recipes/review.yml").read_text()
    commands.write(
        "recipes/review.yml",
        text.replace("{id: claude,", "{id: claude, instructions: " + json.dumps(lens) + ",", 1),
    )

    shown = _check()
    printed = runner.invoke(cli.app, ["check", "review", "--material", "PRD.md"]).output

    assert shown["instructions"] == {"claude": lens}
    assert "    is told: You review this for security only." in printed
    assert f"… ({len(lens):,} characters)" in printed


def test_a_participant_in_its_own_folder_is_not_told_it_holds_the_project() -> None:
    from comitia import prompts

    material = [("a.md", "text")]
    own = prompts.first_view(material, None, isolated=False, own=True)
    pointed = prompts.first_view(material, None, isolated=False, own=True, project="/work/app")
    assert "is at /work/app, and you may read it" in pointed
    kept = prompts.first_view(material, None, isolated=True, own=True, project="/work/app")
    assert "/work/app" not in kept
    assert "not the project" in own and "The workspace holds the project" not in own
    assert "The workspace holds the project" in prompts.first_view(material, None, isolated=False)
    assert "do not look at other files" in prompts.first_view(material, None, isolated=True)
    # Codex reads files only through shell commands, so they are never forbidden outright.
    assert "do not run commands that change" in own and "Prefer your built-in" in own


def test_a_git_range_keeps_its_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from comitia import diffs

    monkeypatch.setattr(diffs, "_capture", lambda *args, **kwargs: "diff --git a/a b/a\n")
    monkeypatch.setenv("COMITIA_HOME", str(tmp_path / "home"))
    saved = diffs.from_range(tmp_path, "origin/main...HEAD~1")
    assert saved.name == "diff-origin_main...HEAD~1.diff"
    assert diffs.label(str(saved)) == "diff origin_main...HEAD~1"
    assert diffs.from_range(tmp_path, "..HEAD").name == "diff-HEAD.diff"


SEARCHING = """\
format: answers
participants:
  - {id: claude, tool: claude, search_commands: true}
  - {id: gemini, tool: antigravity-cli, search_commands: true}
providers: [anthropic, google]
"""


def test_search_commands_are_opt_in_and_the_plan_says_writes_are_not_blocked(
    project: Project,
) -> None:
    from comitia.plan import RestrictionChannel

    project.write("recipes/searching.yml", SEARCHING)
    plan, _ = project.plan(name="searching")

    assert plan.refusals == []
    claude, gemini = plan.seat("claude"), plan.seat("gemini")
    # Only a tool that needs commands to search takes the setting.
    assert gemini.commands and not claude.commands
    shown = planning.render(plan)
    assert shown.count("a command that also writes is NOT blocked") == 1
    assert shown.count("cannot: edit files or change them through a shell") == 2  # claude, writer
    assert "search_commands: true" in recipe.render(recipe.load(project.root, "searching").recipe)

    answer = {"findings": []}
    _, state, ask = project.run(lambda phase, tool, prompt: answer, name="searching")
    assert state["status"] == "done"
    by_tool = {
        request.backend.tool.value: request
        for request in ask.asked
        if request.prompt.startswith("You are one of several")
    }
    assert by_tool["antigravity-cli"].allow_search_commands
    assert RestrictionChannel.SHELL_WRITES not in by_tool["antigravity-cli"].require_blocked
    assert "you may run search and read commands" in by_tool["antigravity-cli"].prompt
    assert not by_tool["claude"].allow_search_commands
    assert RestrictionChannel.SHELL_WRITES in by_tool["claude"].require_blocked
    assert "Prefer your built-in" in by_tool["claude"].prompt

    # Without the setting, the same seat keeps the full read-only requirement.
    plain = project.plan()[0].seat("gemini")
    assert not plain.commands


WITH_SERVERS = """\
format: answers
participants:
  - {id: claude, tool: claude, mcp: [docs]}
  - {id: gemini, tool: antigravity-cli}
providers: [anthropic, google]
"""
MCP_JSON = {
    "mcpServers": {
        "docs": {"command": "npx", "args": ["-y", "docs-server"], "env": {"TOKEN": "s3cret"}},
        "search": {"type": "http", "url": "https://mcp.example.com/s?key=abc"},
    }
}


def test_a_participant_gets_the_mcp_servers_the_plan_showed(project: Project) -> None:
    project.write("recipes/served.yml", WITH_SERVERS)
    project.write(".mcp.json", json.dumps(MCP_JSON))

    plan, inputs = project.plan(name="served")

    assert plan.refusals == []
    claude, gemini = plan.seat("claude"), plan.seat("gemini")
    # Like skills: a folder of its own, from which it can still read the project.
    assert claude.folder == "own" and claude.project and gemini.mcp == []
    [server] = claude.mcp
    assert (server.name, server.summary) == ("docs", "npx -y docs-server · env TOKEN")
    shown = planning.render(plan)
    assert (
        "mcp server: docs (npx -y docs-server · env TOKEN); its tools run without asking" in shown
    )
    assert "s3cret" not in shown and "s3cret" not in json.dumps(plan.dump())
    assert "mcp:\n  - docs" in recipe.render(recipe.load(project.root, "served").recipe)
    assert planning._mcp_summary(planning.mcp_servers(project.root)["search"]) == (
        "https://mcp.example.com/s"
    )

    # The definition reaches crossby, and is never written into the run.
    workspace = planning.workspace_for(
        "claude",
        AIToolID.CLAUDE,
        root=project.root,
        own_folder=project.root.parent / "s",
        inputs=inputs,
    )
    assert workspace.mcp_servers["docs"].env == {"TOKEN": "s3cret"}
    planning.api.cleanup(workspace)
    folder, state, _ask = project.run(simple_review, name="served")
    assert state["status"] == "done"
    assert "s3cret" not in folder.inputs.read_text() and "s3cret" not in folder.plan.read_text()

    # A server that changed after the plan was approved stops the run.
    changed_plan, changed_inputs = project.plan(name="served")
    prepared = engine.prepare(project.root, changed_plan, changed_inputs)
    MCP_JSON["mcpServers"]["docs"]["args"] = ["-y", "another-server"]
    project.write(".mcp.json", json.dumps(MCP_JSON))
    MCP_JSON["mcpServers"]["docs"]["args"] = ["-y", "docs-server"]
    ended = engine.execute(prepared, ask=FakeAsk(simple_review))
    assert ended["status"] == "failed"
    assert "MCP server docs in .mcp.json changed since the plan was approved" in ended["reason"]
    assert project.plan(name="served")[0].plan_id != plan.plan_id


def test_an_mcp_server_must_be_defined_and_the_tool_must_take_it(project: Project) -> None:
    project.write("recipes/served.yml", WITH_SERVERS)
    with pytest.raises(planning.PlanError, match="defines no MCP server docs"):
        project.plan(name="served")
    project.write(".mcp.json", json.dumps(MCP_JSON))
    project.write(
        "recipes/served.yml", WITH_SERVERS.replace("tool: claude", "tool: cursor, model: x")
    )
    refused = project.plan(name="served")[0]
    assert any("no verified way to take MCP servers" in reason for reason in refused.refusals)


def test_grok_and_cursor_keep_separate_models_and_routes(project: Project) -> None:
    project.write(
        "recipes/review.yml",
        """providers: [xai, cursor]
participants:
  - {id: grok, tool: grok, model: grok-4.7, effort: high}
  - {id: cursor, tool: cursor, model: composer-2.5}
""",
    )
    plan, _ = project.plan()
    assert plan.refusals == []
    assert plan.seat("grok").companies == ["xai"]
    assert plan.seat("grok").effort == "high"
    assert plan.seat("cursor").companies == ["cursor"]


def test_grok_effort_requires_a_model_at_recipe_preflight(project: Project) -> None:
    project.write(
        "recipes/review.yml",
        """participants:
  - {id: grok, tool: grok, effort: high}
  - {id: claude, tool: claude}
""",
    )
    plan, _ = project.plan()
    assert any("Choose an explicit Grok Build model" in reason for reason in plan.refusals)


@pytest.mark.parametrize("approval", ["host", "strict"])
def test_cli_requires_approval_outside_grok_build(
    commands: Project, monkeypatch: pytest.MonkeyPatch, approval: str
) -> None:
    commands.write(".comitia.yml", f"approval: {approval}\n")
    plan_id = _check()["plan_id"]
    agent = AgentProcess(42, AIToolID.GROK, ("cursor-agent",), commands.root)
    monkeypatch.setattr(host, "nearest_agent", lambda: agent)
    monkeypatch.setattr(host, "under_agent", lambda env=None: True)

    result = runner.invoke(cli.app, ["run", "review", "--material", "PRD.md", "--plan", plan_id])
    assert result.exit_code == cli.EXIT_NOT_APPROVED
    assert "cannot verify Grok Build's approval" in result.output
    assert store.run_ids(commands.root) == []
