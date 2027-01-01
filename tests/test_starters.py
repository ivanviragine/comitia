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


def test_setup_preview_never_writes(project, setup_checks):
    runner = CliRunner()
    args = ["setup", "--host", "claude", "--json"]
    planned = runner.invoke(commands.app, [*args, "--preview"])
    assert planned.exit_code == 0, planned.output
    assert json.loads(planned.stdout)["preview"]
    setup_checks.inspect_setup.assert_called_once_with(
        project.root, product="comitia", accounts=False, versions=False
    )
    assert json.loads(planned.stdout)["prerequisites"] == setup_checks.inspect_setup.return_value
    assert not (project.root / ".claude").exists()
    applied = runner.invoke(commands.app, args)
    assert json.loads(applied.stdout)["changes"] == json.loads(planned.stdout)["changes"]
    assert json.loads(applied.stdout)["prerequisites"] == setup_checks.inspect_setup.return_value
    assert (project.root / ".claude/skills/discuss/SKILL.md").is_file()


def test_alias_preserves_unrelated_skills(project, setup_checks):
    local = project.write(".claude/skills/discuss/SKILL.md", "mine")
    shared = project.write(".agents/skills/discuss/SKILL.md", "old")
    runner = CliRunner()
    args = ["setup", "--skill-only", "--host", "antigravity-cli"]
    result = runner.invoke(commands.app, args)
    assert setup_checks.format_setup.return_value in result.output
    assert "--host codex --force" in result.output
    assert shared.read_text() == "old"
    assert runner.invoke(commands.app, [*args, "--force"]).exit_code == 0
    assert shared.read_text() == host.skill_text()
    assert local.read_text() == "mine"


def test_setup_check_only_and_opt_in_accounts(project, setup_checks):
    args = ["setup", "--check", "--accounts", "--host", "claude", "--json"]
    result = CliRunner().invoke(commands.app, args)
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == setup_checks.inspect_setup.return_value
    host.import_module.assert_called_once_with("crossby.prerequisites")
    setup_checks.inspect_setup.assert_called_once_with(
        project.root, product="comitia", accounts=True, versions=True
    )
    assert not (project.root / ".claude").exists()


@pytest.mark.parametrize("option", ["--remove-rules", "--force", "--preview", "--skip-checks"])
def test_check_rejects_conflicting_flags(project, setup_checks, option):
    result = CliRunner().invoke(commands.app, ["setup", "--check", option, "--json"])
    assert result.exit_code == 1 and json.loads(result.stdout)["error"]
    setup_checks.inspect_setup.assert_not_called()
    assert not (project.root / ".claude").exists()


def test_missing_checks_never_block_skill_install(project, setup_checks):
    host.import_module.side_effect = ModuleNotFoundError(name="crossby.prerequisites")
    runner = CliRunner()
    result = runner.invoke(commands.app, ["setup", "--check", "--json"])
    assert result.exit_code == 1
    assert "newer Crossby" in json.loads(result.stdout)["error"]
    assert not (project.root / ".agents").exists()
    result = runner.invoke(commands.app, ["setup", "--host", "codex"])
    assert result.exit_code == 0 and "newer Crossby" in result.output
    assert (project.root / ".agents/skills/discuss/SKILL.md").is_file()


def test_probe_failure_does_not_leak_provider_output(project, setup_checks):
    setup_checks.inspect_setup.side_effect = RuntimeError("sensitive output")
    result = CliRunner().invoke(commands.app, ["setup", "--accounts", "--json"])
    assert result.exit_code == 0 and "sensitive output" not in result.stdout
    assert json.loads(result.stdout)["prerequisites"]["error"]
    assert (project.root / ".claude/skills/discuss/SKILL.md").is_file()


def test_suite_does_not_repeat_checks_or_replace_edits(project, setup_checks):
    local = project.write(".agents/skills/discuss/SKILL.md", "local")
    result = CliRunner().invoke(commands.app, ["setup", "--skill-only", "--skip-checks"])
    assert result.exit_code == 0
    assert local.read_text() == "local"
    assert (project.root / ".grok/skills/discuss/SKILL.md").is_file()
    setup_checks.inspect_setup.assert_not_called()


@pytest.mark.skipif(host.os.name == "nt", reason="Needs symlink privilege")
def test_suite_refuses_to_write_any_skills_through_external_link(project):
    (project.root / ".grok").symlink_to(project.home, target_is_directory=True)
    result = CliRunner().invoke(commands.app, ["setup", "--skill-only", "--skip-checks"])
    assert result.exit_code == 1 and "Cannot write" in result.output
    assert not (project.home / "skills").exists()
    assert not (project.root / ".claude").exists()
