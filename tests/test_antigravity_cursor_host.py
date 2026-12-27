"""Antigravity and Cursor as the host: comitia's hook makes each ask before a run."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

import pytest
from crossby.api import AgentProcess, AIToolID
from typer.testing import CliRunner

from comitia import commands as cmd
from comitia import host

PLAIN = "comitia run review --plan 0123456789ab"
WRAPPED = "env comitia run review --plan 0123456789ab"


def _started(
    monkeypatch: pytest.MonkeyPatch,
    paths: dict[str, Path],
    tool: AIToolID,
    argv: Sequence[str] | None,
) -> None:
    """``tool``, started with ``argv`` in the project, as the nearest agent above comitia."""
    agent = AgentProcess(4243, tool, None if argv is None else tuple(argv), paths["project"])
    monkeypatch.setattr(host, "nearest_agent", lambda: agent)
    monkeypatch.setattr(host, "agent_ancestors", lambda: (agent,))


# -- the hook, in each host's dialect ------------------------------------------------------


def _antigravity(command: str, tool: str = "run_command") -> str:
    key = "CommandLine" if tool == "run_command" else "Input"
    return json.dumps(
        {
            "hookEventName": "PreToolUse",
            "toolCall": {"id": "call_1", "name": tool, "args": {key: command}},
        }
    )


def test_antigravity_always_asks_about_the_plain_command_and_refuses_a_wrapped_one() -> None:
    assert host.hook_decision(_antigravity(PLAIN), "antigravity") == {
        "decision": "force_ask",
        "reason": host.ASK_REASON,
    }
    refused = host.hook_decision(_antigravity(WRAPPED), "antigravity")
    assert refused == {"decision": "deny", "reason": host.HOOK_REASON}
    # Anything else gets no answer, which leaves it to Antigravity: `{}` would refuse it.
    assert host.hook_decision(_antigravity("ls -la"), "antigravity") is None
    assert host.hook_decision(_antigravity("comitia check review"), "antigravity") is None


def test_antigravity_refuses_a_run_typed_into_a_running_shell() -> None:
    sent = _antigravity(PLAIN, tool="send_command_input")
    assert host.hook_decision(sent, "antigravity") == {
        "decision": "deny",
        "reason": host.HOOK_REASON,
    }
    assert host.hook_decision(_antigravity("y", tool="send_command_input"), "antigravity") is None


def test_cursor_asks_about_the_plain_command_and_refuses_a_wrapped_one() -> None:
    def ask(command: str) -> dict[str, object] | None:
        return host.hook_decision(json.dumps({"command": command, "cwd": ""}), "cursor")

    assert ask(PLAIN) == {"permission": "ask", "user_message": host.ASK_REASON}
    assert ask(WRAPPED) == {
        "permission": "deny",
        "user_message": host.HOOK_REASON,
        "agent_message": host.HOOK_REASON,
    }
    # An empty answer leaves it to Cursor; no answer at all, its hook refuses.
    assert ask("ls -la") == {}


@pytest.mark.parametrize("dialect", ["antigravity", "cursor"])
def test_a_hook_that_cannot_read_its_input_refuses_only_what_names_comitia(dialect: str) -> None:
    refused = host.hook_decision(f"not json {PLAIN}", dialect)
    assert refused is not None and "deny" in refused.values()
    assert host.hook_decision("not json at all", dialect) == (
        None if dialect == "antigravity" else {}
    )


def test_the_hook_command_speaks_each_dialect() -> None:
    runner = CliRunner()
    done = runner.invoke(cmd.app, ["hook", "cursor"], input=json.dumps({"command": "ls"}))
    assert done.exit_code == 0 and json.loads(done.output) == {}
    done = runner.invoke(cmd.app, ["hook", "antigravity"], input=_antigravity("ls"))
    assert done.exit_code == 0 and done.output == ""
    done = runner.invoke(cmd.app, ["hook", "antigravity"], input=_antigravity(PLAIN))
    assert json.loads(done.output)["decision"] == "force_ask"
    done = runner.invoke(cmd.app, ["hook", "elsewhere"], input="{}")
    assert done.exit_code != 0


def _installed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """comitia, Antigravity and Cursor installed in one folder; comitia's is real."""
    folder = tmp_path / "bin"
    folder.mkdir()
    program = folder / "comitia"
    program.write_text("#!/bin/sh\n")
    program.chmod(0o755)
    monkeypatch.setattr(host.shutil, "which", lambda name: str(folder / name))
    monkeypatch.setattr(host, "_is_installed", lambda tool: tool is AIToolID.CURSOR)
    return folder


# -- Antigravity ---------------------------------------------------------------------------


@pytest.fixture
def antigravity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    """An Antigravity started in a project, as the nearest agent above comitia."""
    project = tmp_path / "proj"
    project.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    _started(monkeypatch, {"project": project}, AIToolID.ANTIGRAVITY_CLI, ["agy"])
    monkeypatch.setattr(host, "_invocation", lambda: ("/usr/local/bin/comitia", "/bin/zsh"))
    monkeypatch.setattr(host, "on_path", lambda: True)
    _installed(tmp_path, monkeypatch)
    return {"project": project, "home": home, "hooks": home / ".gemini" / "config" / "hooks.json"}


def _refusal(paths: dict[str, Path]) -> str | None:
    return host.refusal(paths["project"], "run", env={}, home=paths["home"])


def test_antigravity_counts_once_setup_put_the_hook_where_it_loads_first(
    antigravity: dict[str, Path],
) -> None:
    reason = _refusal(antigravity)
    assert reason is not None and "hooks.json" in reason

    changes = host.setup_antigravity(antigravity["project"], home=antigravity["home"], strict=True)
    assert any("always asks you" in change for change in changes)
    assert (antigravity["project"] / ".agents" / "skills" / "discuss" / "SKILL.md").is_file()
    assert _refusal(antigravity) is None
    assert host.approved_via() == "Antigravity's approval prompt"
    # Run again, nothing changes.
    assert (
        host.setup_antigravity(antigravity["project"], home=antigravity["home"], strict=True) == []
    )


def test_antigravity_setup_keeps_the_users_own_hooks(antigravity: dict[str, Path]) -> None:
    antigravity["hooks"].parent.mkdir(parents=True)
    # Written with a byte order mark, which Antigravity reads.
    antigravity["hooks"].write_text(
        "﻿" + json.dumps({"lint": {"PostToolUse": []}}), encoding="utf-8"
    )
    host.setup_antigravity(antigravity["project"], home=antigravity["home"], strict=True)
    hooks = json.loads(antigravity["hooks"].read_text())
    assert set(hooks) == {"lint", "comitia"}
    assert _refusal(antigravity) is None


@pytest.mark.parametrize(
    "arguments",
    [
        ["agy", "--dangerously-skip-permissions"],
        ["agy", "--dangerously-skip-permissions=true", "-i", "hello"],
        ["agy", "--settings", '{"permissions": {}}'],
        ["agy", "--settings={}"],
    ],
)
def test_an_antigravity_started_to_skip_or_reset_its_permissions_never_counts(
    antigravity: dict[str, Path], monkeypatch: pytest.MonkeyPatch, arguments: list[str]
) -> None:
    host.setup_antigravity(antigravity["project"], home=antigravity["home"], strict=True)
    _started(monkeypatch, antigravity, AIToolID.ANTIGRAVITY_CLI, arguments)
    assert _refusal(antigravity) is not None
    # A prompt that only mentions one is not the option.
    _started(monkeypatch, antigravity, AIToolID.ANTIGRAVITY_CLI, ["agy", "-i", "why --settings?"])
    assert _refusal(antigravity) is None


def test_an_antigravity_whose_command_line_cannot_be_read_never_counts(
    antigravity: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    host.setup_antigravity(antigravity["project"], home=antigravity["home"], strict=True)
    assert _refusal(antigravity) is None
    _started(monkeypatch, antigravity, AIToolID.ANTIGRAVITY_CLI, None)
    reason = _refusal(antigravity)
    assert reason is not None and "cannot read the command line of the Antigravity" in reason


@pytest.mark.parametrize(
    "spec",
    [
        {"enabled": False},
        {"matcher": "run_command"},
        {"command": "comitia hook"},
    ],
)
def test_a_hook_that_is_off_or_misses_a_shell_tool_does_not_count(
    antigravity: dict[str, Path], spec: dict[str, object]
) -> None:
    group: dict[str, object] = {
        "matcher": spec.get("matcher", "run_command|send_command_input|shell_exec"),
        "hooks": [{"type": "command", "command": spec.get("command", host.ANTIGRAVITY_HOOK)}],
    }
    named: dict[str, object] = {"PreToolUse": [group]}
    if "enabled" in spec:
        named["enabled"] = spec["enabled"]
    antigravity["hooks"].parent.mkdir(parents=True)
    antigravity["hooks"].write_text(json.dumps({"comitia": named}))
    assert _refusal(antigravity) is not None
    # A matcher for every tool covers them all.
    group["matcher"] = "*"
    group["hooks"] = [{"command": host.ANTIGRAVITY_HOOK}]
    antigravity["hooks"].write_text(json.dumps({"comitia": {"PreToolUse": [group]}}))
    assert _refusal(antigravity) is None


def test_a_project_hook_of_the_same_name_or_hook_settings_do_not_count(
    antigravity: dict[str, Path],
) -> None:
    host.setup_antigravity(antigravity["project"], home=antigravity["home"], strict=True)
    project_hooks = antigravity["project"] / ".agents" / "hooks.json"
    project_hooks.write_text(json.dumps({"lint": {"PostToolUse": []}}))
    assert _refusal(antigravity) is None
    project_hooks.write_text(json.dumps({"comitia": {"enabled": False}}))
    reason = _refusal(antigravity)
    assert reason is not None and str(project_hooks) in reason
    project_hooks.write_text("{ not json")
    assert _refusal(antigravity) is not None
    project_hooks.unlink()

    settings = antigravity["home"] / ".gemini" / "antigravity-cli" / "settings.json"
    settings.parent.mkdir(parents=True)
    settings.write_text(json.dumps({"permissions": {"allow": ["command(ls)"]}}))
    assert _refusal(antigravity) is None
    settings.write_text(json.dumps({"defaultHooksPath": "/elsewhere"}))
    assert _refusal(antigravity) is not None


def test_under_antigravity_a_wrapped_start_is_refused_on_its_own(
    antigravity: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    host.setup_antigravity(antigravity["project"], home=antigravity["home"], strict=True)
    monkeypatch.setattr(host, "_invocation", lambda: ("/x/comitia", "uv"))
    reason = _refusal(antigravity)
    assert reason is not None and "plain `comitia` command" in reason


# -- Cursor -------------------------------------------------------------------------------


@pytest.fixture
def cursor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    """A Cursor started in a project, as the nearest agent above comitia."""
    project = tmp_path / "proj"
    project.mkdir()
    home = tmp_path / "home"
    (home / ".cursor").mkdir(parents=True)
    _started(
        monkeypatch,
        {"project": project},
        AIToolID.CURSOR,
        ["/x/bin/cursor-agent", "--use-system-ca", "/x/index.js"],
    )
    monkeypatch.setattr(host, "_invocation", lambda: ("/usr/local/bin/comitia", "/bin/zsh"))
    monkeypatch.setattr(host, "on_path", lambda: True)
    _installed(tmp_path, monkeypatch)
    return {"project": project, "home": home, "config": home / ".cursor" / "cli-config.json"}


def test_cursor_counts_once_setup_put_its_hook_in(cursor: dict[str, Path]) -> None:
    reason = _refusal(cursor)
    assert reason is not None and "hook" in reason

    changes = host.setup_cursor(cursor["project"], home=cursor["home"], strict=True)
    assert any("Cursor now asks" in change for change in changes)
    hooks = json.loads((cursor["home"] / ".cursor" / "hooks.json").read_text())
    # By comitia's full path: Cursor's app may not have it on its PATH.
    program = cursor["project"].parent / "bin" / "comitia"
    assert hooks["hooks"]["beforeShellExecution"] == [
        {"command": f"{program} hook cursor", "failClosed": True}
    ]
    assert _refusal(cursor) is None
    assert host.approved_via() == "Cursor's approval path"
    assert host.setup_cursor(cursor["project"], home=cursor["home"], strict=True) == []


def test_a_project_hook_counts_too_but_not_one_that_lets_a_broken_hook_through(
    cursor: dict[str, Path],
) -> None:
    hooks = cursor["project"] / ".cursor" / "hooks.json"
    hooks.parent.mkdir()
    entry: dict[str, object] = {"command": host.CURSOR_HOOK}
    hooks.write_text(json.dumps({"version": 1, "hooks": {"beforeShellExecution": [entry]}}))
    assert _refusal(cursor) is not None
    entry["failClosed"] = True
    hooks.write_text(json.dumps({"version": 1, "hooks": {"beforeShellExecution": [entry]}}))
    assert _refusal(cursor) is None


@pytest.mark.parametrize("flag", ["--force", "-f", "--yolo", "-pf", "--force=true"])
def test_a_cursor_started_to_run_everything_never_counts(
    cursor: dict[str, Path], monkeypatch: pytest.MonkeyPatch, flag: str
) -> None:
    host.setup_cursor(cursor["project"], home=cursor["home"], strict=True)
    _started(monkeypatch, cursor, AIToolID.CURSOR, ["/x/bin/cursor-agent", "/x/index.js", flag])
    reason = _refusal(cursor)
    assert reason is not None and "--force" in reason


def test_a_cursor_whose_command_line_cannot_be_read_never_counts(
    cursor: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    host.setup_cursor(cursor["project"], home=cursor["home"], strict=True)
    assert _refusal(cursor) is None
    _started(monkeypatch, cursor, AIToolID.CURSOR, None)
    reason = _refusal(cursor)
    assert reason is not None and "cannot read the command line of the Cursor" in reason


@pytest.mark.parametrize(
    ("config", "counts"),
    [
        ({"approvalMode": "allowlist"}, True),
        ({"approvalMode": "auto-review"}, True),
        ({"approvalMode": "unrestricted"}, False),
        ({"permissions": {"allow": ["Shell(ls)", "Read(**)"]}}, True),
        ({"permissions": {"allow": ["Shell(comitia)"]}}, False),
        ({"permissions": {"allow": ["Shell(comitia run)"]}}, False),
        ({"permissions": {"allow": ["Shell(com*)"]}}, False),
        ({"permissions": {"allow": ["Shell(*)"]}}, False),
    ],
)
def test_cursors_approval_mode_and_allow_rules_decide_whether_it_asks(
    cursor: dict[str, Path], config: dict[str, object], counts: bool
) -> None:
    host.setup_cursor(cursor["project"], home=cursor["home"], strict=True)
    cursor["config"].write_text(json.dumps(config))
    assert (_refusal(cursor) is None) is counts


def test_a_projects_cursor_settings_count_from_the_folder_it_works_in(
    cursor: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    host.setup_cursor(cursor["project"], home=cursor["home"], strict=True)
    other = cursor["project"].parent / "other"
    (other / ".cursor").mkdir(parents=True)
    (other / ".cursor" / "cli.json").write_text(
        json.dumps({"permissions": {"allow": ["Shell(comitia)"]}})
    )
    assert _refusal(cursor) is None
    _started(
        monkeypatch,
        cursor,
        AIToolID.CURSOR,
        ["/x/bin/cursor-agent", "/x/index.js", "--workspace", str(other)],
    )
    reason = _refusal(cursor)
    assert reason is not None and str(other) in reason


def test_a_hook_by_a_path_that_is_gone_does_not_count(
    cursor: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host.setup_cursor(cursor["project"], home=cursor["home"], strict=True)
    assert _refusal(cursor) is None
    (tmp_path / "bin" / "comitia").unlink()
    assert _refusal(cursor) is not None
    # Without a path to write, setup writes the bare command, found on PATH.
    monkeypatch.setattr(host.shutil, "which", lambda name: None)
    assert host._hook_command("cursor") == "comitia hook cursor"
    entry = {"command": "comitia hook cursor; rm -rf x"}
    assert not host._is_dialect_hook(entry, "cursor")


def test_setup_under_host_writes_only_the_skill_for_antigravity_and_cursor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _installed(tmp_path, monkeypatch)
    project = tmp_path / "proj"
    project.mkdir()
    home = tmp_path / "home"

    assert host.setup_antigravity(project, home=home, strict=False)
    assert host.setup_cursor(project, home=home, strict=False) == []  # the same skill

    assert (project / ".agents" / "skills" / "discuss" / "SKILL.md").is_file()
    assert not (home / ".gemini" / "config" / "hooks.json").exists()
    assert not (home / ".cursor" / "hooks.json").exists()


def test_unified_alias_is_grok_and_setup_keeps_cursor_hooks_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    home = tmp_path / "home"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    grok = bin_dir / "grok"
    grok.write_text("#!/bin/sh\nprintf 'grok 2.0.9 [unified]\\n'\n")
    grok.chmod(0o755)
    (bin_dir / "agent").symlink_to(grok)
    (bin_dir / "cursor-agent").symlink_to(grok)
    monkeypatch.setenv("PATH", str(bin_dir))
    # Crossby also looks for Cursor's own install under the home folder, where the
    # unified installer leaves it, so keep a real one on this machine out of the test.
    monkeypatch.setenv("HOME", str(home))
    _started(monkeypatch, {"project": project}, AIToolID.GROK, [str(bin_dir / "cursor-agent")])

    assert host.setup_cursor(project, home=home, strict=True) == []
    assert not (home / ".cursor" / "hooks.json").exists()
    assert host.setup_grok(project, strict=True)
    assert (project / ".grok/skills/discuss/SKILL.md").is_file()
    reason = host.refusal(project, "run", env={}, home=home)
    assert reason is not None and "cannot verify Grok Build's approval" in reason
