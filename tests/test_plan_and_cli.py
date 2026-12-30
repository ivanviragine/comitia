"""The plan the user approves, what gets refused before it starts, and the commands."""

from __future__ import annotations

import functools
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from conftest import Project, fake_preflight
from crossby.api import AgentProcess, AIToolID
from test_runner import Responses
from typer.testing import CliRunner

from comitia import __version__, cli, contract, engine, host, service, store
from comitia import commands as cmd
from comitia import findings as fd
from comitia import plan as planning
from comitia import runner as execute

runner = CliRunner()


# -- the plan ---------------------------------------------------------------------


def test_the_plan_names_everyone_every_company_and_what_they_read(project: Project) -> None:
    plan, _inputs = project.plan()

    assert [seat.id for seat in plan.seats] == ["claude", "gemini"]
    assert not plan.spec.synthesizer
    assert plan.companies == ["anthropic", "google"]
    assert plan.max_sessions == 4
    text = planning.render(plan)
    assert "claude (participant) · claude 1.0.0 · claude-opus-5-5 (high)" in text
    assert "sends the material to: Google" in text
    assert "files such as .env included" in text
    assert "Sessions: at most 4, each up to 15m" in text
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

    assert plan.refusals == ["gemini: provider route outside the requested providers"]
    assert "This plan is refused, and nothing will run" in planning.render(plan)


UNROUTED = """participants:
  claude: {tool: claude}
  cursor: {tool: cursor}
exchange: {type: independent}
outputs:
  views: {type: responses,source: participants}
"""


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


def test_a_tool_that_cannot_isolate_is_refused(project):
    p, _ = service.check(
        project.root,
        "test",
        service.load(project.root, "second-opinion").model_copy(
            update={"require_blocked": (planning.RestrictionChannel.READS_OUTSIDE_WORKSPACE,)}
        ),
        [],
        goal="go",
        preflight=fake_preflight,
    )
    assert p.refusals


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

    with pytest.raises(planning.PlanError, match="approval"):
        project.plan()


def test_a_recipe_keeps_its_approval_when_written_back():
    spec = contract.parse(UNROUTED + "approval: strict\n")
    assert contract.parse(contract.render(spec)).approval == "strict"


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


@pytest.mark.parametrize("args", [["--version"], ["-V"], ["--version", "setup"]])
def test_version_exits_before_project_setup(
    args: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(cmd.app, args)

    assert result.exit_code == 0
    assert result.output == f"comitia {__version__}\n"
    assert not list(tmp_path.iterdir())


@pytest.fixture
def commands(project: Project, monkeypatch: pytest.MonkeyPatch) -> Project:
    """The CLI wired to the stand-in engine, as an agent sees it: no terminal."""
    monkeypatch.setattr(
        service, "check", functools.partial(service.check, preflight=fake_preflight)
    )
    monkeypatch.setattr(
        service, "revalidate", functools.partial(service.revalidate, preflight=fake_preflight)
    )
    claims = [
        dict(title="Gate 1 has no owner", severity="blocker"),
        dict(title="Panels are out of scope", severity="advice"),
        dict(title="Other", severity="advice"),
    ]
    monkeypatch.setattr(
        execute,
        "execute",
        functools.partial(execute.execute, ask=Responses(json.dumps(claims), "[]")),
    )
    monkeypatch.setattr(cli, "_interactive", lambda: False)
    monkeypatch.setattr(host.Path, "home", lambda: project.home)
    return project


def _strict(project: Project) -> None:
    """Only the user's own prompt counts, as before the presets: Claude Code's ask rule."""
    project.write(".comitia.yml", "approval: strict\n")


def _check(*extra: str) -> dict[str, Any]:
    result = runner.invoke(cmd.app, ["check", "review", "--material", "PRD.md", "--json", *extra])
    assert result.exit_code == 0, result.output
    return json.loads(result.output)


def test_check_json_carries_the_plans_warnings(commands: Project) -> None:
    commands.write("recipes/review.yml", UNROUTED)

    shown = _check()

    assert shown["refusals"] == []
    [warning] = shown["warnings"]
    assert warning.startswith("cursor: its route cannot be determined")


def test_check_shows_the_plan_and_the_command_to_run(commands: Project) -> None:
    result = runner.invoke(cmd.app, ["check", "review", "--material", "PRD.md"])

    assert result.exit_code == 0
    assert "Companies the material reaches: Anthropic, Google" in result.output
    plan_id = _check()["plan_id"]
    assert f"comitia run review --material PRD.md --plan {plan_id}" in result.output


@pytest.mark.parametrize("as_json", [True, False])
def test_direct_run_uses_the_resolved_plan(commands: Project, as_json: bool) -> None:
    commands.write(".comitia.yml", "approval: none\n")
    args = ["run", "review", "--material", "PRD.md"]
    result = runner.invoke(cmd.app, [*args, *(["--json"] if as_json else [])])
    assert result.exit_code == 0, result.output
    if as_json:
        assert json.loads(result.stdout)["run"] == 1
    else:
        assert "Companies the material reaches" in result.output
        assert "Gate 1 has no owner" in result.output
    assert store.run_ids(commands.root) == [1]


def test_from_one_sentence_under_claude_code(
    commands: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    _strict(commands)
    assert runner.invoke(cmd.app, ["setup"]).exit_code == 0
    assert runner.invoke(cmd.app, ["setup"]).output.strip() == "Already set up; nothing changed."
    settings = json.loads((commands.root / ".claude/settings.json").read_text())
    assert "Bash(comitia run:*)" in settings["permissions"]["ask"]
    assert "Bash(comitia run:*)" not in settings["permissions"]["allow"]
    assert settings["sandbox"]["excludedCommands"] == ["comitia"]
    assert (commands.root / ".claude/skills/discuss/SKILL.md").is_file()
    monkeypatch.setenv("CLAUDECODE", "1")
    plan_id = _check()["plan_id"]

    result = runner.invoke(cmd.app, ["run", "review", "--material", "PRD.md", "--plan", plan_id])

    assert result.exit_code == 0, result.output
    assert "Gate 1 has no owner" in result.output
    assert "report.html" in result.output
    status = json.loads(runner.invoke(cmd.app, ["status", "--json"]).output)
    assert status["status"] == "done"
    assert {seat["state"] for seat in status["seats"]} == {"committed"}
    listed = json.loads(runner.invoke(cmd.app, ["runs", "--json"]).output)["runs"]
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
    runner.invoke(cmd.app, ["setup"])
    monkeypatch.setenv("CLAUDECODE", "1")
    plan_id = _check()["plan_id"]
    monkeypatch.setattr(host, "_invocation", lambda: (argv0, parent))

    result = runner.invoke(cmd.app, ["run", "review", "--material", "PRD.md", "--plan", plan_id])

    assert result.exit_code == cli.EXIT_NOT_APPROVED
    assert "not started as the plain `comitia` command" in result.output
    assert json.loads(runner.invoke(cmd.app, ["runs", "--json"]).output)["runs"] == []


def test_setup_under_host_says_it_leaves_the_asking_to_the_host(commands: Project) -> None:
    shown = runner.invoke(cmd.app, ["setup"])
    data = json.loads(runner.invoke(cmd.app, ["setup", "--json"]).output)

    assert shown.exit_code == 0, shown.output
    assert "approval is `host`: comitia follows your host's own permission settings" in shown.output
    assert data["approval"] == "host" and "`approval: strict`" in data["note"]
    settings = json.loads((commands.root / ".claude/settings.json").read_text())
    assert "ask" not in settings["permissions"]


def test_setup_and_check_say_when_an_agent_run_would_be_refused(
    commands: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    _strict(commands)
    monkeypatch.setattr(host, "on_path", lambda: False)
    setup = json.loads(runner.invoke(cmd.app, ["setup", "--json"]).output)
    assert setup["changes"] and "is not on PATH" in setup["warnings"][0]
    assert host.INSTALL in setup["warnings"][0]

    # Outside Claude Code, check has nothing to warn about.
    assert _check()["warnings"] == []
    # Under it, check started some other way says the run would be refused, and how to fix it.
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setattr(host, "_invocation", lambda: ("/proj/.venv/bin/comitia", "uv"))
    warning = _check()["host_warning"]
    assert "would be refused" in warning and host.INSTALL in warning
    shown = runner.invoke(cmd.app, ["check", "review", "--material", "PRD.md"]).output
    assert f"! {warning}" in shown and "To run exactly this plan" in shown
    # Started as the plain command, it is quiet.
    monkeypatch.setattr(host, "on_path", lambda: True)
    monkeypatch.setattr(host, "_invocation", lambda: ("/usr/local/bin/comitia", "zsh"))
    assert _check()["warnings"] == []


def test_a_changed_plan_voids_the_approval(
    commands: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner.invoke(cmd.app, ["setup"])
    monkeypatch.setenv("CLAUDECODE", "1")
    plan_id = _check()["plan_id"]
    commands.write("PRD.md", "# Spec\n\nEdited after the plan was shown.\n")

    result = runner.invoke(cmd.app, ["run", "review", "--material", "PRD.md", "--plan", plan_id])

    assert result.exit_code == cli.EXIT_NOT_APPROVED
    assert "The plan changed since it was shown" in result.output
    never_shown = runner.invoke(
        cmd.app, ["run", "review", "--material", "PRD.md", "--plan", "0123456789ab"]
    )
    assert never_shown.exit_code == cli.EXIT_NOT_APPROVED


def test_the_same_without_an_agent(commands: Project, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    asked: list[str] = []
    monkeypatch.setattr(cli, "_confirm", lambda question: asked.append(question) or False)

    declined = runner.invoke(
        cmd.app, ["run", "review", "--material", "PRD.md", "--plan", _check()["plan_id"]]
    )
    assert declined.exit_code == cli.EXIT_NOT_APPROVED
    assert not store.run_ids(commands.root)

    monkeypatch.setattr(cli, "_confirm", lambda question: True)
    result = runner.invoke(
        cmd.app, ["run", "review", "--material", "PRD.md", "--plan", _check()["plan_id"]]
    )

    assert asked == ["Approve run?"]
    assert result.exit_code == 0 and "Gate 1 has no owner" in result.output


@pytest.mark.parametrize("policy", ["host", "strict"])
@pytest.mark.parametrize("as_json", [False, True])
def test_terminal_run_shows_bound_plan_before_asking(commands, monkeypatch, policy, as_json):
    commands.write(".comitia.yml", f"approval: {policy}\n")
    checked = _check()
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    monkeypatch.setattr(cli, "_prompt_stderr", lambda: as_json)
    args = ["run", "review", "--material", "PRD.md", "--plan", checked["plan_id"]]
    result = runner.invoke(cmd.app, [*args, *(["--json"] if as_json else [])], input="n\n")
    assert result.exit_code == cli.EXIT_NOT_APPROVED, result.output
    output = result.stderr if as_json else result.stdout
    before, prompt, _ = output.partition("Approve run?")
    assert prompt and checked["plan_id"] in before
    assert "PRD.md" in before and f"Sessions: at most {checked['max_sessions']}" in before
    if as_json:
        assert "Not approved" in json.loads(result.stdout)["error"]
    else:
        assert checked["plan_id"] not in result.stderr
    assert not store.run_ids(commands.root)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX pseudoterminal")
@pytest.mark.parametrize("as_json", [False, True])
def test_approval_question_and_details_reach_the_same_terminal(as_json):
    import pty

    # Click's test streams miss the C-level prompt routing of input() on a TTY.
    script = """
import sys
from pathlib import Path
from comitia import cli, host
host.personal_terminal = lambda: True
try:
    cli._approve(Path.cwd(), "run", "Proceed?", approval="strict",
                 as_json=sys.argv[1] == "True", preview=lambda: "Checked plan")
except cli.typer.Exit as exc:
    sys.exit(exc.exit_code)
"""
    master, slave = pty.openpty()
    try:
        os.write(master, b"n\n")
        result = subprocess.run(
            [sys.executable, "-c", script, str(as_json)],
            stdin=slave,
            stdout=subprocess.PIPE if as_json else slave,
            stderr=slave if as_json else subprocess.PIPE,
            timeout=15,
        )
        assert result.returncode == cli.EXIT_NOT_APPROVED
        screen = os.read(master, 4096)
        assert screen.index(b"Checked plan") < screen.index(b"Proceed?")
        if as_json:
            assert "Not approved" in json.loads(result.stdout)["error"]
        else:
            assert b"Proceed?" not in result.stderr
    finally:
        os.close(master)
        os.close(slave)


def test_json_approval_cannot_prompt_into_a_log(commands, monkeypatch):
    checked = _check()
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    monkeypatch.setattr(cli, "_prompt_stderr", lambda: False)
    monkeypatch.setattr(cli, "_confirm", pytest.fail)
    args = ["run", "review", "--material", "PRD.md", "--plan", checked["plan_id"], "--json"]
    refused = runner.invoke(cmd.app, args)
    assert refused.exit_code == cli.EXIT_NOT_APPROVED
    assert "visible prompt" in json.loads(refused.stdout)["error"]
    assert not refused.stderr and not store.run_ids(commands.root)


def test_terminal_plan_cannot_clear_or_reorder_the_screen(commands, monkeypatch):
    goal = "one\x1b[2Jtwo\rthree\u202efour\nApprove run?"
    checked = _check("--goal", goal)
    assert checked["goal"] == goal
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    assert "\x1b" not in checked["run_command"] and "\u202e" not in checked["run_command"]
    args = shlex.split(checked["run_command"])[1:]
    declined = runner.invoke(cmd.app, args, input="n\n", color=True)
    assert declined.exit_code == cli.EXIT_NOT_APPROVED
    assert r"one\x1b[2Jtwo\rthree\u202efour\nApprove run?" in declined.output
    assert "\x1b[2J" not in declined.output and "\u202e" not in declined.output


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX command encoding")
def test_linux_multiline_goal_uses_shell_quoting_and_checks_encoded_size(commands, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(os, "sysconf", lambda key: 4096)
    goal = "term " * 22000 + "\n'quoted' _41"
    args = shlex.split(_check("--goal", goal)["run_command"])
    encoded = args[args.index("--goal") + 1]
    assert len(encoded.encode()) < 131072 and cmd._unescape_word(encoded) == goal
    result = runner.invoke(
        cmd.app, ["check", "review", "-m", "PRD.md", "--json", "--goal", "a" + "\t" * 45000 + "x"]
    )
    assert result.exit_code == cli.EXIT_REFUSED
    refusal = json.loads(result.stdout)
    assert "run_command" not in refusal and "too long" in refusal["refusals"][0]


def test_a_run_records_its_approval(commands: Project, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    monkeypatch.setattr(cli, "_confirm", lambda question: True)
    commands.write(".comitia.yml", "approval: strict\n")

    result = runner.invoke(
        cmd.app, ["run", "review", "--material", "PRD.md", "--plan", _check()["plan_id"]]
    )

    assert result.exit_code == 0, result.output
    state = store.find_run(commands.root, 1).read_state()
    assert (state["approval"], state["approved_via"]) == ("strict", "the terminal")
    shown = runner.invoke(cmd.app, ["report"])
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

    result = runner.invoke(cmd.app, ["run", "review", "--material", "PRD.md", "--plan", plan_id])

    assert result.exit_code == 0, result.output
    state = store.find_run(commands.root, 1).read_state()
    assert state["approved_via"] == "the host's own permission flow (Claude Code)"
    assert state["approval"] == "host"


def test_under_host_the_terminal_still_asks(
    commands: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    monkeypatch.setattr(cli, "_confirm", lambda question: False)

    declined = runner.invoke(
        cmd.app, ["run", "review", "--material", "PRD.md", "--plan", _check()["plan_id"]]
    )

    assert declined.exit_code == cli.EXIT_NOT_APPROVED
    assert store.run_ids(commands.root) == []


def test_under_host_nobody_to_ask_is_refused_and_told_of_none(commands: Project) -> None:
    plan_id = _check()["plan_id"]

    result = runner.invoke(cmd.app, ["run", "review", "--material", "PRD.md", "--plan", plan_id])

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

    result = runner.invoke(
        cmd.app, ["run", "review", "--material", "PRD.md", "--plan", _check()["plan_id"]]
    )

    assert result.exit_code == 0, result.output
    state = store.find_run(commands.root, 1).read_state()
    assert state["approved_via"] == "approval: none (.comitia.yml)"


def test_under_host_an_agent_dismisses_without_the_ask_rule(
    commands: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    monkeypatch.setattr(cli, "_confirm", lambda question: True)
    assert (
        runner.invoke(
            cmd.app, ["run", "review", "--material", "PRD.md", "--plan", _check()["plan_id"]]
        ).exit_code
        == 0
    )
    monkeypatch.setattr(cli, "_interactive", lambda: False)
    _under_claude_code(monkeypatch)

    result = runner.invoke(cmd.app, ["dismiss", "F2", "--note", "Panels stay."])

    assert result.exit_code == 0, result.output
    commands.write(".comitia.yml", "approval: strict\n")
    refused = runner.invoke(cmd.app, ["dismiss", "F1", "--note", "Not now."])
    assert refused.exit_code == cli.EXIT_NOT_APPROVED and "no ask rule here" in refused.output


def test_check_warns_of_a_refused_run_only_under_strict(
    commands: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setattr(host, "_invocation", lambda: ("/proj/.venv/bin/comitia", "uv"))
    assert _check()["warnings"] == []
    _strict(commands)
    warning = _check()["host_warning"]
    assert "would be refused" in warning


def test_a_refused_plan_starts_nothing(commands: Project) -> None:
    text = (commands.root / "recipes/review.yml").read_text()
    commands.write("recipes/review.yml", text.replace("[anthropic, google]", "[anthropic]"))

    checked = runner.invoke(cmd.app, ["check", "review", "--material", "PRD.md"])
    ran = runner.invoke(cmd.app, ["run", "review", "--material", "PRD.md", "--plan", "unapproved"])

    assert checked.exit_code == cli.EXIT_REFUSED and ran.exit_code == cli.EXIT_REFUSED
    assert "outside the requested providers" in ran.output
    assert "To run exactly this plan" not in checked.output


def test_dismissing_needs_the_author(commands: Project, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    monkeypatch.setattr(cli, "_confirm", lambda question: True)
    runner.invoke(cmd.app, ["run", "review", "--material", "PRD.md", "--plan", _check()["plan_id"]])
    monkeypatch.setattr(cli, "_interactive", lambda: False)

    by_agent = runner.invoke(cmd.app, ["dismiss", "F2", "--note", "not needed"])
    noted = runner.invoke(cmd.app, ["note", "F1", "--text", "named an owner"])
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    by_author = runner.invoke(cmd.app, ["dismiss", "f2", "--note", "Panels stay."])
    shown = runner.invoke(cmd.app, ["report"])

    assert by_agent.exit_code == cli.EXIT_NOT_APPROVED
    assert noted.exit_code == 0 and "stays open until a check finds evidence" in noted.output
    assert by_author.exit_code == 0
    assert "Panels stay." in shown.output
    assert "named an owner" in shown.output


def _reviewed(commands: Project, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """A run with findings F1-F3, in the user's terminal; returns each question asked."""
    asked: list[str] = []
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    monkeypatch.setattr(cli, "_prompt_stderr", lambda: True)
    monkeypatch.setattr(cli, "_confirm", lambda question: asked.append(question) or True)
    assert (
        runner.invoke(
            cmd.app, ["run", "review", "--material", "PRD.md", "--plan", _check()["plan_id"]]
        ).exit_code
        == 0
    )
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

    result = runner.invoke(cmd.app, ["dismiss", "F1", "F2", "F3", "--note", "Out of scope."])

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

    result = runner.invoke(cmd.app, ["dismiss", "--from-file", str(listed)])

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

    result = runner.invoke(cmd.app, ["dismiss", *args])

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

    result = runner.invoke(cmd.app, ["dismiss", "--from-file", str(listed)])

    assert result.exit_code == 1 and said in " ".join(result.output.split())
    assert asked == [] and _dismissals(commands) == {}


def test_json_prints_one_finding_as_before_and_several_as_a_list(
    commands: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    _reviewed(commands, monkeypatch)

    one = json.loads(runner.invoke(cmd.app, ["dismiss", "F1", "--note", "x", "--json"]).output)
    several = json.loads(
        runner.invoke(cmd.app, ["note", "F2", "F3", "--text", "y", "--json"]).output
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

    result = runner.invoke(cmd.app, [verb, "F1", flag, text, "--json"])

    assert result.exit_code == 1
    assert result.exception is None or isinstance(result.exception, SystemExit)
    assert json.loads(result.output)["error"]


def test_several_findings_are_noted_at_once_without_approval(
    commands: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked = _reviewed(commands, monkeypatch)

    result = runner.invoke(cmd.app, ["note", "F1", "F2", "--text", "Named an owner."])

    assert result.exit_code == 0, result.output
    assert asked == []
    outcome = fd.load(store.find_run(commands.root, "last"))
    assert [item.notes[-1].text for item in outcome.findings[:2]] == ["Named an owner."] * 2


def test_a_recipe_for_a_job_no_builtin_covers(commands: Project) -> None:
    made = runner.invoke(cmd.app, ["recipe", "new", "decision", "--from", "prd-review"])
    again = runner.invoke(cmd.app, ["recipe", "new", "decision"])
    listed = json.loads(runner.invoke(cmd.app, ["recipe", "list", "--json"]).output)

    assert made.exit_code == 0 and (commands.root / "recipes/decision.yml").is_file()
    assert again.exit_code == cli.EXIT_ERROR and "already exists" in again.output
    assert listed["recipes"] == ["decision", "review"] and "prd-review" in listed["builtins"]
    plan = json.loads(
        runner.invoke(
            cmd.app,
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
    assert plan["goal"] == "Assess each option." and plan["refusals"]


def _git(root: Path, *arguments: str) -> None:
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
    subprocess.run(["git", "-C", str(root), *identity, *arguments], check=True, capture_output=True)


def test_a_diff_is_material_and_the_run_gets_the_one_that_was_shown(commands: Project) -> None:
    _git(commands.root, "init", "-q")
    _git(commands.root, "add", "-A")
    _git(commands.root, "commit", "-qm", "first")
    commands.write("PRD.md", "# Spec\n\nTokens are single-use.\n")

    result = runner.invoke(cmd.app, ["check", "review", "--diff", "HEAD", "--json"])

    assert result.exit_code == 0, result.output
    shown = json.loads(result.output)
    [item] = shown["material"]
    assert item["copy_name"] == "1-diff-HEAD.diff"
    assert "+Tokens are single-use." in Path(item["path"]).read_text()
    assert str(commands.root) not in item["path"]  # kept out of the working tree
    assert f"--material {item['path']}" in shown["run_command"]

    nothing = runner.invoke(cmd.app, ["check", "review", "--diff", "HEAD~0..HEAD"])
    assert nothing.exit_code == 1 and "is empty" in nothing.output
    option = runner.invoke(cmd.app, ["check", "review", "--diff", "--output=x"])
    assert option.exit_code == 1 and "one Git range" in option.output


SKILLED = """\
participants:
  claude: {tool: claude, skills: [skills/threat-model]}
  gemini: {tool: antigravity-cli}
exchange: {type: independent}
outputs:
  views: {type: responses, source: participants}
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
    loaded = service.load(project.root, "skilled")
    assert contract.parse(contract.render(loaded)).roles["claude"].skills == (
        "skills/threat-model",
    )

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
    assert not list(project.root.parent.glob(".skills-*"))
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


def test_a_git_range_keeps_its_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from comitia import diffs

    monkeypatch.setattr(diffs, "_capture", lambda *args, **kwargs: "diff --git a/a b/a\n")
    monkeypatch.setenv("COMITIA_HOME", str(tmp_path / "home"))
    saved = diffs.from_range(tmp_path, "origin/main...HEAD~1")
    assert saved.name == "diff-origin_main...HEAD~1.diff"
    assert diffs.label(str(saved)) == "diff origin_main...HEAD~1"
    assert diffs.from_range(tmp_path, "..HEAD").name == "diff-HEAD.diff"


WITH_SERVERS = """\
participants:
  claude: {tool: claude, mcp: [docs]}
  gemini: {tool: antigravity-cli}
exchange: {type: independent}
outputs:
  views: {type: responses, source: participants}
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
    assert service.load(project.root, "served").roles["claude"].mcp == ("docs",)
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
    folder = engine.prepare(project.root, plan, inputs)
    state = execute.execute(folder, ask=Responses("one", "two"))
    assert state["status"] == "done"
    assert "s3cret" not in folder.inputs.read_text() and "s3cret" not in folder.plan.read_text()

    # A server that changed after the plan was approved stops the run.
    changed_plan, changed_inputs = project.plan(name="served")
    prepared = engine.prepare(project.root, changed_plan, changed_inputs)
    MCP_JSON["mcpServers"]["docs"]["args"] = ["-y", "another-server"]
    project.write(".mcp.json", json.dumps(MCP_JSON))
    MCP_JSON["mcpServers"]["docs"]["args"] = ["-y", "docs-server"]
    ended = execute.execute(prepared, ask=Responses())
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


def test_skill_only_setup_leaves_strict_host_settings_alone(commands: Project) -> None:
    _strict(commands)
    options = ["setup", "--skill-only", "--host", "codex", "--json"]
    result = runner.invoke(cmd.app, options)
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["skill_only"]
    skill = commands.root / ".agents" / "skills" / "discuss" / "SKILL.md"
    assert skill.read_text(encoding="utf-8") == host.skill_text()
    assert not (commands.root / ".claude").exists()
    assert not (commands.root / ".codex").exists()

    skill.write_text("local edits", encoding="utf-8")
    result = runner.invoke(cmd.app, options)
    assert result.exit_code == 0, result.output
    assert skill.read_text(encoding="utf-8") == "local edits"
    result = runner.invoke(cmd.app, [*options, "--force"])
    assert result.exit_code == 0, result.output
    assert skill.read_text(encoding="utf-8") == host.skill_text()


def test_grok_and_cursor_keep_separate_models_and_routes(project: Project) -> None:
    project.write(
        "recipes/review.yml",
        """providers: [xai, cursor]
participants:
  grok: {tool: grok, model: grok-4.7, effort: high}
  cursor: {tool: cursor, model: composer-2.5}
exchange: {type: independent}
outputs: {answers: {type: responses, source: participants}}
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
  grok: {tool: grok, effort: high}
  claude: {tool: claude}
exchange: {type: independent}
outputs: {answers: {type: responses, source: participants}}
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

    result = runner.invoke(cmd.app, ["run", "review", "--material", "PRD.md", "--plan", plan_id])
    assert result.exit_code == cli.EXIT_NOT_APPROVED
    assert "cannot verify Grok Build's approval" in result.output
    assert store.run_ids(commands.root) == []


def test_text_report_escapes_controls_only_on_the_terminal(project, monkeypatch, capsys):
    from test_runner import prepare
    from test_synthesis import BUNDLE, reply

    run = prepare(project, BUNDLE)
    answer = "first\nsecond\x1b[2Jend"
    assert execute.execute(run, ask=Responses("response"))["status"] == "waiting"
    reply(run, {"choice": answer, "steps": "later", "minutes": "reviewed"})
    assert execute.execute(run, ask=Responses())["status"] == "done"
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    cmd._show_report(run, False)
    shown = capsys.readouterr().out
    assert "first\nsecond\\x1b[2Jend" in shown and "\x1b" not in shown
    cmd._show_report(run, True)
    assert json.loads(capsys.readouterr().out)["outputs"]["choice"]["value"] == answer


def test_rebuild_restores_finished_exports_without_rerunning(project):
    from test_binding import DIRECT
    from test_runner import prepare

    run = prepare(project, DIRECT)
    ask = Responses("finished answer")
    assert execute.execute(run, ask=ask)["status"] == "done"
    ledger = run.path / "records.json"
    before = ledger.read_bytes()
    run.report_html.unlink()
    run.report_md.write_text("old checkpoint")
    run.report_json.write_text("{")
    result = runner.invoke(cmd.app, ["report", str(run.id), "--rebuild", "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["status"] == "done"
    for path in (run.report_json, run.report_md, run.report_html):
        assert "finished answer" in path.read_text()
    assert before == ledger.read_bytes() and len(ask.prompts) == 1


def test_rebuild_refuses_waiting_human_turn(project):
    from test_binding import DIRECT
    from test_runner import prepare

    run = prepare(project, DIRECT.replace("tool: claude", "human: true"), goal="PRIVATE")
    assert execute.execute(run, ask=Responses())["status"] == "waiting"
    before = run.report_html.read_bytes()
    result = runner.invoke(cmd.app, ["report", str(run.id), "--rebuild", "--json"])
    assert result.exit_code != 0 and "PRIVATE" not in result.output
    assert "finished" in json.loads(result.output)["error"]
    assert run.report_html.read_bytes() == before
