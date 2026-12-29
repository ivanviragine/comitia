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
