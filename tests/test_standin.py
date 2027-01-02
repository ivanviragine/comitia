from __future__ import annotations

import json

import pytest
from conftest import fake_preflight
from crossby.api import AIToolID
from test_plan_and_cli import commands as commands
from typer.testing import CliRunner

from comitia import commands as cmd
from comitia import contract, host, recipe, standin, web


@pytest.fixture(autouse=True)
def only_claude(monkeypatch):
    monkeypatch.setattr(host, "_is_installed", lambda tool: tool is AIToolID.CLAUDE)


def test_only_vacant_places_change():
    spec = contract.parse(recipe.builtins()["brief"])
    filled, note = standin.apply(spec, AIToolID.CLAUDE)
    assert {who: role.tool for who, role in filled.participants.items()} == {
        "analyst": AIToolID.CLAUDE, "editor": AIToolID.CLAUDE
    }
    assert filled.participants["analyst"] == spec.participants["analyst"]
    assert filled.synthesizer == spec.synthesizer
    assert note == (
        "editor uses Claude Code instead of Codex CLI. "
        "With fewer different tools, their answers are less independent."
    )
    assert standin.apply(filled, AIToolID.CLAUDE) == (filled, None)


@pytest.mark.parametrize("name", sorted(recipe.builtins()))
def test_every_builtin_recipe_can_run_with_one_tool(name):
    filled, _ = standin.apply(contract.parse(recipe.builtins()[name]), AIToolID.CLAUDE)
    assert not standin.vacant(filled)
    # A model and an effort have to suit the tool that now runs the place.
    assert contract.parse(contract.render(filled)) == filled


@pytest.mark.parametrize("tool", ["antigravity-cli", "cursor", "grok", "opencode", "copilot"])
def test_any_tool_that_can_take_part_is_offered(monkeypatch, tool):
    monkeypatch.setattr(host, "_is_installed", lambda found: found in (tool, AIToolID.VSCODE))
    spec = contract.parse(recipe.builtins()["brief"])
    assert standin.suggest(spec) == tool
    filled, _ = standin.apply(spec, AIToolID(tool))
    assert not standin.vacant(filled)


def test_an_editor_cannot_stand_in(monkeypatch):
    monkeypatch.setattr(host, "_is_installed", lambda tool: tool is AIToolID.VSCODE)
    spec = contract.parse(recipe.builtins()["brief"])
    assert standin.suggest(spec) is None
    with pytest.raises(ValueError, match="cannot take part in a run"):
        standin.apply(spec, AIToolID.VSCODE)


@pytest.mark.parametrize("tool", [AIToolID.GROK, AIToolID.CURSOR, AIToolID.ANTIGRAVITY_CLI])
def test_an_effort_that_needs_a_model_is_cleared(monkeypatch, tool):
    """Comitia refuses one on Grok Build. The others would show it and ignore it."""
    monkeypatch.setattr(host, "_is_installed", lambda found: found is tool)
    spec = contract.parse(recipe.builtins()["pr-review"])
    assert spec.participants["correctness"].effort
    places = standin.vacant(spec)
    filled, _ = standin.apply(spec, tool)
    for who in places:
        seat = filled.roles.get(who) or filled.synthesizer
        assert seat and (seat.tool, seat.model, seat.effort) == (tool, None, None)


def test_a_lead_and_alternatives_can_be_replaced():
    spec = contract.parse("""participants:
  one:
    tool: codex
    model: gpt-6.2-sol
    effort: high
    capacity_candidates: [{tool: codex, model: gpt-6.2-sol}]
  two: {tool: claude}
lead: {tool: codex, authority: decide}
exchange: {type: discussion, visibility: shared}
outputs:
  decision: {type: decision, source: lead}
""")
    filled, note = standin.apply(spec, AIToolID.CLAUDE)
    one = filled.participants["one"]
    assert (one.tool, one.model, one.effort, one.capacity_candidates) == (
        AIToolID.CLAUDE, None, "high", ()
    )
    assert filled.lead and filled.lead.tool is AIToolID.CLAUDE
    assert filled.lead.authority == "decide"
    assert note and "one uses Claude Code" in note and "lead uses Claude Code" in note


def test_the_page_offers_and_checks_the_stand_in(project):
    page = web.Service(
        project.root, can_approve=True, preflight=fake_preflight, spawn=lambda folder: None
    )
    rows = {row["name"]: row for row in page.recipes()["recipes"]}
    assert rows["brief"]["missing"] == ["codex"]
    assert rows["brief"]["missing_names"] == ["Codex CLI"]
    assert rows["brief"]["stand_in"] == {"tool": "claude", "name": "Claude Code"}
    assert rows["second-opinion"]["stand_in"] is None

    request = {"recipe": "brief", "goal": "Ship?", "stand_in": "claude"}
    checked = page.check(request)
    assert {seat["tool"] for seat in checked["plan"]["seats"]} == {"claude"}
    assert "editor uses Claude Code instead of Codex CLI." in checked["warnings"][0]
    # The approved plan is the one with the stand-in.
    assert page.start({**request, "plan_id": checked["plan"]["plan_id"]})["run"] == 1
    with pytest.raises(web.ApiError, match="Codex CLI is not installed here"):
        page.check({**request, "stand_in": "codex"})
    with pytest.raises(web.ApiError):
        page.check({**request, "stand_in": "no-such-tool"})


def test_the_terminal_says_how_to_use_the_stand_in(commands, monkeypatch):
    def preflight(request, **kwargs):
        if request.backend.tool is not AIToolID.CLAUDE:
            raise ValueError("not installed")
        return fake_preflight(request, **kwargs)

    from comitia import service

    monkeypatch.setitem(service.check.keywords, "preflight", preflight)
    runner = CliRunner()
    refused = runner.invoke(cmd.app, ["check", "brief", "--goal", "Ship?"])
    assert refused.exit_code == 2
    assert "add --stand-in claude" in refused.output
    accepted = runner.invoke(
        cmd.app, ["check", "brief", "--goal", "Ship?", "--stand-in", "claude", "--json"]
    )
    assert accepted.exit_code == 0, accepted.output
    assert "editor uses Claude Code instead of Codex CLI." in accepted.stderr
    assert "--stand-in claude" in json.loads(accepted.stdout)["run_command"]
