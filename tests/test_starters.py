import json

import pytest
from typer.testing import CliRunner

from comitia import commands, host


def test_details_only_when_requested(project, monkeypatch):
    monkeypatch.setenv("PATH", "")
    project.write("recipes/plan-codex.yml", "invalid")
    runner = CliRunner()
    base = ["recipe", "list", "--json"]
    assert "details" not in json.loads(runner.invoke(commands.app, base).output)
    result = runner.invoke(commands.app, [*base, "--details"])
    rows = {r["name"]: r for r in json.loads(result.output)["details"]}
    assert json.loads(result.output)["invalid"] == ["plan-codex"]
    assert "plan-codex" not in rows
    assert rows["plan-claude"]["primary_type"] == "findings"
    assert rows["plan-antigravity"]["missing"] == ["antigravity-cli"]
    assert rows["brief"]["primary_type"] == "document"
    assert rows["human-council"]["human"]


@pytest.mark.parametrize("folder", [".claude/skills", ".agents/skills"])
def test_full_install_keeps_edits(project, folder):
    from pathlib import Path

    path = project.root / folder / "discuss/SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"local changes")
    assert "kept existing" in host._install_skill(project.root, Path(folder))[0]
    assert path.read_bytes() == b"local changes"
    host._install_skill(project.root, Path(folder), force=True)
    assert path.read_text() == host.skill_text()
    path.write_bytes(host.skill_text().replace("\n", "\r\n").encode())
    assert host._install_skill(project.root, Path(folder)) == []


def test_setup_preview_never_writes(project):
    runner = CliRunner()
    args = ["setup", "--host", "claude", "--json"]
    planned = runner.invoke(commands.app, [*args, "--preview"])
    assert planned.exit_code == 0, planned.output
    assert json.loads(planned.stdout)["preview"]
    assert not (project.root / ".claude").exists()
    applied = runner.invoke(commands.app, args)
    assert json.loads(applied.stdout)["changes"] == json.loads(planned.stdout)["changes"]


def test_alias_preserves_unrelated_skills(project):
    local = project.write(".claude/skills/discuss/SKILL.md", "mine")
    shared = project.write(".agents/skills/discuss/SKILL.md", "old")
    runner = CliRunner()
    args = ["setup", "--skill-only", "--host", "antigravity-cli"]
    result = runner.invoke(commands.app, args)
    assert "--host codex --force" in result.output
    assert shared.read_text() == "old"
    assert runner.invoke(commands.app, [*args, "--force"]).exit_code == 0
    assert shared.read_text() == host.skill_text()
    assert local.read_text() == "mine"
