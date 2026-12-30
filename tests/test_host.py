"""Skill setup and explicit cleanup of older installations."""

import json

import pytest
from typer.testing import CliRunner

from comitia import commands, host, store


def test_remove_only_managed_rules(project, monkeypatch):
    monkeypatch.setattr(host.Path, "home", lambda: project.home)
    codex = project.home / "my-codex"
    monkeypatch.setenv("CODEX_HOME", str(codex))
    custom = {"matcher": "Bash", "hooks": [{"type": "command", "command": "my check"}]}
    managed = {"matcher": "Bash", "hooks": [{"type": "command", "command": "comitia hook"}]}
    claude = project.root / ".claude/settings.json"
    store.write_json(
        claude,
        {
            "permissions": {
                "ask": ["Bash(comitia run:*)", "Bash(other:*)"],
                "allow": ["Bash(comitia check:*)", "Bash(comitia own:*)"],
            },
            "hooks": {"PreToolUse": [custom, managed]},
            "sandbox": {"excludedCommands": ["comitia", "other"]},
        },
    )
    store.write_json(codex / "hooks.json", {"hooks": {"PreToolUse": [custom, managed]}})
    rules = codex / "rules/comitia.rules"
    store.write_text(
        rules,
        'prefix_rule(pattern=["comitia", "run"], decision="prompt", '
        'justification="only the user may approve comitia run")\n# my rules\n',
    )
    rules.write_bytes(rules.read_text().replace("\n", "\r\n").encode("utf-8"))
    rule_file_id = rules.stat().st_ino
    agy = project.home / ".gemini/config/hooks.json"
    store.write_json(
        agy,
        {
            "other": {},
            "comitia": {
                "PreToolUse": [
                    {
                        "matcher": "run_command|send_command_input|shell_exec",
                        "hooks": [{"type": "command", "command": "/bin/comitia hook antigravity"}],
                    },
                ]
            },
        },
    )
    cursor = project.home / ".cursor/hooks.json"
    manual = {"command": "comitia hook cursor --custom", "failClosed": True}
    store.write_json(
        cursor,
        {
            "hooks": {
                "beforeShellExecution": [
                    manual,
                    {"command": "comitia hook cursor", "failClosed": True},
                ]
            }
        },
    )
    cursor.write_bytes(b"\xef\xbb\xbf" + cursor.read_bytes())
    runner = CliRunner()
    args = ["setup", "--remove-rules", "--json"]
    preview = json.loads(runner.invoke(commands.app, [*args, "--preview"]).output)
    assert len(preview["changes"]) == 5
    assert managed in store.read_json(claude)["hooks"]["PreToolUse"]
    assert json.loads(runner.invoke(commands.app, args).output)["changes"] == preview["changes"]
    assert not json.loads(runner.invoke(commands.app, args).output)["changes"]
    data = store.read_json(claude)
    assert data["permissions"] == {"ask": ["Bash(other:*)"], "allow": ["Bash(comitia own:*)"]}
    assert data["sandbox"]["excludedCommands"] == ["other"]
    assert (
        data["hooks"] == store.read_json(codex / "hooks.json")["hooks"] == {"PreToolUse": [custom]}
    )
    assert rules.read_bytes() == b"# my rules\r\n"
    assert rules.stat().st_ino == rule_file_id
    assert store.read_json(agy) == {"other": {}}
    assert store.read_json(cursor)["hooks"]["beforeShellExecution"] == [manual]


@pytest.mark.parametrize("dialect", ["", "antigravity", "cursor"])
def test_old_hooks_remain_callable(dialect):
    args = ["hook", dialect] if dialect else ["hook"]
    result = CliRunner().invoke(commands.app, args, input='{"command":"comitia run"}')
    assert result.exit_code == 0
    assert result.output.strip() == ("{}" if dialect == "cursor" else "")


@pytest.mark.skipif(host.os.name == "nt", reason="POSIX symlink and permission bits")
def test_keep_linked_legacy_settings_and_unrelated_permissions(project, monkeypatch):
    monkeypatch.setattr(host.Path, "home", lambda: project.home)
    path = project.write("shared.json", json.dumps({
        "permissions": {"ask": ["Bash(comitia run:*)", "custom"]},
        "hooks": {"beforeShellExecution": [{"command": "comitia hook cursor", "failClosed": True}]},
    }))
    path.chmod(0o640)
    settings = project.root / ".claude/settings.json"
    settings.parent.mkdir()
    settings.symlink_to(path)
    cursor = project.home / ".cursor/hooks.json"
    cursor.parent.mkdir()
    cursor.symlink_to(path)
    host.remove_rules(project.root, ["claude", "cursor"], preview=False)
    assert settings.is_symlink() and path.stat().st_mode & 0o777 == 0o640
    assert store.read_json(path)["permissions"]["ask"] == ["custom"]
    assert store.read_json(path)["hooks"]["beforeShellExecution"] == []
