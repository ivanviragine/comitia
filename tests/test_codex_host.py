"""Codex as the host: its own rules make it ask, through the approval path the user set."""

from __future__ import annotations

import json
import shutil
from collections.abc import Sequence
from pathlib import Path

import pytest
from crossby.api import AgentProcess, AIToolID

from comitia import host


@pytest.fixture
def codex(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    """A Codex started in a project, as the nearest agent above comitia."""
    project = tmp_path / "proj"
    (project / ".git").mkdir(parents=True)
    home = tmp_path / "home"
    codex_home = home / ".codex"
    codex_home.mkdir(parents=True)
    monkeypatch.delenv("CODEX_HOME", raising=False)
    _started(monkeypatch, {"project": project}, ["codex", "--model", "gpt-6"])
    monkeypatch.setattr(host, "_invocation", lambda: ("/usr/local/bin/comitia", "/bin/zsh"))
    monkeypatch.setattr(host, "on_path", lambda: True)
    # Codex would run comitia's hook, trusted, unless a test says otherwise.
    monkeypatch.setattr(host, "_codex_hooks", lambda directory, env: [TRUSTED])
    return {"project": project, "home": home, "codex_home": codex_home}


def _started(
    monkeypatch: pytest.MonkeyPatch, codex: dict[str, Path], argv: Sequence[str] | None
) -> None:
    """Codex, started with ``argv`` in the project, as the nearest agent above comitia."""
    agent = AgentProcess(
        4242, AIToolID.CODEX, None if argv is None else tuple(argv), codex["project"]
    )
    monkeypatch.setattr(host, "nearest_agent", lambda: agent)
    monkeypatch.setattr(host, "agent_ancestors", lambda: (agent,))


TRUSTED = {
    "eventName": "preToolUse",
    "handlerType": "command",
    "command": "comitia hook",
    "matcher": "Bash",
    "enabled": True,
    "trustStatus": "trusted",
}


def _hooked(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "hooks.json").write_text(
        json.dumps(
            {
                "hooks": {
                    "PreToolUse": [
                        {"matcher": "Bash", "hooks": [{"type": "command", "command": host.HOOK}]}
                    ]
                }
            }
        )
    )


def _rules(folder: Path, decision: str = "prompt") -> Path:
    path = folder / "rules" / "comitia.rules"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f'prefix_rule(pattern=["comitia", "run"], decision="{decision}")\n')
    return path


def test_codexs_own_approval_counts_when_its_rules_ask_and_the_hook_is_there(
    codex: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    _rules(codex["codex_home"])
    _hooked(codex["codex_home"])
    seen: list[tuple[list[Path], list[str]]] = []

    def decide(rules: list[Path], words: list[str]) -> str:
        seen.append((rules, list(words)))
        return "prompt"

    monkeypatch.setattr(host, "_codex_decision", decide)
    given = ["comitia", "run", "review", "--plan", "0123456789ab"]

    reason = host.refusal(codex["project"], "run", env={}, home=codex["home"], invocation=given)
    assert reason is None
    assert host.approved_via() == "Codex's approval path"
    # Codex's rules judge the command exactly as it was given.
    assert seen == [([codex["codex_home"] / "rules" / "comitia.rules"], given)]


def test_a_codex_that_skips_its_approvals_never_counts(
    codex: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    _rules(codex["codex_home"])
    _hooked(codex["codex_home"])
    monkeypatch.setattr(host, "_codex_decision", lambda rules, words: "prompt")
    _started(monkeypatch, codex, ["codex", "--dangerously-bypass-approvals-and-sandbox"])

    reason = host.refusal(codex["project"], "run", env={}, home=codex["home"])
    assert reason is not None and "skips its approvals" in reason


@pytest.mark.parametrize("decision", ["allow", "forbidden", None])
def test_codex_must_decide_to_ask(
    codex: dict[str, Path], monkeypatch: pytest.MonkeyPatch, decision: str | None
) -> None:
    _rules(codex["codex_home"])
    _hooked(codex["codex_home"])
    monkeypatch.setattr(host, "_codex_decision", lambda rules, words: decision)

    reason = host.refusal(codex["project"], "resume", env={}, home=codex["home"])
    assert reason is not None
    assert "do not make it ask before `comitia resume`" in reason
    assert "comitia setup" in reason


@pytest.mark.parametrize(
    "hooks",
    [
        [],
        None,
        [{**TRUSTED, "trustStatus": "untrusted"}],
        [{**TRUSTED, "trustStatus": "modified"}],
        [{**TRUSTED, "enabled": False}],
        [{**TRUSTED, "matcher": "apply_patch"}],
    ],
)
def test_unless_codex_would_run_the_hook_a_wrapped_command_would_run_unasked(
    codex: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
    hooks: list[dict[str, object]] | None,
) -> None:
    _rules(codex["codex_home"])
    monkeypatch.setattr(host, "_codex_decision", lambda rules, words: "prompt")
    monkeypatch.setattr(host, "_codex_hooks", lambda directory, env: hooks)

    reason = host.refusal(codex["project"], "run", env={}, home=codex["home"])
    assert reason is not None and "/hooks" in reason


@pytest.mark.parametrize(
    "arguments",
    ["codex --disable hooks", "codex --disable=hooks", "codex -c features.hooks=false"],
)
def test_a_codex_with_hooks_turned_off_on_its_command_line_never_counts(
    codex: dict[str, Path], monkeypatch: pytest.MonkeyPatch, arguments: str
) -> None:
    _rules(codex["codex_home"])
    monkeypatch.setattr(host, "_codex_decision", lambda rules, words: "prompt")
    _started(monkeypatch, codex, arguments.split())

    reason = host.refusal(codex["project"], "run", env={}, home=codex["home"])
    assert reason is not None and "cannot count on its approval path" in reason


def test_a_projects_codex_layer_counts_only_when_codex_trusts_the_project(
    codex: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    project_layer = codex["project"] / ".codex"
    _rules(project_layer)
    _hooked(project_layer)
    monkeypatch.setattr(host, "_codex_decision", lambda rules, words: "prompt" if rules else None)

    assert host.refusal(codex["project"], "run", env={}, home=codex["home"]) is not None
    (codex["codex_home"] / "config.toml").write_text(
        f'[projects."{codex["project"]}"]\ntrust_level = "trusted"\n'
    )
    assert host.refusal(codex["project"], "run", env={}, home=codex["home"]) is None


def test_another_agent_is_not_counted_on_yet(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    agent = AgentProcess(7, AIToolID.OPENCODE, ("opencode",), tmp_path)
    monkeypatch.setattr(host, "nearest_agent", lambda: agent)
    reason = host.refusal(tmp_path, "run", env={})
    assert reason is not None and "opencode" in reason


def test_setup_writes_codexs_rule_and_hook_and_keeps_its_hooks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(host.shutil, "which", lambda name: "/usr/local/bin/codex")
    codex_home = tmp_path / ".codex"
    codex_home.mkdir()
    (codex_home / "hooks.json").write_text(
        json.dumps({"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "notify"}]}]}})
    )

    project = tmp_path / "proj"
    project.mkdir()
    changes = host.setup_codex(project, env={}, home=tmp_path, strict=True)

    assert len(changes) == 3
    skill = project / ".agents" / "skills" / "discuss" / "SKILL.md"
    assert skill.read_text() == host.skill_text()
    rules = (codex_home / "rules" / "comitia.rules").read_text()
    for command in host.ASKED:
        assert f'pattern=["comitia", "{command}"], decision="prompt"' in rules
    hooks = json.loads((codex_home / "hooks.json").read_text())
    assert hooks["hooks"]["Stop"][0]["hooks"][0]["command"] == "notify"
    assert host._has_hook(hooks)
    assert host.setup_codex(project, env={}, home=tmp_path, strict=True) == []


def test_setup_does_nothing_without_codex(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(host.shutil, "which", lambda name: None)
    assert host.setup_codex(tmp_path, env={}, home=tmp_path, strict=True) == []
    assert not (tmp_path / ".codex").exists()


@pytest.mark.skipif(shutil.which("codex") is None, reason="needs the Codex CLI")
def test_codex_itself_reads_setups_rules_as_asking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host.setup_codex(tmp_path, env={}, home=tmp_path, strict=True)
    rules = [tmp_path / ".codex" / "rules" / "comitia.rules"]
    for command in host.ASKED:
        assert host._codex_decision(rules, ["comitia", command, "anything"]) == "prompt"
    assert host._codex_decision(rules, ["comitia", "check", "review"]) != "prompt"


@pytest.mark.skipif(shutil.which("codex") is None, reason="needs the Codex CLI")
def test_a_narrower_prompt_rule_does_not_cover_every_run(tmp_path: Path) -> None:
    rules = tmp_path / "mixed.rules"
    rules.write_text(
        'prefix_rule(pattern=["comitia", "run"], decision="allow")\n'
        'prefix_rule(pattern=["comitia", "run", "x"], decision="prompt")\n'
    )
    # What runs is judged, not a made-up argument.
    assert host._codex_decision([rules], ["comitia", "run", "x"]) == "prompt"
    assert host._codex_decision([rules], ["comitia", "run", "prd-review"]) == "allow"


@pytest.mark.skipif(shutil.which("codex") is None, reason="needs the Codex CLI")
def test_codexs_app_server_says_whether_it_would_run_the_hook(tmp_path: Path) -> None:
    codex_home = tmp_path / "codex"
    _hooked(codex_home)
    env = {"CODEX_HOME": str(codex_home)}

    hooks = host._codex_hooks(tmp_path, env)
    assert hooks is not None and not host._codex_runs_hook(hooks)
    [hook] = [item for item in hooks if item.get("command") == "comitia hook"]
    assert hook["trustStatus"] == "untrusted"
    # Trusted, as Codex's /hooks records it.
    (codex_home / "config.toml").write_text(
        f'[hooks.state."{hook["key"]}"]\ntrusted_hash = "{hook["currentHash"]}"\n'
    )
    assert host._codex_runs_hook(host._codex_hooks(tmp_path, env))
    # And not with hooks turned off.
    with (codex_home / "config.toml").open("a") as config:
        config.write("\n[features]\nhooks = false\n")
    assert not host._codex_runs_hook(host._codex_hooks(tmp_path, env))


@pytest.mark.parametrize(
    "arguments",
    [
        "codex exec --ignore-rules",
        "codex -c execpolicy.enabled=false",
        "codex --config=rules=[]",
        "codex exec --ignore-user-config",
        "codex exec --approve-for-me",
        "codex -a never",
        "codex -c approvals_reviewer=auto_review",
        "codex --dangerously-bypass-approvals-and-sandbox",
        # Short options with their values attached, as Codex also takes them.
        "codex -cfeatures.hooks=false",
        "codex -c=approvals_reviewer=auto_review",
        "codex -anever",
    ],
)
def test_a_codex_without_its_rules_never_counts(
    codex: dict[str, Path], monkeypatch: pytest.MonkeyPatch, arguments: str
) -> None:
    _rules(codex["codex_home"])
    monkeypatch.setattr(host, "_codex_decision", lambda rules, words: "prompt")
    _started(monkeypatch, codex, arguments.split())

    reason = host.refusal(codex["project"], "run", env={}, home=codex["home"])
    assert reason is not None and "cannot count on its approval path" in reason


def test_a_profile_that_changes_hooks_is_refused_and_one_that_does_not_is_not(
    codex: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    _rules(codex["codex_home"])
    monkeypatch.setattr(host, "_codex_decision", lambda rules, words: "prompt")
    (codex["codex_home"] / "fast.config.toml").write_text('model = "gpt-6-mini"\n')
    (codex["codex_home"] / "loose.config.toml").write_text("[features]\nhooks = false\n")

    _started(monkeypatch, codex, ["codex", "--profile", "fast"])
    assert host.refusal(codex["project"], "run", env={}, home=codex["home"]) is None
    _started(monkeypatch, codex, ["codex", "-p", "loose"])
    reason = host.refusal(codex["project"], "run", env={}, home=codex["home"])
    assert reason is not None and "profile `loose`" in reason


def test_a_codex_pointed_at_another_folder_is_judged_by_that_folder(
    codex: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    other = codex["project"].parent / "other"
    other.mkdir()
    seen: list[Path] = []

    def hooks(directory: Path, env: object) -> list[dict[str, object]]:
        seen.append(directory)
        return [TRUSTED]

    _rules(codex["codex_home"])
    monkeypatch.setattr(host, "_codex_decision", lambda rules, words: "prompt")
    monkeypatch.setattr(host, "_codex_hooks", hooks)
    _started(monkeypatch, codex, f"codex -C {other}".split())

    assert host.refusal(codex["project"], "run", env={}, home=codex["home"]) is None
    assert seen == [other.resolve()]


def test_an_attached_profile_or_folder_is_read_as_given(
    codex: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    _rules(codex["codex_home"])
    monkeypatch.setattr(host, "_codex_decision", lambda rules, words: "prompt")
    (codex["codex_home"] / "loose.config.toml").write_text("[features]\nhooks = false\n")
    _started(monkeypatch, codex, ["codex", "-ploose"])

    reason = host.refusal(codex["project"], "run", env={}, home=codex["home"])
    assert reason is not None and "profile `loose`" in reason
    assert host._codex_words(["codex", f"-C{codex['project']}", "-mgpt-6"]) == [
        "codex",
        "-C",
        str(codex["project"]),
        "-m",
        "gpt-6",
    ]


@pytest.mark.parametrize(
    "override",
    [
        "features = { hooks = false }",
        'features = { "\\u0068ooks" = false }',
        '"feat\\u0075res"."hooks" = false',
        "model=gpt-6",
    ],
)
def test_any_configuration_on_the_command_line_is_refused_however_it_is_spelled(
    codex: dict[str, Path], monkeypatch: pytest.MonkeyPatch, override: str
) -> None:
    _rules(codex["codex_home"])
    monkeypatch.setattr(host, "_codex_decision", lambda rules, words: "prompt")
    for given in (["-c", override], [f"--config={override}"], ["--enable", "hooks"]):
        _started(monkeypatch, codex, ["codex", *given])
        reason = host.refusal(codex["project"], "run", env={}, home=codex["home"])
        assert reason is not None and "configuration given on its command line" in reason


def test_a_codex_whose_command_line_cannot_be_read_never_counts(
    codex: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    _rules(codex["codex_home"])
    monkeypatch.setattr(host, "_codex_decision", lambda rules, words: "prompt")
    _started(monkeypatch, codex, None)
    reason = host.refusal(codex["project"], "run", env={}, home=codex["home"])
    assert reason is not None and "cannot read the command line of the Codex" in reason


DAEMON = "/Users/me/.codex/packages/app-server-daemon/releases/0.171.0/bin/codex"


@pytest.mark.parametrize(
    "argv",
    [
        # The shared background server a plain `codex` runs its sessions in.
        [DAEMON, "app-server", "--listen", "unix://", "--managed-daemon"],
        # Codex's IDE extension, and its desktop app with its own configuration.
        ["codex", "app-server"],
        ["/Applications/ChatGPT.app/codex", "-c", "features.x=true", "app-server", "--analytics"],
        ["codex", "exec-server", "--remote", "wss://example.test"],
        ["codex", "--managed-daemon"],
    ],
)
def test_a_session_run_in_one_of_codexs_servers_never_counts(
    codex: dict[str, Path], monkeypatch: pytest.MonkeyPatch, argv: list[str]
) -> None:
    _rules(codex["codex_home"])
    monkeypatch.setattr(host, "_codex_decision", lambda rules, words: "prompt")
    _started(monkeypatch, codex, argv)
    reason = host.refusal(codex["project"], "run", env={}, home=codex["home"])
    assert reason is not None and "background server" in reason
    assert "codex resume --no-daemon" in reason


def test_a_codex_command_that_is_no_session_never_counts(
    codex: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    _rules(codex["codex_home"])
    monkeypatch.setattr(host, "_codex_decision", lambda rules, words: "prompt")
    _started(monkeypatch, codex, ["codex", "sandbox", "macos", "--", "sh"])
    reason = host.refusal(codex["project"], "run", env={}, home=codex["home"])
    assert reason is not None and "not a Codex session you started" in reason


@pytest.mark.parametrize(
    "arguments",
    [
        [],
        ["--no-daemon"],
        ["--no-daemon", "Run comitia check"],
        ["resume", "--no-daemon", "01a20070-c0cb-7380-b585-62645c501b44"],
        ["exec", "review this"],
        ["-m", "gpt-6", "fork", "--last"],
        # A value, or a prompt after `--`, that happens to name a server is no subcommand.
        ["--model", "app-server"],
        ["--", "app-server"],
    ],
)
def test_a_codex_session_the_user_started_counts(
    codex: dict[str, Path], monkeypatch: pytest.MonkeyPatch, arguments: list[str]
) -> None:
    _rules(codex["codex_home"])
    monkeypatch.setattr(host, "_codex_decision", lambda rules, words: "prompt")
    _started(monkeypatch, codex, ["codex", *arguments])
    assert host.refusal(codex["project"], "run", env={}, home=codex["home"]) is None


THREAD = "01a1fe58-31b9-73a3-9228-359e233b4bce"
# What a plain `codex` with the automatic reviewer gave its conversations (Codex 0.171).
RULES_OFF = {
    "granular": {
        "mcp_elicitations": True,
        "request_permissions": True,
        "rules": False,
        "sandbox_approval": False,
        "skill_approval": False,
    }
}


def _conversation(codex_home: Path, policies: list[object], day: str = "21") -> Path:
    """A Codex conversation's log: one turn per approval setting, the last one latest."""
    folder = codex_home / "sessions" / "2026" / "11" / day
    folder.mkdir(parents=True, exist_ok=True)
    log = folder / f"rollout-2026-11-{day}T18-03-49-{THREAD}.jsonl"
    entries = [{"type": "session_meta", "payload": {"id": THREAD}}]
    entries += [
        {"type": "turn_context", "payload": {"approval_policy": policy}} for policy in policies
    ]
    log.write_text("".join(json.dumps(entry) + "\n" for entry in entries), encoding="utf-8")
    return log


@pytest.mark.parametrize("policy", [RULES_OFF, "never"])
def test_a_conversation_that_turns_down_what_its_rules_ask_is_told_how_to_change_it(
    codex: dict[str, Path], monkeypatch: pytest.MonkeyPatch, policy: object
) -> None:
    _rules(codex["codex_home"])
    monkeypatch.setattr(host, "_codex_decision", lambda rules, words: "prompt")
    _conversation(codex["codex_home"], ["on-request", policy])
    env = {"CODEX_THREAD_ID": THREAD}

    reason = host.refusal(codex["project"], "run", env=env, home=codex["home"])
    assert reason is not None and "/permissions" in reason and "Ask for approval" in reason
    # Inside the sandbox too, where that is the first thing to change.
    sandboxed = {**env, "CODEX_SANDBOX": "seatbelt"}
    assert host.refusal(codex["project"], "run", env=sandboxed, home=codex["home"]) == reason


def test_only_the_conversations_latest_setting_counts(
    codex: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    _rules(codex["codex_home"])
    monkeypatch.setattr(host, "_codex_decision", lambda rules, words: "prompt")
    env = {"CODEX_THREAD_ID": THREAD}
    # The user chose "Ask for approval" in `/permissions`: the next turn asks.
    _conversation(codex["codex_home"], [RULES_OFF, "on-request"])
    assert host.refusal(codex["project"], "run", env=env, home=codex["home"]) is None

    # Carried on into a newer log (as `codex resume` may), whose setting is the one in force.
    newer = _conversation(codex["codex_home"], [RULES_OFF], day="22")
    import os

    os.utime(newer, (2_000_000_000, 2_000_000_000))
    assert host.refusal(codex["project"], "run", env=env, home=codex["home"]) is not None
    # A conversation comitia cannot find says nothing either way.
    other = {"CODEX_THREAD_ID": "01a20311-3bfe-7cd0-acec-c9815a1f909c"}
    assert host.refusal(codex["project"], "run", env=other, home=codex["home"]) is None
    assert (
        host.refusal(codex["project"], "run", env={"CODEX_THREAD_ID": "../*"}, home=codex["home"])
        is None
    )


def test_a_file_comitia_may_not_use_is_named_with_what_to_do(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import sys

    from comitia import cli

    def refuse() -> None:
        raise PermissionError(1, "Operation not permitted", "/home/me/.comitia/projects/p")

    from comitia import commands

    monkeypatch.setattr(commands, "app", refuse)
    for argv, stream in ((["comitia", "check", "x"], "err"), (["comitia", "--json"], "out")):
        monkeypatch.setattr(sys, "argv", argv)
        with pytest.raises(SystemExit) as stopped:
            cli.main()
        assert stopped.value.code == cli.EXIT_ERROR
        said = getattr(capsys.readouterr(), stream)
        assert "/home/me/.comitia/projects/p" in said and "outside the sandbox" in said
        assert "Traceback" not in said
    assert json.loads(said)["error"].startswith("comitia was not allowed")


def test_setup_under_host_writes_only_codexs_skill(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(host.shutil, "which", lambda name: "/usr/local/bin/codex")
    project = tmp_path / "proj"
    project.mkdir()

    changes = host.setup_codex(project, env={}, home=tmp_path, strict=False)

    assert len(changes) == 1
    assert (project / ".agents" / "skills" / "discuss" / "SKILL.md").is_file()
    assert not (tmp_path / ".codex" / "rules").exists()
    assert not (tmp_path / ".codex" / "hooks.json").exists()
