"""Claude Code's prompt counts only where the running Claude Code reads the rule and the hook."""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import pytest
from conftest import Project
from crossby import api
from crossby.api import AgentProcess, AIToolID
from typer.testing import CliRunner

from comitia import cli, host
from comitia import commands as cmd

runner = CliRunner()


# -- the hook ------------------------------------------------------------------------------


def _decide(command: str) -> str | None:
    payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": command}})
    decision = host.hook_decision(payload)
    return None if decision is None else decision["hookSpecificOutput"]["permissionDecision"]


@pytest.mark.parametrize(
    "command",
    [
        "comitia run review --material PRD.md --plan 0123456789ab",
        "cd ~/proj && comitia run review --plan 0123456789ab",
        "comitia resume 7",
        "comitia resume 3 --role reader --reply ready",
        # Code that imports comitia's modules starts nothing.
        'python -c "from comitia import engine; print(engine.DISCUSSION_FILE)"',
        "python3 - <<'PY'\nfrom comitia import plan\nPY",
        # A variable set in front of a command that changes nothing.
        "COMITIA_HOME=/tmp/x comitia check review --material PRD.md",
        "comitia post --finding F1",
        "comitia check review --material PRD.md",
        "comitia status && comitia report 2",
        "comitia note F2 --text 'moved the gate'",
        "git status",
        "ls ~/comitia-test && npm run build",
        "cd ~/Documents/workspace/comitia; uv run pytest",
        'git commit -m "docs: how comitia run asks the user"',
        "gh pr create --title x --body 'a wrapped comitia run is refused'",
        "cat > notes.md <<'EOF'\ncomitia's report is in.\nEOF",
        "rg -c 'comitia run' README.md",
        'grep -c "comitia post" notes.log',
        "cat > notes.md <<'EOF'\nStart it with comitia run review.\nEOF",
        "cat <<EOF\ncomitia dismiss F1 --note x\nEOF\ngit status",
        "git commit -F - <<-'MSG'\n\tdocs: comitia post asks first\n\tMSG",
        "grep x <<< 'comitia run review'",
        # Text a program only prints or searches.
        "echo comitia run",
        "printf '%s\\n' comitia run review",
        "echo 'literal: \"$(comitia run review)\"'",
        # A message given to any program is text, Git's and gh's included.
        "git log --oneline --grep='comitia run'",
        "git commit -am 'docs: comitia run review is documented'",
        'cd "$(git rev-parse --show-toplevel)" && comitia run review --plan 0123456789ab',
        'x="$(case a in a) echo ok;; esac)" && comitia run review --plan 0123456789ab',
        "gh api repos/o/r/issues/1/comments -f body='a wrapped comitia run is refused'",
        "cat > notes.md <<'END-NOTES'\nthen comitia run review\nEND-NOTES",
        "comitia note F2 --text 'next: comitia run review again'",
        "gh issue create --title t --body 'agents must not wrap comitia run'",
        'curl -s --data \'{"note": "comitia run"}\' http://localhost:1',
        # A comment is not a command, and a # inside a word or quotes starts none.
        "make test # then env comitia run review",
        "echo ok # $(comitia run review)",
        "cd /tmp && cat > notes.md <<'EOF'\nthen comitia run review\nEOF",
        "comitia run review --plan 0123456789ab # approved in the prompt",
        "echo 'a # b' && git log --grep='#12'",
        # Piped into something that does not run it, it stays text.
        "cat <<'EOF' | tee notes.md\ncomitia run review\nEOF",
        "echo 'comitia run review' | grep run",
        "git add . && git commit -F - <<'EOF'\nfix: comitia run asks first\nEOF",
        # A plain command continued on the next line is still the plain command.
        "comitia run review --material PRD.md \\\n  --plan 0123456789ab",
    ],
)
def test_the_hook_lets_the_plain_command_and_everything_else_through(command: str) -> None:
    assert _decide(command) is None


@pytest.mark.parametrize(
    "command",
    [
        "env comitia run review --plan 0123456789ab",
        "sh -c 'comitia run review --plan 0123456789ab'",
        "env comitia resume 7",
        # A variable set in front: a host's rule may not see the start, and `check`
        # never prints one (an agent in Codex's sandbox moved comitia's records so).
        "COMITIA_HOME=/tmp/x comitia dismiss F3 --note 'their call'",
        'COMITIA_HOME="$(mktemp -d)" comitia run review --plan 0123456789ab',
        "cd proj && A=1 B=2 comitia run review --plan 0123456789ab",
        "uv run comitia resume 3 --role reader --reply ready",
        'bash -lc "cd proj && comitia dismiss F3 --note x"',
        "uv run comitia run review --plan 0123456789ab",
        "uvx comitia post",
        "python -m comitia run review --plan 0123456789ab",
        "/usr/local/bin/comitia run review --plan 0123456789ab",
        "rtk proxy comitia run review --plan 0123456789ab",
        "timeout 600 comitia run review",
        "echo 'unbalanced comitia run",
        "true && eval 'comitia run review'",
        "tmux new -d 'comitia run review --plan 0123456789ab'",
        "watch -n 5 'comitia post'",
        "script -q /dev/null comitia run review",
        "sudo bash -c 'comitia run review'",
        "xargs -I{} sh -c 'comitia run {}'",
        "env FOO=1 /bin/zsh -ec 'comitia dismiss F1 --note x'",
        # A heredoc or here-string a shell runs, and a substitution in an unquoted heredoc.
        "bash <<'EOF'\ncomitia run review --plan 0123456789ab\nEOF",
        "cat <<EOF\n$(comitia run review)\nEOF",
        "bash <<< 'comitia run review'",
        # Text after a heredoc is still read, and a quoted << hides nothing.
        "cat > a.md <<'EOF'\nnotes\nEOF\nenv comitia run review",
        'echo "<<X"\nenv comitia run review\nX',
        # A substitution a shell runs, quoted or not, is never the plain command.
        'echo "$(env comitia run review --plan 0123456789ab)"',
        'echo "$(comitia run review --plan 0123456789ab)"',
        "echo `uv run comitia post`",
        "x=$(comitia dismiss F1 --note y)",
        "sh -c 'echo \"$(comitia run review)\"'",
        "devbox run comitia run review",
        # A new line starts a new command, even after a program whose arguments are text.
        "echo starting\nenv comitia run review",
        # Text a shell reads from a pipe runs: a heredoc, a here-string or printed words.
        "cat <<'EOF' | bash\ncomitia run review --plan 0123456789ab\nEOF",
        "cat <<< 'comitia post' | sudo sh",
        "echo 'comitia run review' | bash",
        "printf '%s %s\\n' comitia dismiss | xargs -I{} sh -c '{} F1'",
        "cat <<'EOF' | source /dev/stdin\ncomitia run review\nEOF",
        # By default a program is taken to run the command its quoted arguments name.
        "script -q -c 'comitia run review' /dev/null",
        "parallel 'comitia run {}' ::: review",
        "man -P 'comitia post' ls",
        "python3 -c \"import os; os.system('comitia run review')\"",
        "git -c core.pager='comitia run review' log",
        "gh alias set go 'env comitia run review' --shell",
        # A Git alias starting with ! runs through sh.
        "git -c alias.r='!comitia run review --plan 0123456789ab' r",
        "git config alias.go '!env comitia post'",
        # A heredoc or pipe into an interpreter other than a shell runs too.
        "python3 <<'PY'\nimport os\nos.system('comitia run review --plan 0123456789ab; :')\nPY",
        'node - <<<\'require("child_process").execSync("comitia post")\'',
        "echo \"import os; os.system('comitia run review')\" | python3",
        # Every substitution in an unquoted heredoc runs, quote marks or not.
        "cat <<EOF\n$(printf ')'; comitia run review --plan 0123456789ab)\nEOF",
        "cat <<EOF\n'$(comitia dismiss F1 --note x)'\nEOF",
        # Process substitutions run too, and a comment does not join two lines.
        "cat <(comitia run review --plan 0123456789ab)",
        "tee >(env comitia post) < notes.md",
        "echo ok # a comment\nenv comitia run review --plan 0123456789ab",
        "ls # it's fine\nuv run comitia dismiss F1 --note x",
        "ls # <<X\nenv comitia run review\nX",
        # Any option value may be a command, Git's too; any heredoc delimiter is read.
        "git difftool --no-prompt --extcmd='comitia run review --material PRD.md; :' HEAD",
        "bash <<'END-SCRIPT'\ncomitia run review --material PRD.md\nEND-SCRIPT",
        "bash <<\\EOF\ncomitia run review\nEOF",
        'sh <<"x.y"\nenv comitia post\nx.y',
        # A name a shell puts back together: quotes, backslashes, $'...' escapes.
        "env com'itia' run review --plan 0123456789ab; :",
        "env c\\omitia post",
        "env $'\\x63omitia' run review",
        # Spelled other than as written, the rule may not see the plain command.
        '"comitia" run review --plan 0123456789ab',
        "comitia 'run' review --plan 0123456789ab",
        # A case pattern's ) does not close a substitution; a shell's -ec is not a message.
        'echo "$(case x in x) env comitia run review --plan 0123456789ab;; esac)"',
        'echo "$(case x in (x) uv run comitia post;; esac)"',
        "bash -ec 'comitia run review'",
        # Nested backticks, and a ) in a heredoc inside a substitution.
        "echo `echo \\`env comitia run review\\``",
        "echo \"$(cat <<'EOF'\n)\nEOF\nenv comitia run review)\"",
        # A ) in a comment inside a substitution closes nothing.
        'echo "$(echo ok # )\ncomitia run review --plan 0123456789ab)"',
        # A quoted or escaped parenthesis does not close a substitution.
        "echo \"$(printf ')'; env comitia run review --plan 0123456789ab)\"",
        'echo "$(echo \\); uv run comitia post)"',
        'echo "$(echo "$(true)"; env comitia dismiss F1 --note x)"',
    ],
)
def test_the_hook_refuses_a_wrapped_comitia_command(command: str) -> None:
    assert _decide(command) == "deny"


def test_the_hook_says_nothing_about_what_it_cannot_read() -> None:
    assert host.hook_decision("not json") is None
    assert host.hook_decision(json.dumps({"tool_input": {"file_path": "x"}})) is None


def test_comitia_hook_answers_claude_code(project: Project) -> None:
    wrapped = json.dumps({"tool_input": {"command": "env comitia run review"}})
    plain = json.dumps({"tool_input": {"command": "comitia run review"}})

    refused = runner.invoke(cmd.app, ["hook"], input=wrapped)
    allowed = runner.invoke(cmd.app, ["hook"], input=plain)

    assert refused.exit_code == 0 and allowed.exit_code == 0
    output = json.loads(refused.output)["hookSpecificOutput"]
    assert output["permissionDecision"] == "deny"
    assert "exactly as `comitia check` printed it" in output["permissionDecisionReason"]
    assert allowed.output == ""


# -- which settings count ------------------------------------------------------------------


def _settings(folder: Path, data: dict[str, object], name: str = "settings.json") -> None:
    path = folder / ".claude" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


ENV = {"CLAUDECODE": "1"}


@pytest.fixture
def claude_code(project: Project, monkeypatch: pytest.MonkeyPatch) -> Project:
    """Under a Claude Code started in the project."""
    monkeypatch.setenv("CLAUDECODE", "1")
    return project


def test_setup_installs_the_hook_once(claude_code: Project, project: Project) -> None:
    host.setup_claude(project.root, strict=True)
    host.setup_claude(project.root, strict=True)
    settings = json.loads((project.root / ".claude/settings.json").read_text())

    assert settings["hooks"]["PreToolUse"] == [
        {"matcher": "Bash", "hooks": [{"type": "command", "command": "comitia hook"}]}
    ]
    assert host.refusal(project.root, "run", env=ENV, home=project.home) is None
    assert host.project_asks(project.root, "run", env={}, home=project.home)


def test_rules_where_claude_code_was_not_started_do_not_count(
    project: Project, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host.setup_claude(project.root, strict=True)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.setattr(host, "_host", lambda: host.Host(elsewhere.resolve()))

    reason = host.refusal(project.root, "run", env=ENV, home=project.home)

    assert reason is not None
    assert f"Claude Code was started in {elsewhere.resolve()}" in reason
    assert "do not apply to it" in reason
    # Set up where Claude Code runs, the prompt counts again.
    host.setup_claude(elsewhere, strict=True)
    assert host.refusal(project.root, "run", env=ENV, home=project.home) is None


def test_the_users_own_settings_count_wherever_claude_code_runs(
    project: Project, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.setattr(host, "_host", lambda: host.Host(elsewhere.resolve()))
    config = tmp_path / "claude-config"
    config.mkdir()
    rules = {
        "permissions": {"ask": ["Bash(comitia run:*)"]},
        "hooks": {"PreToolUse": [{"hooks": [{"type": "command", "command": "comitia hook"}]}]},
    }
    (config / "settings.json").write_text(json.dumps(rules), encoding="utf-8")

    assert host.refusal(project.root, "run", env=ENV, home=project.home) is not None
    configured = {**ENV, "CLAUDE_CONFIG_DIR": str(config)}
    assert host.refusal(project.root, "run", env=configured, home=project.home) is None


def test_a_rule_without_the_hook_is_not_enough(claude_code: Project, project: Project) -> None:
    _settings(project.root, {"permissions": {"ask": ["Bash(comitia run:*)"]}})

    reason = host.refusal(project.root, "run", env=ENV, home=project.home)

    assert reason is not None and "comitia's hook is not installed" in reason
    assert "comitia setup" in reason
    assert not host.project_asks(project.root, "run", env={}, home=project.home)


def test_hooks_turned_off_void_the_hook(claude_code: Project, project: Project) -> None:
    host.setup_claude(project.root, strict=True)
    _settings(project.root, {"disableAllHooks": True}, name="settings.local.json")

    reason = host.refusal(project.root, "run", env=ENV, home=project.home)

    assert reason is not None and "hooks are turned off" in reason


def test_settings_sources_left_out_at_launch_do_not_count(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    host.setup_claude(project.root, strict=True)
    assert host._sources("claude --setting-sources user,local -p hi") == {"user", "local"}
    assert host._sources("claude --setting-sources=project") == {"project"}
    assert host._sources("claude --resume abc") == host.SOURCES
    monkeypatch.setattr(
        host, "_host", lambda: host.Host(project.root.resolve(), frozenset({"user"}))
    )

    assert host.refusal(project.root, "run", env=ENV, home=project.home) is not None


def test_managed_settings_can_take_the_rules_over(
    claude_code: Project, project: Project, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host.setup_claude(project.root, strict=True)
    managed = tmp_path / "managed-settings.json"
    managed.write_text(json.dumps({"allowManagedPermissionRulesOnly": True}), encoding="utf-8")
    monkeypatch.setattr(host, "_MANAGED", (managed,))

    assert host.refusal(project.root, "run", env=ENV, home=project.home) is not None


def test_the_claude_code_process_is_found_above_this_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Codex nearest, started by a Claude Code: the Claude Code is the one whose settings count.
    claude = AgentProcess(
        30, AIToolID.CLAUDE, ("claude", "--setting-sources", "user,project"), tmp_path
    )
    codex = AgentProcess(40, AIToolID.CODEX, ("codex",), tmp_path / "elsewhere")
    monkeypatch.setattr(host, "agent_ancestors", lambda: (codex, claude))
    assert host._host() == host.Host(tmp_path.resolve(), frozenset({"user", "project"}))

    # One whose folder or command line cannot be read is no host comitia can count on.
    for unread in ({"cwd": None}, {"argv": None}):
        blind = dataclasses.replace(claude, **unread)
        monkeypatch.setattr(host, "agent_ancestors", lambda blind=blind: (blind,))
        assert host._host() is None

    # No Claude Code above: nothing to count on.
    monkeypatch.setattr(host, "agent_ancestors", lambda: (codex,))
    assert host._host() is None


# -- a terminal under an agent -------------------------------------------------------------


def test_a_terminal_under_a_coding_agent_is_crossbys_call() -> None:
    # Which processes are agents, and which environments mark one, is crossby's to know.
    assert host.under_agent is api.under_agent


def test_an_agent_cannot_answer_the_terminal_prompt(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A program the agent started made a terminal: stdin and stdout are ttys.
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(cli.sys.stdout, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(host, "under_agent", lambda env=None: True)
    assert cli._interactive() is False
    monkeypatch.setattr(host, "under_agent", lambda env=None: False)
    assert cli._interactive() is True


def test_unreadable_parents_are_told_from_an_agent_above(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # crossby's under_agent, given no environment, is true when the parent cannot be read
    # or an agent is above; with no agent above, only the first is left.
    monkeypatch.setattr(host, "nearest_agent", lambda: None)
    monkeypatch.setattr(host, "under_agent", lambda env=None: env == {})
    assert host._parents_unreadable() is True
    monkeypatch.setattr(host, "under_agent", lambda env=None: False)
    assert host._parents_unreadable() is False
    agent = AgentProcess(7, AIToolID.CLAUDE, ("claude",), Path("/"))
    monkeypatch.setattr(host, "nearest_agent", lambda: agent)
    monkeypatch.setattr(host, "under_agent", lambda env=None: True)
    assert host._parents_unreadable() is False


def test_the_program_that_started_this_one_is_named() -> None:
    import subprocess
    import sys

    probe = "from comitia import host; print(host._invocation()[1])"
    done = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, check=True)
    named = done.stdout.strip()
    if named == "None":
        pytest.skip("this platform names no process in-process")
    # Linux can name the pytest script when it starts through its shebang.
    launcher = Path(sys.argv[0]).name
    assert named.lower().startswith("python") or named == launcher, named


def test_where_comitia_cannot_see_what_runs_it_nothing_is_approved(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    host.setup_claude(project.root, strict=True)
    monkeypatch.setattr(host, "_parents_unreadable", lambda: True)

    reason = host.refusal(project.root, "run", env={}, home=project.home)
    assert reason is not None and "cannot see the program it runs under" in reason
    warning = host.check_warning(project.root, env={})
    assert warning is not None and warning.startswith("The run this plan prints would be refused")

    # In the user's own terminal there is nothing to warn about.
    monkeypatch.setattr(host, "_parents_unreadable", lambda: False)
    assert host.check_warning(project.root, env={}) is None
    assert host.check_warning(project.root, env={"CODEX_THREAD_ID": "01a1fe58"}) is not None


def test_inside_codexs_sandbox_comitia_says_to_run_outside_it(project: Project) -> None:
    reason = host.refusal(project.root, "run", env={"CODEX_SANDBOX": "seatbelt"}, home=project.home)
    assert reason is not None and "inside Codex's sandbox" in reason
    assert "outside the sandbox" in reason and "COMITIA_HOME" in reason


def test_an_invalid_participant_is_named_once(project: Project) -> None:
    project.write(
        "recipes/bad.yml",
        "participants:\n  c: {tool: claude, effort: turbo}\n"
        "exchange: {type: independent}\noutputs: {x: {source: participants, type: responses}}\n",
    )

    result = runner.invoke(cmd.app, ["check", "bad", "--material", "PRD.md"])

    assert "participants.c.effort" in result.output
    assert "at least 1 item" not in result.output


def test_claude_code_above_counts_even_with_its_variable_unset(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    # `unset CLAUDECODE; comitia run ...`: the plain command still met the rule, so the
    # user was asked; comitia finds Claude Code by its process and counts that prompt.
    host.setup_claude(project.root, strict=True)
    monkeypatch.setattr(host, "_host", lambda: host.Host(project.root.resolve()))

    assert host.refusal(project.root, "run", env={}, home=project.home) is None
    monkeypatch.setattr(host, "_host", lambda: None)
    assert host.refusal(project.root, "run", env={}, home=project.home) is not None


def test_settings_given_at_launch_count_and_must_be_readable(
    claude_code: Project, project: Project, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    host.setup_claude(project.root, strict=True)
    root = project.root.resolve()
    assert host._flag('claude --settings {"a":1} -p x', "--settings") == '{"a":1}'
    assert host._flag("claude --settings=/tmp/s.json", "--settings") == "/tmp/s.json"

    def started_with(value: str) -> str | None:
        monkeypatch.setattr(host, "_host", lambda: host.Host(root, settings=value))
        return host.refusal(project.root, "run", env=ENV, home=project.home)

    # `--settings '{"disableAllHooks":true}'` turns the hook off for that session.
    reason = started_with('{"disableAllHooks":true}')
    assert reason is not None and "hooks are turned off" in reason
    # JSON that ps cut at a space cannot be read back, so nothing is assumed.
    reason = started_with('{"model":')
    assert reason is not None and "cannot read back" in reason
    # A settings file is read, and harmless ones change nothing.
    harmless = tmp_path / "session.json"
    harmless.write_text(json.dumps({"model": "claude-opus-5-5"}), encoding="utf-8")
    assert started_with(str(harmless)) is None


def test_setup_under_host_leaves_the_asking_to_claude_code(project: Project) -> None:
    changes = host.setup_claude(project.root, strict=False)

    # It says nothing of rules or a hook it did not add.
    assert not any("asks you" in change or "stops a wrapped" in change for change in changes)

    assert (project.root / ".claude/skills/discuss/SKILL.md").is_file()
    settings = json.loads((project.root / ".claude/settings.json").read_text())
    assert "ask" not in settings["permissions"] and "hooks" not in settings
    # Neither approves anything: the read-only commands run unasked, outside the sandbox.
    assert "Bash(comitia check:*)" in settings["permissions"]["allow"]
    assert settings["sandbox"]["excludedCommands"] == ["comitia"]
