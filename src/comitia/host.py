"""The host agent: installing the skill, and knowing whether the host asks the user.

A run needs the user's own approval, never one relayed by an agent. In the
user's terminal comitia asks itself; under a coding agent a terminal does not
count, since the agent can make one and answer it (:func:`under_agent`).
Under Claude Code the approval is the host's own
permission prompt, which exists only because of an explicit ``ask`` rule for
``comitia run``: an ask rule prompts in every permission mode and wins over any
allow rule, so a lasting grant can never approve a run silently. Without that
rule, a run started by an agent is refused.

Two things keep that prompt honest, and :func:`refusal` checks both:

- The rule counts only in the settings the running Claude Code reads: those of
  the folder it was started in, and the user's own. An agent may run
  ``comitia`` from another folder, whose rules Claude Code never loaded, so
  comitia finds the Claude Code process it runs under and reads that folder.
- The rule matches only a command that starts with ``comitia run``. Wrapped
  (``env comitia run``, ``sh -c '...'``, ``uv run comitia run``, or with a
  variable set in front, which Codex's rules may not see past), the command
  escapes it, so ``comitia setup`` also installs a hook that stops such a
  command before it runs and tells the agent to run the plain one
  (:func:`hook_decision`). comitia counts on the prompt only where that hook
  is installed too. ``python -m comitia`` and launchers are refused on their
  own as well (:func:`started_as_command`). A command disguised past both, put
  together from variables say, is not caught: like Claude Code's own rules,
  these cover the forms an agent writes, not every way to start a program.
"""

from __future__ import annotations

import fnmatch
import itertools
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from importlib import resources
from pathlib import Path, PureWindowsPath
from typing import TYPE_CHECKING, Any

from crossby.ai_tools import AbstractAITool
from crossby.api import (
    AgentProcess,
    AIToolID,
    agent_ancestors,
    parent_program,
    tool_display_name,
)
from crossby.api import nearest_agent as _nearest_agent
from crossby.api import under_agent as under_agent

from comitia import __version__, store

if TYPE_CHECKING:
    import psutil

SKILL_NAME = "discuss"
_SHARED_SKILL_DIR = Path(".agents/skills")
_CLAUDE_SKILL_DIR = Path(".claude/skills")
# Commands only the user may approve.
# Each a whole word after `comitia`, never one that follows a module name in code
# (`from comitia import ...`): the hook reads those as starts.
ASKED = ("run", "dismiss", "post", "resume")
# Commands that start no session and change nothing of the user's.
ALLOWED = ("check", "status", "report", "runs", "note")
SANDBOX_EXCLUDED = "comitia"
COMMAND = "comitia"
# The hook `setup` installs; Claude Code runs it before every shell command.
HOOK = "comitia hook"
# How comitia becomes a plain command on PATH, which Claude Code's rule needs.
INSTALL = f"uv tool install comitia=={__version__}"
INSTALL_HELP = (
    f"For a published build run {INSTALL}. For a checkout run uv tool install . from its root. "
    "For an unpublished Git build run uv tool install git+https://github.com/ivanviragine/"
    "comitia.git@COMMIT with COMMIT replaced by the reviewed commit SHA."
)
# Programs that start comitia for someone; a rule for `comitia run` does not see past them.
_LAUNCHERS = frozenset({"uv", "uvx", "pipx", "poetry", "pdm", "hatch", "rye", "conda", "mamba"})
# What Codex puts in the environment of a command it runs: its conversation's ID, and,
# inside its sandbox, the sandbox's kind.
_CODEX_THREAD = "CODEX_THREAD_ID"
_CODEX_SANDBOX = "CODEX_SANDBOX"
# The settings sources Claude Code reads, as its `--setting-sources` flag names them.
SOURCES = frozenset({"user", "project", "local"})
_MANAGED = (
    Path("/Library/Application Support/ClaudeCode/managed-settings.json"),
    Path("/etc/claude-code/managed-settings.json"),
)
_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
_OPERATORS = frozenset("();<>|&")
_SEPARATORS = _OPERATORS | {"\n"}
# Programs whose arguments and input are only text they print, search or store, never a
# command they run.
# Any other program is taken to run a comitia start its arguments name: listing the ones
# that run a string (sh -c, eval, tmux, script -c, parallel, ...) could never be complete.
# Git and gh are text too, apart from the arguments that make them run a command.
_TEXT_PROGRAMS = frozenset(
    {
        "echo", "printf", "print", "grep", "egrep", "fgrep", "rg", "ag", "ack",
        "cat", "head", "tail", "less", "more", "wc", "sort", "uniq", "cut", "tr", "jq", "yq",
        "diff", "ls", "test", "[", "true", "false", "which", "type", "whereis", "tee",
    }
)  # fmt: skip
# Options whose value is a message, for any program: `git commit -m`, `gh pr create --body`.
_TEXT_OPTIONS = frozenset(
    {
        "-m", "--message", "--body", "--title", "--subject", "--text", "--note", "--notes",
        "--goal", "--description", "--comment", "--summary", "--grep", "--author",
        # gh api fields: -f body='...'.
        "-f", "-F", "--field", "--raw-field",
    }
)  # fmt: skip
# Heredocs (`<<EOF`, `<<-'EOF'`) and here-strings (`<<< '...'`).
# Any delimiter a shell takes: 'END-SCRIPT', "EOF", \EOF, EOF.
_HEREDOC = re.compile(r"<<(-?)[ \t]*(?:'([^'\n]+)'|\"([^\"\n]+)\"|(\\?)([^\s;&|()<>'\"]+))")
_HERESTRING = re.compile(r"<<<[ \t]*(?:'([^']*)'|\"([^\"]*)\"|(\S+))")
# A plain start, as Claude Code's rule sees it: the words written out, unquoted.
_LITERAL_START = re.compile(rf"(?:^|[\s;&|(])comitia[ \t]+(?:{'|'.join(ASKED)})\b")
# A start of comitia in text that cannot be taken apart, on one line.
_LOOSE = re.compile(rf"\bcomitia(?:\.exe)?\b[^\n;&|]*?\s(?:{'|'.join(ASKED)})\b")

NOBODY = (
    "`comitia {command}` needs the user's own approval, and nothing here can ask them. "
    "Run `comitia setup` in this project so Claude Code asks before every run, "
    "or run the command in a terminal."
)
UNSEEN = (
    "comitia cannot see the program it runs under (it cannot read its parent "
    "processes, or Codex marked its environment), so it cannot tell who would approve "
    "`comitia {command}`, and a terminal there may be an agent's. Have the agent run "
    "the command outside its sandbox, or run it yourself in a terminal."
)
CODEX_SANDBOXED = (
    "comitia runs inside Codex's sandbox, where it cannot keep its records and the "
    "tools it starts cannot reach their companies. Ask Codex to run `comitia {command}` "
    "outside the sandbox (Codex asks before it does), and never point `COMITIA_HOME` "
    "anywhere else to get around the sandbox."
)
HOOK_REASON = (
    "comitia refuses a wrapped `comitia run`, `dismiss`, `post` or `resume` "
    "(through `env`, `sh -c`, `uv run`, "
    "`python -m`, a path, or a variable set in front of it): the host asks the user only "
    "about the plain command. Run it on its own, exactly as `comitia check` printed it, "
    "starting with `comitia`."
)
# Codex as the host: its own rules make it ask before a command, through whatever
# approval path the user configured (themselves, or Codex's automatic reviewer).
_CODEX_PROCESS = "codex"
CODEX_RULES = "comitia.rules"
# A Codex started with these skips its approvals altogether.
_SKIP_APPROVALS = frozenset({"--dangerously-bypass-approvals-and-sandbox", "--yolo"})
# Antigravity as the host: comitia's hook, in the hooks file Antigravity reads as it
# starts, makes it always ask the user before a command (``force_ask``, which no
# earlier "always allow" answers). A hook in a project's ``.agents`` loads only once
# the session is under way, too late for its first command.
_ANTIGRAVITY_PROCESS = "agy"
ANTIGRAVITY_HOOK = "comitia hook antigravity"
# The name of comitia's hook in Antigravity's hooks file, which names each hook.
ANTIGRAVITY_HOOK_NAME = "comitia"
# The tools Antigravity runs a shell command with, which its hook matcher names.
_ANTIGRAVITY_SHELL_TOOLS = ("run_command", "send_command_input", "shell_exec")
# Cursor as the host: comitia's hook makes it ask before a command, through whatever
# approval path the user configured (themselves, or Cursor's auto-review).
CURSOR_HOOK = "comitia hook cursor"
# Cursor's approval mode that runs every command unasked ("Run Everything").
_CURSOR_UNRESTRICTED = "unrestricted"
_GROK_HOST_REFUSAL = (
    "Comitia cannot verify Grok Build's approval for `comitia {command}`. "
    "Run the command in a terminal or approve it from the Comitia page."
)
# How a run approved under each host was approved, as the run records it.
APPROVED_VIA = {
    AIToolID.CLAUDE: "Claude Code's approval prompt",
    AIToolID.CODEX: "Codex's approval path",
    AIToolID.ANTIGRAVITY_CLI: "Antigravity's approval prompt",
    AIToolID.CURSOR: "Cursor's approval path",
}
# The hosts comitia knows how to count on, as its refusals name them.
_KNOWN_HOSTS = "Claude Code, Codex, Antigravity or Cursor"


class HostError(Exception):
    """The host's configuration cannot be read or written."""


@dataclass(frozen=True)
class Host:
    """The Claude Code process comitia runs under."""

    # The folder it was started in, whose project settings it reads.
    directory: Path
    # Which of user, project and local settings it reads.
    sources: frozenset[str] = SOURCES
    # Its `--settings` value, JSON or a file, as its command line shows it; None when absent.
    settings: str | None = None


def _rule(command: str) -> str:
    return f"Bash(comitia {command}:*)"


def _covers(rule: str, command: str) -> bool:
    """Whether a Claude Code permission rule matches every ``comitia COMMAND ...``."""
    pattern = rf"Bash\(comitia(?: {re.escape(command)})?(?::\*| \*|\*)\)"
    return re.fullmatch(pattern, rule.strip()) is not None


def _read(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise HostError(f"Cannot read {path}: {exc}") from None
    if not isinstance(data, dict):
        raise HostError(f"{path} is not a settings object.")
    return data


def _readable(path: Path) -> dict[str, Any]:
    """A settings file as Claude Code would use it: one it cannot read counts for nothing."""
    try:
        return _read(path)
    except HostError:
        return {}


def host_name(env: Mapping[str, str] | None = None) -> str | None:
    """The agent host this process runs under, when it is one comitia knows."""
    environment = os.environ if env is None else env
    return "Claude Code" if environment.get("CLAUDECODE") == "1" else None


# -- which settings the running Claude Code reads -----------------------------------------


def _flag(arguments: str, name: str) -> str | None:
    """The value of a ``claude`` command line flag, as far as ``ps`` shows it."""
    found = re.search(rf"(?:^|\s){re.escape(name)}(?:=|\s+)(\S+)", arguments)
    return None if found is None else found.group(1)


def _sources(arguments: str) -> frozenset[str]:
    """The settings sources a ``claude`` command line keeps."""
    value = _flag(arguments, "--setting-sources")
    if value is None:
        return SOURCES
    return frozenset(part.strip() for part in value.split(",")) & SOURCES


def _session_settings(value: str, directory: Path) -> dict[str, Any] | None:
    """What ``--settings`` gave Claude Code, or None when it cannot be read back.

    ``ps`` joins arguments with spaces, so JSON holding a space comes back cut, and fails.
    """
    text = value.strip()
    if text.startswith("{"):
        try:
            data = json.loads(text)
        except ValueError:
            return None
        return data if isinstance(data, dict) else None
    path = Path(text).expanduser()
    path = path if path.is_absolute() else directory / path
    if not path.is_file():
        return None
    try:
        return _read(path)
    except HostError:
        return None


def _host() -> Host | None:
    """The nearest Claude Code process above this one, or None when there is none to find.

    None too when its folder or its command line cannot be read: then which settings it
    reads cannot be known.
    """
    found = next((agent for agent in agent_ancestors() if agent.tool is AIToolID.CLAUDE), None)
    if found is None or found.cwd is None or found.argv is None:
        return None
    arguments = " ".join(found.argv)
    return Host(found.cwd.resolve(), _sources(arguments), _flag(arguments, "--settings"))


def _codex_marked(env: Mapping[str, str]) -> bool:
    return bool(env.get(_CODEX_THREAD) or env.get(_CODEX_SANDBOX))


def _windows_lineage() -> Iterator[tuple[psutil.Process, str]]:
    """Walk live parents, checking for PID reuse and stopping on lost access."""
    import psutil

    try:
        process = psutil.Process()
        for _ in range(64):
            parent = process.parent()
            if parent is None:
                break
            yield parent, parent.exe()
            process = parent
    except (psutil.Error, OSError):
        return


def _windows_parents() -> Iterator[tuple[int, str]]:
    for process, executable in _windows_lineage():
        yield process.pid, executable


def _windows_tool(executable: Path, argv: tuple[str, ...]) -> AIToolID | None:
    """Recognize installed CLIs, never a desktop app or a bare agent/node process."""
    if not executable.is_absolute():
        return None
    executable = executable.resolve()
    name = executable.name.casefold()
    # A checkout can put a same-named tool in a local bin directory. Even
    # when it is on PATH, it cannot vouch for approval of its own project.
    project = store.project_root()
    if executable.is_relative_to(project) or not executable.is_file():
        return None
    grok = Path(os.environ.get("GROK_HOME") or Path.home() / ".grok").resolve()
    if executable.is_relative_to(grok):
        if executable.parent == grok / "bin" and name in {
            "agent.exe",
            "agent-host.exe",
            "grok.exe",
            "cursor-agent.exe",
        }:
            return AIToolID.GROK
        return None
    launchers = {
        "agy.exe": AIToolID.ANTIGRAVITY_CLI,
        "cursor-agent.exe": AIToolID.CURSOR,
        "grok.exe": AIToolID.GROK,
    }
    if name in launchers:
        for entry in os.get_exec_path():
            folder = Path(entry.strip('"'))
            candidate = folder / name
            if candidate.is_file():
                if folder.is_absolute() and candidate.resolve() == executable:
                    return launchers[name]
                # A separate Cursor launcher can start a versioned binary.
                # Never search subsequent PATH entries for a match.
                break
    # Cursor also ships a versioned launcher or runs its entry point via Node.
    if name in {"node.exe", "bun.exe"}:
        if len(argv) < 2 or Path(argv[1]).name.casefold() not in {"index.js", "index.mjs"}:
            return None
        script = Path(argv[1])
        if not script.is_absolute() or ".." in script.parts:
            return None
        executable = script.resolve()
        if executable.is_relative_to(project) or not executable.is_file():
            return None
    elif name not in {"agent.exe", "agent-host.exe", "cursor-agent.exe"}:
        return None
    for root in (Path.home() / ".local/share", Path(os.getenv("LOCALAPPDATA", ""))):
        if not root.is_absolute():
            continue
        install = root / "cursor-agent"
        if executable.parent in {install, install / "bin"} or (
            executable.parent.parent == install / "versions"
        ):
            return AIToolID.CURSOR
    return None


def nearest_agent() -> AgentProcess | None:
    """Use Crossby on POSIX. Its process readers cannot inspect native Windows."""
    if sys.platform != "win32":
        return _nearest_agent()
    import psutil

    for process, executable in _windows_lineage():
        path = Path(executable)
        name = path.name.casefold()
        if name in {"explorer.exe", "windowsterminal.exe", "claude.exe", "codex.exe"}:
            break
        if name not in {
            "agy.exe",
            "cursor-agent.exe",
            "agent.exe",
            "agent-host.exe",
            "node.exe",
            "bun.exe",
            "grok.exe",
        }:
            continue
        try:
            argv = tuple(process.cmdline())
            tool = _windows_tool(path, argv)
            if tool and argv and process.is_running():
                return AgentProcess(process.pid, tool, argv, Path(process.cwd()))
            # A task runner can sit between a shell and the CLI under host
            # approval. Never skip a rejected installation of an inner CLI.
            if name in {"node.exe", "bun.exe"} and len(argv) >= 2:
                if path.resolve().is_relative_to(store.project_root()) or any(
                    part.casefold() in {"cursor-agent", ".grok"}
                    for argument in argv[1:]
                    for part in PureWindowsPath(argument).parts
                ):
                    break
                continue
        except (psutil.Error, OSError, RuntimeError):
            return None
        # Never attribute an unidentified inner launcher to a host further up.
        break
    return None


def _windows_desktop(pid: int, path: PureWindowsPath) -> bool:
    """Check Windows' own installation and package records, independent of the shell's PATH."""
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    buffer = ctypes.create_unicode_buffer(512)
    if path.name.casefold() == "explorer.exe":
        size = kernel.GetSystemWindowsDirectoryW(buffer, len(buffer))
        return 0 < size < len(buffer) and path == PureWindowsPath(buffer.value) / "explorer.exe"
    # A packaged Windows Terminal can be on any volume. Check the package
    # family on the live process instead of guessing its installation path.
    kernel.OpenProcess.restype = wintypes.HANDLE
    handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return False
    try:
        length = wintypes.DWORD(len(buffer))
        status = kernel.GetPackageFamilyName(wintypes.HANDLE(handle), ctypes.byref(length), buffer)
        return status == 0 and buffer.value in {
            "Microsoft.WindowsTerminal_8wekyb3d8bbwe",
            "Microsoft.WindowsTerminalPreview_8wekyb3d8bbwe",
        }
    finally:
        kernel.CloseHandle(wintypes.HANDLE(handle))


def interactive_terminal() -> bool:
    """Use the same terminal test for the approval forecast and the prompt."""
    return (
        sys.stdin is not None
        and sys.stdin.isatty()
        and any(stream is not None and stream.isatty() for stream in (sys.stderr, sys.stdout))
        and personal_terminal()
    )


def personal_terminal() -> bool:
    """Whether a TTY can ask the user. This never grants host approval."""
    if sys.platform != "win32":
        return not under_agent()
    # Crossby's POSIX readers cannot distinguish a Windows console from an
    # unreadable tree. Require a shell attached to a known desktop launcher.
    if (
        os.environ.get("CLAUDECODE") == "1"
        or os.environ.get("AI_AGENT")
        or _codex_marked(os.environ)
        or nearest_agent() is not None
    ):
        return False
    shell = False
    for pid, executable in _windows_parents():
        path = PureWindowsPath(executable)
        name = path.name.casefold()
        if name in {"cmd.exe", "powershell.exe", "pwsh.exe"}:
            shell = True
        elif name in {"explorer.exe", "windowsterminal.exe"}:
            return shell and _windows_desktop(pid, path)
        elif shell or name not in {"python.exe", "py.exe", "uv.exe", "uvx.exe", "comitia.exe"}:
            return False
    return False


def _parents_unreadable() -> bool:
    """Whether not even this process's parent can be read, so no agent above it shows.

    crossby's ``under_agent``, given no environment to go by, says yes only then, or when it
    finds an agent above.
    """
    return nearest_agent() is None and under_agent({})


def _unseen(env: Mapping[str, str]) -> bool:
    """Whether comitia, finding no host above it, may still run under one: its parents
    cannot be read, or Codex marked its environment."""
    return _codex_marked(env) or _parents_unreadable()


def _settings_files(
    directory: Path,
    sources: frozenset[str],
    *,
    env: Mapping[str, str],
    home: Path,
) -> list[Path]:
    """The settings files Claude Code started in ``directory`` reads, managed ones apart."""
    files: list[Path] = []
    if "project" in sources:
        files.append(directory / ".claude" / "settings.json")
    if "local" in sources:
        # Kept at the repository's root, and still read where an older version left it.
        files.append(store.project_root(directory) / ".claude" / "settings.local.json")
        files.append(directory / ".claude" / "settings.local.json")
    if "user" in sources:
        configured = env.get("CLAUDE_CONFIG_DIR")
        user = Path(configured).expanduser() if configured else home / ".claude"
        files.append(user / "settings.json")
    return list(dict.fromkeys(files))


def _managed() -> dict[str, Any]:
    for path in _MANAGED:
        if path.is_file():
            return _readable(path)
    return {}


def _has_rule(settings: Mapping[str, Any], command: str) -> bool:
    permissions = settings.get("permissions")
    rules = permissions.get("ask") if isinstance(permissions, dict) else None
    if not isinstance(rules, list):
        return False
    return any(isinstance(rule, str) and _covers(rule, command) for rule in rules)


def _is_hook(entry: Any) -> bool:
    if not isinstance(entry, dict) or entry.get("type", "command") != "command":
        return False
    command = entry.get("command")
    arguments = entry.get("args") or []
    if not isinstance(command, str) or not isinstance(arguments, list):
        return False
    words = [*command.split(), *(str(item) for item in arguments)]
    return len(words) >= 2 and Path(words[-2]).name == COMMAND and words[-1] == "hook"


def _matches_bash(matcher: Any) -> bool:
    if matcher in (None, "", "*"):
        return True
    if not isinstance(matcher, str):
        return False
    try:
        return re.fullmatch(matcher, "Bash") is not None
    except re.error:
        return False


def _has_hook(settings: Mapping[str, Any]) -> bool:
    hooks = settings.get("hooks")
    groups = hooks.get("PreToolUse") if isinstance(hooks, dict) else None
    if not isinstance(groups, list):
        return False
    return any(
        isinstance(group, dict)
        and _matches_bash(group.get("matcher"))
        and isinstance(group.get("hooks"), list)
        and any(_is_hook(entry) for entry in group["hooks"])
        for group in groups
    )


def _covered(
    files: list[Path], command: str, session: Mapping[str, Any] | None = None
) -> tuple[bool, bool]:
    """Whether these settings, with the managed ones and any given at launch, hold the ask
    rule and comitia's hook."""
    managed = _managed()
    own = [_readable(path) for path in files] + ([dict(session)] if session else [])
    every = [managed, *own]
    rules = [managed] if managed.get("allowManagedPermissionRulesOnly") is True else every
    hooks = [managed] if managed.get("allowManagedHooksOnly") is True else every
    rule = any(_has_rule(settings, command) for settings in rules)
    hooks_off = any(settings.get("disableAllHooks") is True for settings in every)
    hook = not hooks_off and any(_has_hook(settings) for settings in hooks)
    return rule, hook


def project_asks(
    root: Path, command: str, *, env: Mapping[str, str] | None = None, home: Path | None = None
) -> bool:
    """Whether Claude Code started in this project would ask before ``comitia COMMAND``."""
    environment = os.environ if env is None else env
    files = _settings_files(root.resolve(), SOURCES, env=environment, home=home or Path.home())
    return all(_covered(files, command))


# -- how this process was started ----------------------------------------------------------


def _program_name(value: str) -> str:
    if sys.platform == "win32":
        return PureWindowsPath(value).name.casefold().removesuffix(".exe")
    return Path(value).name


def _invocation(agent_pid: int | None = None) -> tuple[str, str | None]:
    """Identify the program outside the Windows console entry point and venv shim."""
    if sys.platform != "win32":
        return sys.argv[0], parent_program()
    parents = iter(_windows_parents())
    parent = next(parents, None)
    if parent and _program_name(parent[1]) == "python":
        parent = next(parents, None)
        if not parent or _program_name(parent[1]) != COMMAND:
            return sys.argv[0], None
    if parent and _program_name(parent[1]) == COMMAND:
        parent = next(parents, None)
    if agent_pid is not None and parent and parent[0] != agent_pid:
        # Strict hooks see a direct command in the host's shell, not a task
        # that later starts its own shell or calls Comitia itself.
        if _program_name(parent[1]) not in {"cmd", "pwsh", "powershell", "sh", "bash"}:
            return sys.argv[0], None
        caller = next(parents, None)
        if caller is None or caller[0] != agent_pid:
            return sys.argv[0], None
    return sys.argv[0], parent[1] if parent else None


def started_as_command(agent: AgentProcess | None = None) -> bool:
    """Whether this process is the plain ``comitia`` command, as a host's rule matches it.

    Not ``python -m comitia`` (whose ``argv[0]`` is the module), and not started
    by a launcher such as ``uv run``. When the program that started it cannot be
    named, the answer is no.
    """
    if sys.platform == "win32" and agent is not None:
        argv0, parent = _invocation(agent.pid)
    else:
        argv0, parent = _invocation()
    if _program_name(argv0) != COMMAND or parent is None:
        return False
    launcher = _program_name(parent).lower()
    return launcher not in _LAUNCHERS and not launcher.startswith("python")


def on_path() -> bool:
    """Whether ``comitia`` runs here as a plain command, the only form the host's rule matches."""
    return shutil.which(COMMAND) is not None


def path_warning() -> str | None:
    """What to tell the user when an agent could not run ``comitia`` as the plain command."""
    if on_path():
        return None
    return (
        "`comitia` is not on PATH, so an agent cannot run it as the plain command Claude "
        f"Code's rule asks you about, and a run it starts is refused. {INSTALL_HELP}"
    )


# -- whether the host asked ----------------------------------------------------------------


def agent_name() -> str | None:
    """Require a known process or an explicit Crossby host marker for approval."""
    nearest = nearest_agent()
    if nearest is not None:
        return tool_display_name(nearest.tool)
    # A generic AI_AGENT flag alone identifies no permission flow.
    if host_name():
        return "Claude Code"
    if _codex_marked(os.environ):
        return "Codex"
    return None


def approved_via() -> str:
    """How a run approved under this process's host was approved, for its record."""
    nearest = nearest_agent()
    tool = nearest.tool if nearest is not None else AIToolID.CLAUDE
    return APPROVED_VIA.get(tool, APPROVED_VIA[AIToolID.CLAUDE])


def grok_approval_refusal(command: str) -> str | None:
    """Refuse a host approval when the nearest agent is Grok Build."""
    nearest = nearest_agent()
    if nearest is not None and nearest.tool is AIToolID.GROK:
        return _GROK_HOST_REFUSAL.format(command=command)
    return None


def refusal(
    root: Path,
    command: str,
    *,
    env: Mapping[str, str] | None = None,
    home: Path | None = None,
    invocation: Sequence[str] | None = None,
) -> str | None:
    """Why the host's own approval cannot count for ``comitia COMMAND``; None when it can.

    ``invocation``: the command's words as given (``comitia run review --plan ...``),
    for a host whose rules decide on the whole command.
    """
    environment = os.environ if env is None else env
    if environment.get(_CODEX_SANDBOX):
        codex_home = _codex_home(environment, home or Path.home())
        return _codex_session_refusal(environment, codex_home, command) or (
            CODEX_SANDBOXED.format(command=command)
        )
    nearest = nearest_agent()
    if nearest is not None and nearest.tool is AIToolID.CODEX:
        return _codex_refusal(
            nearest, root, command, env=environment, home=home, invocation=invocation
        )
    if nearest is not None and nearest.tool is AIToolID.ANTIGRAVITY_CLI:
        return _antigravity_refusal(nearest, command, home=home)
    if nearest is not None and nearest.tool is AIToolID.CURSOR:
        return _cursor_refusal(nearest, command, home=home)
    if nearest is not None and nearest.tool is AIToolID.GROK:
        return _GROK_HOST_REFUSAL.format(command=command)
    if nearest is not None and nearest.tool is not AIToolID.CLAUDE:
        return (
            f"comitia does not yet know how to count on {nearest.tool.value}'s own approval for "
            f"`comitia {command}`. Run the command in a terminal, or from {_KNOWN_HOSTS}."
        )
    named = host_name(environment) == "Claude Code"
    found = _host()
    if not named and found is None:
        if _unseen(environment):
            return UNSEEN.format(command=command)
        return NOBODY.format(command=command)
    if found is None:
        return (
            "comitia cannot find the Claude Code process it runs under, its command line, or "
            "the folder it was started in, so it cannot tell whether Claude Code asked before "
            f"`comitia {command}`. Run the command in a terminal."
        )
    files = _settings_files(
        found.directory, found.sources, env=environment, home=home or Path.home()
    )
    session = None
    if found.settings is not None:
        session = _session_settings(found.settings, found.directory)
        if session is None:
            return (
                "Claude Code was started with `--settings`, which comitia cannot read back "
                "from its command line, so it cannot tell whether those settings turn off the "
                f"rule for `comitia {command}` or comitia's hook. Start Claude Code without "
                "`--settings` (or with a settings file), or run the command in a terminal."
            )
    rule, hook = _covered(files, command, session)
    here = found.directory == root.resolve()
    if not rule:
        if here:
            return NOBODY.format(command=command)
        return (
            f"Claude Code was started in {found.directory}, and neither its settings there nor "
            f"yours have a rule to ask before `comitia {command}`; the rules in {root} do not "
            f"apply to it. Start Claude Code in {root}, run `comitia setup` in "
            f"{found.directory}, or run the command in a terminal."
        )
    if not hook:
        where = "" if here else f" in {found.directory}, where Claude Code was started"
        return (
            f"Claude Code asks before the plain `comitia {command}`, but comitia's hook is "
            "not installed or hooks are turned off, so the same command wrapped (`env comitia "
            f"{command}`, `sh -c '...'`) would run unasked. Run `comitia setup` again{where}."
        )
    if not started_as_command():
        fix = path_warning() or "Run the command exactly as `comitia check` printed it."
        return (
            "comitia was not started as the plain `comitia` command (through `uv run` or "
            "`python -m comitia`, say), and Claude Code's rule asks the user only about that "
            f"form. {fix}"
        )
    return None


def check_warning(
    root: Path, env: Mapping[str, str] | None = None, *, command: str = "run", as_json: bool = False
) -> str | None:
    """Said by ``check`` under an agent host when the command it prints would be refused.

    Also where comitia may run under one it cannot see, such as inside Codex's sandbox.
    """
    if sys.platform == "win32" and env is None and interactive_terminal():
        if as_json and (sys.stderr is None or not sys.stderr.isatty()):
            return "For interactive --json approval, keep stderr on the terminal."
        return None
    environment = os.environ if env is None else env
    if (
        host_name(environment) != "Claude Code"
        and _host() is None
        and nearest_agent() is None
        and not _unseen(environment)
    ):
        return None
    reason = refusal(root, command, env=env)
    what = "run this plan prints" if command == "run" else f"`comitia {command}` it prints"
    return None if reason is None else f"The {what} would be refused. {reason}"


# -- Codex --------------------------------------------------------------------------------


def _codex_home(env: Mapping[str, str], home: Path) -> Path:
    configured = env.get("CODEX_HOME")
    return Path(configured).expanduser() if configured else home / ".codex"


# A Codex conversation's ID, as it names the conversation's log.
_CODEX_THREAD_ID = re.compile(r"[0-9A-Za-z-]{8,64}")


def _modified(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def _codex_session_policy(env: Mapping[str, str], codex_home: Path) -> Any:
    """The approval setting the Codex conversation comitia runs in had at its latest
    turn, from the conversation's log; ``None`` when it cannot be read.

    Codex keeps it with the conversation: ``codex resume`` carries it over, whatever the
    configuration says.
    """
    thread = env.get(_CODEX_THREAD, "")
    if not _CODEX_THREAD_ID.fullmatch(thread):
        return None
    logs = sorted(codex_home.glob(f"sessions/*/*/*/rollout-*{thread}*.jsonl"), key=_modified)
    if not logs:
        return None
    policy = None
    try:
        with logs[-1].open(encoding="utf-8", errors="replace") as handle:
            for line in handle:
                if '"turn_context"' not in line:
                    continue
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                payload = entry.get("payload") if isinstance(entry, dict) else None
                # A payload that is a dict comes only from an entry that is one.
                if (
                    isinstance(payload, dict)
                    and entry.get("type") == "turn_context"
                    and "approval_policy" in payload
                ):
                    policy = payload["approval_policy"]
    except OSError:
        return None
    return policy


def _codex_session_refusal(env: Mapping[str, str], codex_home: Path, command: str) -> str | None:
    """Why the Codex conversation comitia runs in would turn ``comitia COMMAND`` down
    without asking anyone; ``None`` when it would not, or when that cannot be told."""
    policy = _codex_session_policy(env, codex_home)
    granular = policy.get("granular") if isinstance(policy, dict) else None
    if policy == "never":
        how = "it never asks for approval"
    elif isinstance(granular, dict) and granular.get("rules") is False:
        how = "its approval setting turns off the questions its rules ask"
    else:
        return None
    return (
        "This Codex conversation turns down every command its rules ask about, without "
        f"asking anyone ({how}), so Codex would refuse `comitia {command}` before it "
        'runs. In Codex, type `/permissions` and choose "Ask for approval", then try again.'
    )


def _toml(path: Path) -> dict[str, Any]:
    import tomllib

    if not path.is_file():
        return {}
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _codex_projects(directory: Path, codex_home: Path) -> list[Path]:
    """The project folders whose ``.codex`` layer Codex started in ``directory`` loads."""
    projects = _toml(codex_home / "config.toml").get("projects")
    trusted = projects if isinstance(projects, dict) else {}
    found: list[Path] = []
    for folder in dict.fromkeys([directory, store.project_root(directory)]):
        entry = trusted.get(str(folder))
        if isinstance(entry, dict) and entry.get("trust_level") == "trusted":
            found.append(folder)
    return found


def _codex_layers(directory: Path, codex_home: Path) -> list[Path]:
    """Codex's config folders, user first: where its rules and hooks live."""
    return [codex_home, *(project / ".codex" for project in _codex_projects(directory, codex_home))]


def _codex_decision(rules: list[Path], words: Sequence[str]) -> str | None:
    """What Codex's own rules decide for the command ``words``: prompt, allow, forbidden."""
    program = shutil.which(_CODEX_PROCESS)
    if program is None or not rules:
        return None
    arguments = [program, "execpolicy", "check"]
    for path in rules:
        arguments += ["--rules", str(path)]
    try:
        done = subprocess.run(
            [*arguments, "--", *words],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        decision = json.loads(done.stdout).get("decision") if done.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError, AttributeError):
        return None
    return decision if isinstance(decision, str) else None


def _codex_hooks(directory: Path, env: Mapping[str, str]) -> list[dict[str, Any]] | None:
    """The hooks Codex would run in ``directory``, as its own app server lists them.

    Each with its handler, whether it is enabled and whether the user trusted it; none
    at all when hooks are turned off. ``None`` when Codex cannot be asked.
    """
    program = shutil.which(_CODEX_PROCESS)
    if program is None:
        return None
    hello = {
        "method": "initialize",
        "id": 0,
        "params": {"clientInfo": {"name": "comitia", "version": "1"}},
    }
    # The server answers only once initialized, so the list is asked for after its reply.
    then = [
        {"method": "initialized"},
        {"method": "hooks/list", "id": 1, "params": {"cwds": [str(directory)]}},
    ]
    try:
        server = subprocess.Popen(
            [program, "app-server"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            env={**os.environ, **env},
        )
    except OSError:
        return None
    try:
        assert server.stdin is not None and server.stdout is not None
        server.stdin.write(json.dumps(hello) + "\n")
        server.stdin.flush()
        timer = threading.Timer(30, server.kill)
        timer.start()
        try:
            for line in server.stdout:
                message = json.loads(line)
                if message.get("id") == 0:
                    server.stdin.write("".join(json.dumps(item) + "\n" for item in then))
                    server.stdin.flush()
                elif message.get("id") == 1:
                    entries = (message.get("result") or {}).get("data") or []
                    return [hook for entry in entries for hook in entry.get("hooks") or []]
        finally:
            timer.cancel()
    except (OSError, ValueError, AttributeError):
        return None
    finally:
        server.kill()
    return None


def _codex_runs_hook(hooks: list[dict[str, Any]] | None) -> bool:
    """Whether comitia's PreToolUse hook is among them, enabled and trusted."""
    return any(
        hook.get("eventName") == "preToolUse"
        and _is_hook(hook)
        and _matches_bash(hook.get("matcher"))
        and hook.get("enabled") is True
        and hook.get("trustStatus") in {"trusted", "managed"}
        for hook in hooks or []
    )


def _value(arguments: Sequence[str], names: Sequence[str]) -> str | None:
    """The value given to one of a command line's options, as ``-C DIR`` or ``--cd=DIR``."""
    for index, word in enumerate(arguments):
        if word in names and index + 1 < len(arguments):
            return arguments[index + 1]
        for name in names:
            if name.startswith("--") and word.startswith(f"{name}="):
                return word.split("=", 1)[1]
    return None


# What a Codex command line may not change for comitia to count on its approval path:
# whether it asks, who approves, which rules and hooks it loads, and the user's own config.
_CODEX_OVERRIDES = (
    "approval",
    "approvals_reviewer",
    "ask_for_approval",
    "rules",
    "execpolicy",
    "hooks",
)


# Codex's short options that take a value, which it also accepts attached (`-cKEY=VALUE`).
_CODEX_VALUED = frozenset("acimpsC")


def _codex_words(arguments: Sequence[str]) -> list[str]:
    """A Codex command line with each attached short-option value split off (`-cX` as `-c X`)."""
    words: list[str] = []
    for word in arguments:
        if len(word) > 2 and word[0] == "-" and word[1] in _CODEX_VALUED and word[1] != "-":
            words += [word[:2], word[2:].removeprefix("=")]
        else:
            words.append(word)
    return words


# Codex's long options that take a value, so that value is not read as its subcommand.
_CODEX_VALUED_LONG = frozenset(
    {
        "--config",
        "--enable",
        "--disable",
        "--remote",
        "--remote-auth-token-env",
        "--image",
        "--model",
        "--local-provider",
        "--profile",
        "--sandbox",
        "--cd",
        "--add-dir",
        "--ask-for-approval",
    }
)
# Codex's subcommands that are a session the user starts, its command line their own;
# so is the interactive CLI, started with no subcommand (or with a prompt).
_CODEX_SESSIONS = frozenset({"exec", "e", "review", "resume", "fork"})
# Codex's servers: each runs sessions started elsewhere. `app-server` is the shared
# background server a plain `codex` runs its sessions in, and what Codex's IDE
# extension and desktop app run.
_CODEX_SERVERS = frozenset({"app-server", "exec-server", "mcp-server"})
# Codex's other subcommands, as `codex --help` lists them; `sandbox` runs a command
# in no session at all.
_CODEX_COMMANDS = (
    _CODEX_SESSIONS
    | _CODEX_SERVERS
    | {
        "agents",
        "login",
        "logout",
        "mcp",
        "plugin",
        "remote-control",
        "app",
        "completion",
        "update",
        "doctor",
        "sandbox",
        "debug",
        "apply",
        "a",
        "queue",
        "archive",
        "delete",
        "migrate-rollouts",
        "migrate-nfs-db",
        "unarchive",
        "cloud",
        "features",
        "help",
    }
)


def _codex_subcommand(arguments: Sequence[str]) -> str | None:
    """The Codex subcommand a Codex command line runs; ``None`` for the interactive CLI."""
    words = _codex_words(arguments[1:])
    index = 0
    while index < len(words):
        word = words[index]
        if word == "--":
            return None
        if word.startswith("-"):
            valued = word in _CODEX_VALUED_LONG or (len(word) == 2 and word[1] in _CODEX_VALUED)
            index += 2 if valued else 1
            continue
        # The first other word: a subcommand when it names one, else the session's prompt.
        return word if word in _CODEX_COMMANDS else None
    return None


def _codex_not_a_session(arguments: Sequence[str], command: str) -> str | None:
    """Why the Codex process is not a session the user started; ``None`` when it is.

    Only a session's own command line says how it was started. A server's says
    nothing about the session it runs a command for, which another window or app
    may have started with its approvals skipped.
    """
    subcommand = _codex_subcommand(arguments)
    if subcommand in _CODEX_SERVERS or "--managed-daemon" in arguments:
        return (
            f"comitia runs under Codex's background server (`codex {subcommand or 'app-server'}`),"
            " which runs sessions started from any Codex window, its IDE extension or its "
            "desktop app, so comitia cannot see how this session was started, or whether it "
            f"skips its approvals, and cannot count on Codex's approval path for `comitia "
            f"{command}`. Quit Codex and start it with `codex --no-daemon`, which runs the "
            "session outside that server, or run the command in a terminal. A conversation "
            "carried on with `codex resume --no-daemon` keeps the approval setting it had: "
            "if Codex then turns the command down without asking, type `/permissions` in "
            'Codex and choose "Ask for approval".'
        )
    if subcommand is not None and subcommand not in _CODEX_SESSIONS:
        return (
            f"comitia runs under `codex {subcommand}`, not a Codex session you started, so "
            f"there is no approval path for comitia to count on for `comitia {command}`. "
            "Ask for it from a Codex session (`codex --no-daemon`), or run the command in a "
            "terminal."
        )
    return None


def _codex_command_line(arguments: Sequence[str], codex_home: Path) -> str | None:
    """How a Codex command line changes what comitia counts on; ``None`` when it does not.

    comitia counts on the user's Codex configuration as written, so any configuration
    given on the command line is refused, whatever it says: a value is TOML, and its
    spelling proves nothing.
    """
    arguments = _codex_words(arguments)
    words = set(arguments)
    if _SKIP_APPROVALS & words:
        return "with `--dangerously-bypass-approvals-and-sandbox`, which skips its approvals"
    if "--ignore-rules" in words:
        return "with `--ignore-rules`, which loads none of its rules"
    if "--ignore-user-config" in words:
        return "with `--ignore-user-config`, which skips your Codex configuration"
    if "--approve-for-me" in words or _value(arguments, ("-a", "--ask-for-approval")):
        return "choosing who approves on its command line"
    configured = words & {"-c", "--config", "--enable", "--disable"} or any(
        word.startswith(("--config=", "--enable=", "--disable=")) for word in words
    )
    if configured:
        return "with configuration given on its command line (`-c`, `--enable`, `--disable`)"
    profile = _value(arguments, ("-p", "--profile"))
    if profile is not None:
        layered = _toml(codex_home / f"{profile}.config.toml")
        named = json.dumps(layered)
        if any(name in named for name in _CODEX_OVERRIDES):
            return f"with the profile `{profile}`, which changes its rules, hooks or approvals"
    return None


def _codex_refusal(
    agent: AgentProcess,
    root: Path,
    command: str,
    *,
    env: Mapping[str, str],
    home: Path | None,
    invocation: Sequence[str] | None = None,
) -> str | None:
    """Why Codex's own approval path cannot count for ``comitia COMMAND``; None when it can."""
    if agent.argv is None:
        return _unread_command_line("Codex", command)
    arguments = list(agent.argv)
    elsewhere = _codex_not_a_session(arguments, command)
    if elsewhere is not None:
        return elsewhere
    codex_home = _codex_home(env, home or Path.home())
    changed = _codex_command_line(arguments, codex_home)
    if changed is not None:
        return (
            f"Codex was started {changed}, so comitia cannot count on its approval path for "
            f"`comitia {command}`, which follows your Codex configuration. Start Codex "
            "without that, or run the command in a terminal."
        )
    turned_down = _codex_session_refusal(env, codex_home, command)
    if turned_down is not None:
        return turned_down
    started_in = agent.cwd
    given = _value(_codex_words(arguments), ("-C", "--cd"))
    directory = (
        (started_in / given if started_in is not None else Path(given))
        if given is not None
        else started_in
    )
    if directory is None:
        return (
            "comitia cannot find the folder the Codex it runs under was started in, so it "
            f"cannot tell which rules Codex applies to `comitia {command}`. Run the command "
            "in a terminal."
        )
    layers = _codex_layers(directory.resolve(), codex_home)
    rules = [path for layer in layers for path in sorted((layer / "rules").glob("*.rules"))]
    # The command as it was given: a narrower rule for a made-up argument proves nothing.
    words = list(invocation) if invocation else [COMMAND, command]
    decision = _codex_decision(rules, words)
    if decision != "prompt":
        said = f"they decide `{decision}`" if decision else "comitia could not read them"
        return (
            f"Codex's rules do not make it ask before `comitia {command}` ({said}). Run "
            f"`comitia setup`, which adds a rule to {codex_home / 'rules' / CODEX_RULES}."
        )
    if not _codex_runs_hook(_codex_hooks(directory.resolve(), env)):
        return (
            f"Codex asks before the plain `comitia {command}`, but it would not run "
            "comitia's hook (it is not installed, not trusted, or hooks are off), so the "
            f"same command wrapped (`env comitia {command}`, `sh -c '...'`) would run "
            "unasked. Run `comitia setup`, then trust the hook in Codex's `/hooks`."
        )
    if not started_as_command():
        fix = path_warning() or "Run the command exactly as `comitia check` printed it."
        return (
            "comitia was not started as the plain `comitia` command (through `uv run` or "
            "`python -m comitia`, say), and Codex's rule asks only about that form. "
            f"{fix}"
        )
    return None


def setup_codex(
    root: Path, *, strict: bool, env: Mapping[str, str] | None = None, home: Path | None = None,
    preview: bool = False,
) -> list[str]:
    """Make Codex ask before every comitia command only the user may approve.

    The ``discuss`` skill in the project (``.agents/skills``), a rule in the user's
    Codex rules (``prompt`` beats any ``allow``), and comitia's hook in its hooks,
    which refuses a wrapped command. Codex runs a new hook only once the user trusts
    it in ``/hooks``. Returns what changed; nothing without Codex. Unless ``strict``,
    only the skill: Codex's own permission settings decide.
    """
    if shutil.which(_CODEX_PROCESS) is None:
        return []
    changes = _shared_skill(root, "Codex", preview=preview)
    if not strict:
        return changes
    environment = os.environ if env is None else env
    codex_home = _codex_home(environment, home or Path.home())
    rules = codex_home / "rules" / CODEX_RULES
    text = "".join(
        f'prefix_rule(pattern=["{COMMAND}", "{command}"], decision="prompt", '
        f'justification="only the user may approve comitia {command}")\n'
        for command in ASKED
    )
    if not rules.is_file() or rules.read_text(encoding="utf-8") != text:
        if not preview:
            rules.parent.mkdir(parents=True, exist_ok=True)
            rules.write_text(text, encoding="utf-8")
        changes.append(
            f"Codex now asks before `comitia run`, `dismiss`, `post` and `resume` ({rules})"
        )
    path = codex_home / "hooks.json"
    settings = _read(path)
    if not _has_hook(settings):
        hooks = settings.setdefault("hooks", {})
        before = hooks.setdefault("PreToolUse", []) if isinstance(hooks, dict) else None
        if not isinstance(before, list):
            raise HostError(f"The hooks in {path} are not a list.")
        before.append({"matcher": "Bash", "hooks": [{"type": "command", "command": HOOK}]})
        if not preview:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
        changes.append(
            f"Codex now stops a wrapped `comitia run` ({path}); trust the hook once in "
            "Codex's `/hooks`"
        )
    return changes


# -- what Antigravity and Cursor share -----------------------------------------------------


def _shared_skill(root: Path, host: str, *, preview: bool) -> list[str]:
    """The ``discuss`` skill in ``.agents/skills``, which Codex, Antigravity and Cursor read."""
    return _install_skill(root, _SHARED_SKILL_DIR, label=f" for {host}", preview=preview)


def _strict_json(path: Path) -> dict[str, Any] | None:
    """A JSON object file as Antigravity or Cursor reads it (a byte order mark is fine):
    ``{}`` when it is missing, ``None`` when it cannot be read."""
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _keys(value: Any) -> Iterator[str]:
    """Every key in a JSON value, however deep."""
    if isinstance(value, dict):
        for key, item in value.items():
            yield str(key)
            yield from _keys(item)
    elif isinstance(value, list):
        for item in value:
            yield from _keys(item)


def _hook_command(dialect: str) -> str:
    """The hook command setup writes: comitia by its full path where it has one, since
    the host's desktop app, sharing the hooks file, may not have it on its PATH."""
    program = shutil.which(COMMAND)
    if program is None or any(character.isspace() for character in program):
        return f"{COMMAND} hook {dialect}"
    return f"{program} hook {dialect}"


def _is_dialect_hook(entry: Any, dialect: str) -> bool:
    """Whether a hook handler runs ``comitia hook DIALECT``, by a program that exists."""
    if not isinstance(entry, dict) or entry.get("type", "command") != "command":
        return False
    command = entry.get("command")
    if not isinstance(command, str):
        return False
    words = command.split()
    if sys.platform == "win32" and command.startswith('"'):
        match = re.fullmatch(r'"([^"]+)"\s+hook\s+(\w+)', command)
        if not match or not Path(match[1]).is_absolute():
            return False
        words = [match[1], "hook", match[2]]
    if len(words) != 3 or _program_name(words[0]) != COMMAND or words[1:] != ["hook", dialect]:
        return False
    # By its path, the program must be there: a hook that cannot start asks nothing.
    program = Path(words[0]).expanduser()
    return program.name == words[0] or (program.is_file() and os.access(program, os.X_OK))


def _matches_tool(matcher: Any, tool: str) -> bool:
    if matcher in (None, "", "*"):
        return True
    if not isinstance(matcher, str):
        return False
    try:
        return re.fullmatch(matcher, tool) is not None
    except re.error:
        return False


def _unread_command_line(host: str, command: str) -> str:
    return (
        f"comitia cannot read the command line of the {host} it runs under, so it cannot "
        f"tell whether it was started to skip its approvals before `comitia {command}`. "
        "Run the command in a terminal."
    )


def _given(arguments: Sequence[str], name: str) -> bool:
    """Whether a command line has the option ``name``, alone or as ``name=value``."""
    return any(word == name or word.startswith(f"{name}=") for word in arguments)


def _upward(directory: Path, *parts: str) -> list[Path]:
    """``directory/parts`` and the same under each folder above it."""
    return [folder.joinpath(*parts) for folder in (directory, *directory.parents)]


def _not_plain_command(host: str) -> str:
    fix = path_warning() or "Run the command exactly as `comitia check` printed it."
    return (
        "comitia was not started as the plain `comitia` command (through `uv run` or "
        f"`python -m comitia`, say), and {host}'s hook asks only about that form. {fix}"
    )


# -- Antigravity --------------------------------------------------------------------------


def _antigravity_hooks_file(home: Path) -> Path:
    """The hooks file Antigravity reads as it starts, shared by its CLI and its apps."""
    return home / ".gemini" / "config" / "hooks.json"


def _antigravity_settings_file(home: Path) -> Path:
    return home / ".gemini" / "antigravity-cli" / "settings.json"


def _antigravity_runs_hook(hooks: Mapping[str, Any] | None) -> bool:
    """Whether comitia's hook is among these, turned on, before every tool that runs a
    shell command."""
    spec = (hooks or {}).get(ANTIGRAVITY_HOOK_NAME)
    if not isinstance(spec, dict) or spec.get("enabled", True) is not True:
        return False
    groups = spec.get("PreToolUse")
    if not isinstance(groups, list):
        return False
    covered: set[str] = set()
    for group in groups:
        if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
            continue
        if any(_is_dialect_hook(entry, "antigravity") for entry in group["hooks"]):
            matcher = group.get("matcher")
            covered |= {tool for tool in _ANTIGRAVITY_SHELL_TOOLS if _matches_tool(matcher, tool)}
    return covered == set(_ANTIGRAVITY_SHELL_TOOLS)


def _antigravity_refusal(agent: AgentProcess, command: str, *, home: Path | None) -> str | None:
    """Why Antigravity's own prompt cannot count for ``comitia COMMAND``; None when it can."""
    home = home or Path.home()
    if agent.argv is None:
        return _unread_command_line("Antigravity", command)
    arguments = list(agent.argv)
    if _given(arguments, "--dangerously-skip-permissions"):
        return (
            "Antigravity was started with `--dangerously-skip-permissions`, which runs every "
            f"command unasked, so nothing would ask you before `comitia {command}`. Start "
            "Antigravity without it, or run the command in a terminal."
        )
    if _given(arguments, "--settings"):
        return (
            "Antigravity was started with `--settings`, settings for that session only, so "
            "comitia cannot tell whether they change how it runs comitia's hook. Start "
            "Antigravity without `--settings`, or run the command in a terminal."
        )
    hooks_file = _antigravity_hooks_file(home)
    if not _antigravity_runs_hook(_strict_json(hooks_file)):
        return (
            f"comitia's hook is not in {hooks_file}, or is turned off there, so nothing "
            f"makes Antigravity ask you before `comitia {command}`. Run `comitia setup`."
        )
    settings_file = _antigravity_settings_file(home)
    settings = _strict_json(settings_file)
    if settings is None or any("hook" in key.lower() for key in _keys(settings)):
        return (
            f"comitia cannot tell from your Antigravity settings ({settings_file}) whether "
            "Antigravity runs comitia's hook: they cannot be read, or they set something "
            "about hooks. Run the command in a terminal."
        )
    directory = agent.cwd
    if directory is None:
        return (
            "comitia cannot find the folder the Antigravity it runs under was started in, so "
            f"it cannot tell which hooks Antigravity runs before `comitia {command}`. Run the "
            "command in a terminal."
        )
    plugins = home / ".gemini" / "config" / "plugins"
    others = [
        *_upward(directory.resolve(), ".agents", "hooks.json"),
        *sorted(plugins.glob("*/hooks.json")),
    ]
    for path in others:
        found = _strict_json(path)
        if found is None or ANTIGRAVITY_HOOK_NAME in found:
            return (
                f"{path} cannot be read, or also has a hook named `{ANTIGRAVITY_HOOK_NAME}`, "
                f"which may turn comitia's off, so comitia cannot tell whether Antigravity "
                f"asks you before `comitia {command}`. Fix or rename it, or run the command "
                "in a terminal."
            )
    if not started_as_command(agent):
        return _not_plain_command("Antigravity")
    return None


def setup_antigravity(
    root: Path, *, strict: bool, home: Path | None = None, preview: bool = False
) -> list[str]:
    """Make Antigravity always ask the user before every comitia command only they may
    approve.

    The ``discuss`` skill in the project (``.agents/skills``), and comitia's hook in the
    hooks file Antigravity reads as it starts. Returns what changed; nothing without
    Antigravity. Unless ``strict``, only the skill: Antigravity's own settings decide.
    """
    if shutil.which(_ANTIGRAVITY_PROCESS) is None:
        return []
    changes = _shared_skill(root, "Antigravity", preview=preview)
    if not strict:
        return changes
    path = _antigravity_hooks_file(home or Path.home())
    hooks = _strict_json(path)
    if hooks is None:
        raise HostError(f"Cannot read {path} as a JSON object.")
    if _antigravity_runs_hook(hooks):
        return changes
    hooks[ANTIGRAVITY_HOOK_NAME] = {
        "PreToolUse": [
            {
                "matcher": "|".join(_ANTIGRAVITY_SHELL_TOOLS),
                "hooks": [{"type": "command", "command": _hook_command("antigravity")}],
            }
        ]
    }
    if not preview:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(hooks, indent=2) + "\n", encoding="utf-8")
    changes.append(
        "Antigravity now always asks you before `comitia run`, `dismiss`, `post` and `resume` "
        f"and stops wrapped commands ({path})"
    )
    return changes


# -- Cursor -------------------------------------------------------------------------------


def _cursor_home(home: Path) -> Path:
    return home / ".cursor"


def _cursor_runs_hook(settings: Mapping[str, Any] | None) -> bool:
    """Whether comitia's hook is among these hooks, before every shell command, and one
    that refuses when it breaks."""
    hooks = (settings or {}).get("hooks")
    entries = hooks.get("beforeShellExecution") if isinstance(hooks, dict) else None
    return isinstance(entries, list) and any(
        _is_dialect_hook(entry, "cursor")
        and entry.get("failClosed") is True
        and entry.get("matcher") in (None, "", "*")
        for entry in entries
    )


def _allows_comitia(rule: Any) -> bool:
    """Whether a Cursor allow rule may let ``comitia`` commands run unasked."""
    if not isinstance(rule, str):
        return False
    found = re.fullmatch(r"\s*Shell\((.*)\)\s*", rule)
    if found is None:
        return False
    inner = found.group(1).strip()
    first = (inner.split()[0] if inner else "*").split(":")[0] or "*"
    return fnmatch.fnmatchcase(COMMAND, first)


def _cursor_force(arguments: Sequence[str]) -> bool:
    """Whether a ``cursor-agent`` command line runs every command not refused unasked."""
    return any(
        word in {"--force", "--yolo"}
        or word.startswith(("--force=", "--yolo="))
        or re.fullmatch(r"-[A-Za-z]*f[A-Za-z]*", word) is not None
        for word in arguments[1:]
    )


def _cursor_refusal(agent: AgentProcess, command: str, *, home: Path | None) -> str | None:
    """Why Cursor's own approval path cannot count for ``comitia COMMAND``; None when it can."""
    home = home or Path.home()
    if agent.argv is None:
        return _unread_command_line("Cursor", command)
    arguments = list(agent.argv)
    if _cursor_force(arguments):
        return (
            "Cursor was started with `--force` (or `--yolo`), which runs every command not "
            f"refused outright, so nothing would ask before `comitia {command}`. Start Cursor "
            "without it, or run the command in a terminal."
        )
    started_in = agent.cwd
    given = _value(arguments, ("--workspace",))
    directory = (
        (started_in / given if started_in is not None else Path(given))
        if given is not None
        else started_in
    )
    if directory is None:
        return (
            "comitia cannot find the folder the Cursor it runs under works in, so it cannot "
            f"tell which settings Cursor applies to `comitia {command}`. Run the command in "
            "a terminal."
        )
    cursor = _cursor_home(home)
    configs = [cursor / "cli-config.json", *_upward(directory.resolve(), ".cursor", "cli.json")]
    for path in configs:
        config = _strict_json(path)
        if config is None:
            return (
                f"comitia cannot read {path}, so it cannot tell whether Cursor asks before "
                f"`comitia {command}`. Fix it, or run the command in a terminal."
            )
        if config.get("approvalMode") == _CURSOR_UNRESTRICTED:
            return (
                f"Cursor runs every command unasked (Run Everything, in {path}), so nothing "
                f"would ask before `comitia {command}`. Choose another approval mode, or run "
                "the command in a terminal."
            )
        permissions = config.get("permissions")
        allowed = permissions.get("allow") if isinstance(permissions, dict) else None
        if isinstance(allowed, list) and any(_allows_comitia(rule) for rule in allowed):
            return (
                f"{path} lets `comitia` commands run unasked, so comitia cannot count on "
                f"Cursor asking before `comitia {command}`. Remove that rule, or run the "
                "command in a terminal."
            )
    hook_files = [cursor / "hooks.json", directory.resolve() / ".cursor" / "hooks.json"]
    if not any(_cursor_runs_hook(_strict_json(path)) for path in hook_files):
        return (
            f"comitia's hook is not among Cursor's hooks ({hook_files[0]}), so nothing makes "
            f"Cursor ask before `comitia {command}`. Run `comitia setup`."
        )
    if not started_as_command(agent):
        return _not_plain_command("Cursor")
    return None


def setup_cursor(
    root: Path, *, strict: bool, home: Path | None = None, preview: bool = False
) -> list[str]:
    """Make Cursor ask before every comitia command only the user may approve.

    The ``discuss`` skill in the project (``.agents/skills``), and comitia's hook in the
    user's Cursor hooks, which asks about the plain command and refuses a wrapped one.
    Returns what changed; nothing without Cursor. Unless ``strict``, only the skill:
    Cursor's own approval settings decide.
    """
    if not _is_installed(AIToolID.CURSOR):
        return []
    changes = _shared_skill(root, "Cursor", preview=preview)
    if not strict:
        return changes
    path = _cursor_home(home or Path.home()) / "hooks.json"
    settings = _strict_json(path)
    if settings is None:
        raise HostError(f"Cannot read {path} as a JSON object.")
    if _cursor_runs_hook(settings):
        return changes
    settings.setdefault("version", 1)
    hooks = settings.setdefault("hooks", {})
    entries = hooks.setdefault("beforeShellExecution", []) if isinstance(hooks, dict) else None
    if not isinstance(entries, list):
        raise HostError(f"The hooks in {path} are not a list.")
    entries.append({"command": _hook_command("cursor"), "failClosed": True})
    if not preview:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
    changes.append(
        "Cursor now asks before `comitia run`, `dismiss`, `post` and `resume` "
        f"and stops wrapped commands ({path})"
    )
    return changes


def _is_installed(tool: AIToolID) -> bool:
    return shutil.which(AbstractAITool.get(tool).capabilities().binary) is not None


def setup_grok(root: Path, *, strict: bool, preview: bool = False) -> list[str]:
    """Install the discussion skill for Grok Build."""
    if not _is_installed(AIToolID.GROK):
        return []
    return setup_skills(root, ("grok",), force=False, preview=preview)


# -- the hook ------------------------------------------------------------------------------


def _without_comments(text: str) -> str:
    """The text with shell comments taken out, each up to (not including) its new line.

    A ``#`` starts one only outside quotes, at the start of a word.
    """
    kept: list[str] = []
    index, quote = 0, ""
    while index < len(text):
        char = text[index]
        if quote:
            if char == "\\" and quote == '"':
                kept.append(text[index : index + 2])
                index += 2
                continue
            quote = "" if char == quote else quote
        elif char == "\\":
            kept.append(text[index : index + 2])
            index += 2
            continue
        elif char in "'\"":
            quote = char
        elif char == "#" and (index == 0 or text[index - 1] in " \t\n;&|()"):
            end = text.find("\n", index)
            index = len(text) if end < 0 else end
            continue
        kept.append(char)
        index += 1
    return "".join(kept)


def _words(command: str) -> list[str] | None:
    """A shell command's words and operators; None when it cannot be split.

    Unquoted new lines come out as operators, since they end a command as ``;`` does.
    """
    lexer = shlex.shlex(
        _without_comments(command.replace("\\\n", " ")),
        posix=True,
        punctuation_chars="".join(_SEPARATORS),
    )
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    # Comments are already gone; shlex's own would swallow the new line that ends one.
    lexer.commenters = ""
    try:
        return list(lexer)
    except ValueError:
        return None


def _is_operator(word: str) -> bool:
    return bool(word) and set(word) <= _SEPARATORS


def _segments(command: str) -> list[list[str]] | None:
    """A shell command's simple commands, as words; None when it cannot be split."""
    words = _words(command)
    if words is None:
        return None
    segments: list[list[str]] = [[]]
    for word in words:
        if _is_redirection(word):
            continue  # `>`, `<<<` and the like stay within their command
        if _is_operator(word):
            segments.append([])
        else:
            segments[-1].append(word)
    return [segment for segment in segments if segment]


def _is_redirection(word: str) -> bool:
    return _is_operator(word) and set(word) <= {"<", ">", "&"} and word not in ("&", "&&")


def _pipelines(words: list[str]) -> list[list[list[str]]]:
    """Words grouped into pipelines (``a | b``), each a list of its commands' words."""
    pipelines: list[list[list[str]]] = [[[]]]
    for word in words:
        if word in ("|", "|&"):
            pipelines[-1].append([])
        elif _is_redirection(word):
            continue  # stays within its command
        elif _is_operator(word):
            pipelines.append([[]])
        else:
            pipelines[-1][-1].append(word)
    return pipelines


def _only_text(commands: list[list[str]]) -> bool:
    """Whether each of these commands only prints, searches or stores what it reads.

    Git and gh too: none of their commands runs its input (``git commit -F -``).
    """
    readers = _TEXT_PROGRAMS | {"git", "gh"}
    return all(_program(command) in readers for command in commands if command)


def _piped_into_a_runner(words: list[str]) -> bool:
    """Whether text naming a comitia start is piped into something that may run it:
    ``echo '...' | bash`` or ``| python3``, but not ``| grep`` or ``| tee``."""
    for pipeline in _pipelines(words):
        for at in range(1, len(pipeline)):
            if not _only_text([pipeline[at]]):
                fed = " ".join(word for command in pipeline[:at] for word in command)
                if _LOOSE.search(fed):
                    return True
    return False


def _program(words: list[str]) -> str:
    """The program a simple command runs: its first word after variable assignments."""
    body = list(itertools.dropwhile(_ASSIGNMENT.match, words))
    return Path(body[0]).name if body else ""


def _past_heredocs(text: str, start: int, delimiters: list[tuple[str, bool]]) -> int:
    """Where the text goes on after these heredocs' bodies, which begin at ``start``."""
    for word, tabs in delimiters:
        while start < len(text):
            end = text.find("\n", start)
            line = text[start : end if end >= 0 else len(text)]
            start = len(text) if end < 0 else end + 1
            if (line.lstrip("\t") if tabs else line) == word:
                break
    return start


def _closing(text: str, start: int) -> int:
    """Just past the ``)`` that closes a ``$(`` whose body starts at ``start``.

    A parenthesis inside quotes, escaped, in a comment, in a heredoc's body, in a nested
    substitution, or ending a ``case`` pattern does not count.
    """
    depth, index, quote = 1, start, ""
    pending: list[tuple[str, bool]] = []
    # The depth at which each open `case ... esac` began.
    cases: list[int] = []
    while index < len(text):
        char = text[index]
        if quote == "'":
            quote = "" if char == "'" else quote
        elif char == "\\":
            index += 1
        elif quote == '"':
            if char == '"':
                quote = ""
            elif text.startswith("$(", index):
                index = _closing(text, index + 2)
                continue
        elif char in "'\"":
            quote = char
        elif char == "#" and (index == start or text[index - 1] in " \t\n;&|()"):
            # A comment, up to its new line: a `)` in it closes nothing.
            end = text.find("\n", index)
            index = len(text) if end < 0 else end
            continue
        elif char == "\n" and pending:
            # The bodies of heredocs opened on this line: a `)` in them closes nothing.
            index = _past_heredocs(text, index + 1, pending)
            pending = []
            continue
        elif text.startswith("<<", index) and not text.startswith("<<<", index):
            match = _HEREDOC.match(text, index)
            if match:
                tabs, single, double, _escaped, bare = match.groups()
                pending.append((single or double or bare, bool(tabs)))
                index = match.end()
                continue
        elif _keyword_at(text, index, start, "case"):
            cases.append(depth)
            index += 4
            continue
        elif cases and _keyword_at(text, index, start, "esac"):
            cases.pop()
            index += 4
            continue
        elif char == "(":
            depth += 1
        elif char == ")":
            if cases and depth == cases[-1]:
                pass  # ends a case pattern, `x)`, not the substitution
            else:
                depth -= 1
                if depth == 0:
                    return index + 1
        index += 1
    return len(text)


def _keyword_at(text: str, index: int, start: int, word: str) -> bool:
    """Whether a shell keyword such as ``case`` stands as a word at ``index``."""
    if not text.startswith(word, index):
        return False
    before = index == start or text[index - 1] in " \t\n;&|("
    after = text[index + len(word) : index + len(word) + 1]
    return before and (after == "" or after in " \t\n;&|)")


def _substitutions(text: str, *, quoting: bool = True) -> list[str]:
    """The commands a shell runs in ``$(...)`` and backticks: all but those in single quotes.

    ``quoting=False`` reads an unquoted heredoc's body, where quote marks are plain text
    and every substitution runs.
    """
    found: list[str] = []
    index, quote = 0, ""
    while index < len(text):
        char = text[index]
        if not quoting and char in "'\"":
            index += 1
        elif quote == "'":
            quote = "" if char == "'" else quote
            index += 1
        elif char == "\\":
            index += 2
        elif char == "'" and not quote:
            quote = "'"
            index += 1
        elif char == '"':
            quote = "" if quote == '"' else '"'
            index += 1
        elif (text.startswith("$(", index) and not text.startswith("$((", index)) or (
            not quote and text.startswith(("<(", ">("), index)
        ):
            # $(...), and the process substitutions <(...) and >(...), which run too.
            end = _closing(text, index + 2)
            found.append(text[index + 2 : end - 1 if text[end - 1 : end] == ")" else end])
            index = end
        elif char == "`":
            # Up to the first backtick not escaped; inside, \` \$ and \\ stand for themselves,
            # which is how a nested `...` is written.
            end = index + 1
            while end < len(text) and text[end] != "`":
                end += 2 if text[end] == "\\" else 1
            found.append(re.sub(r"\\([`$\\])", r"\1", text[index + 1 : end]))
            index = end + 1
        else:
            index += 1
    return found


def _names_asked(words: list[str]) -> bool:
    """Whether these words run ``comitia`` with one of the commands only the user approves.

    Arguments of a program that only prints or searches (``echo comitia run``) are text.
    """
    if _program(words) in _TEXT_PROGRAMS:
        return False
    for index, word in enumerate(words):
        name = Path(word.strip("`$(){}")).name
        if name not in (COMMAND, f"{COMMAND}.exe"):
            continue
        following = next((item for item in words[index + 1 :] if not item.startswith("-")), None)
        if following in ASKED:
            return True
    return False


def _message_option(word: str) -> bool:
    """Whether an option takes a message: ``--body``, ``-m``, or a cluster ending in one,
    such as ``-am``."""
    if word in _TEXT_OPTIONS:
        return True
    return bool(re.fullmatch(r"-[A-Za-z]+", word)) and f"-{word[-1]}" in _TEXT_OPTIONS


def _scripts(words: list[str]) -> Iterator[str]:
    """The quoted words that may run as a command: by default, any of them.

    Not the arguments of a program that only prints or searches (``rg -c '...'``), and not
    a message (``git commit -m '...'``, ``--body '...'``). Of ``--option=value`` and
    ``key=value`` the value is what may run (``--extcmd='...'``, ``-c core.pager='...'``),
    and a leading ``!`` (a Git alias run through sh) is dropped.
    """
    if _program(words) in _TEXT_PROGRAMS:
        return
    for previous, word in zip(["", *words], words, strict=False):
        if not any(char.isspace() or char in _OPERATORS for char in word):
            continue
        name, equals, value = word.partition("=")
        if _message_option(previous) or (equals and name in _TEXT_OPTIONS):
            continue
        plain = bool(equals) and not any(char.isspace() for char in name)
        yield (value if plain else word).lstrip("!")


def _input_may_run(line: str, operand: str) -> bool:
    """Whether a heredoc or here-string on this line may be run, ``operand`` being its
    delimiter or its text.

    It may unless every command in its pipeline only prints, searches or stores what it
    reads (``cat <<EOF > notes.md``, ``| tee``, ``git commit -F -``): ``bash <<EOF``,
    ``python3 - <<EOF`` and ``cat <<EOF | bash`` run it. A line that cannot be read may.
    """
    words = _words(line)
    if words is None:
        return True
    pipelines = _pipelines(words)
    own = [
        pipeline
        for pipeline in pipelines
        if any(word in (operand, f"-{operand}") for command in pipeline for word in command)
    ]
    return not all(_only_text(pipeline) for pipeline in own or pipelines)


def _quoted_at(line: str, position: int) -> bool:
    """Whether ``position`` in a line falls inside a quoted string."""
    try:
        shlex.split(line[:position])
    except ValueError:
        return True
    return False


def _heredocs(command: str) -> tuple[str, list[str]]:
    """The command with its heredoc bodies taken out, and the text in them that runs.

    A body is code unless only programs that print, search or store it read it (see
    :func:`_input_may_run`); even then, an unquoted one's command substitutions run. A
    ``<<`` inside quotes or a comment, or one never closed, is not a heredoc, so it cannot
    hide the lines after it.
    """
    lines = command.split("\n")
    kept: list[str] = []
    runs: list[str] = []
    index = 0
    while index < len(lines):
        line = lines[index]
        index += 1
        kept.append(line)
        for match in _HEREDOC.finditer(line):
            before = line[: match.start()]
            if before.endswith("<") or _quoted_at(line, match.start()):
                continue
            if _without_comments(before) != before:
                continue  # in a comment

            tabs, single, double, escaped, bare = match.groups()
            word = single or double or bare
            # A quoted delimiter ('EOF', "EOF", \EOF) keeps the body from being expanded.
            quote = single is not None or double is not None or bool(escaped)
            end = next(
                (
                    at
                    for at in range(index, len(lines))
                    if (lines[at].lstrip("\t") if tabs else lines[at]) == word
                ),
                None,
            )
            if end is None:
                continue
            body = "\n".join(lines[index:end])
            if _input_may_run(line, word):
                runs.append(body)
            elif not quote:
                runs += _substitutions(body, quoting=False)
            index = end + 1
    text = "\n".join(kept)
    for match in _HERESTRING.finditer(text):
        start = text.rfind("\n", 0, match.start()) + 1
        end = text.find("\n", match.end())
        fed = next(group for group in match.groups() if group is not None)
        if _input_may_run(text[start : end if end >= 0 else len(text)], fed):
            runs.append(fed)
    return text, runs


def _code(command: str) -> tuple[str, list[str]]:
    """The command as a shell reads it, and the nested code it runs: heredocs that may run,
    then command and process substitutions. Comments go first: nothing in them runs."""
    text, runs = _heredocs(command)
    text = _without_comments(text)
    return text, runs + _substitutions(text)


def _ansi_c(text: str) -> str:
    """The text with each ``$'...'`` decoded the way the shell does (``$'\\x63'`` is ``c``)."""

    def decode(match: re.Match[str]) -> str:
        try:
            value = match.group(1).encode("latin-1", "backslashreplace").decode("unicode_escape")
        except (UnicodeError, ValueError):
            return match.group(0)
        return shlex.quote(value)

    return re.sub(r"\$'((?:[^'\\]|\\.)*)'", decode, text)


def _unquoted(text: str) -> str:
    """The text without quote marks and backslashes, which a shell drops from a word."""
    if sys.platform == "win32":
        text = text.casefold()
    return re.sub(r"[\\'\"]", "", _ansi_c(text))


def _mentions(command: str, depth: int = 0) -> bool:
    text, runs = _code(_ansi_c(command))
    if depth < 3 and any(_mentions(script, depth + 1) for script in runs):
        return True
    words = _words(text)
    segments = _segments(text)
    if words is None or segments is None:
        return _LOOSE.search(text) is not None
    if _piped_into_a_runner(words):
        return True
    return any(
        _names_asked(words)
        or (depth < 3 and any(_mentions(script, depth + 1) for script in _scripts(words)))
        for words in segments
    )


def wrapped(command: str) -> bool:
    """Whether a shell command starts a comitia command only the user may approve (see
    ``ASKED``) in any form but the plain one Claude Code's rule matches."""
    return asked_start(command) == "wrapped"


def asked_start(command: str) -> str | None:
    """How a shell command starts a comitia command only the user may approve: ``plain``,
    as the host's rule matches it; ``wrapped``, in any other form; ``None`` when it does
    not start one."""
    if sys.platform == "win32":
        # Check both native paths and shell escapes (Git Bash). A wrapped
        # start in either interpretation must never pass as a plain one.
        command = command.casefold()
        if "\\" in command:
            starts = {_asked_start(command), _asked_start(command.replace("\\", "/"))}
            return "wrapped" if "wrapped" in starts else "plain" if "plain" in starts else None
    return _asked_start(command)


def _asked_start(command: str) -> str | None:
    # A shell drops quotes and backslashes from a name: com'itia' is comitia.
    if COMMAND not in _unquoted(command):
        return None
    # Inside a substitution or a heredoc is never the plain command `comitia check` prints.
    text, runs = _code(_ansi_c(command))
    if any(_mentions(script, 1) for script in runs):
        return "wrapped"
    every = _words(text)
    segments = _segments(text)
    if every is None or segments is None:
        # Not something to take apart: refuse what reads like a start.
        return "wrapped" if _LOOSE.search(_unquoted(text)) is not None else None
    if _piped_into_a_runner(every):
        return "wrapped"
    plain = 0
    for words in segments:
        body = words
        while body and _ASSIGNMENT.match(body[0]):
            body = body[1:]
        if len(body) >= 2 and body[0] == COMMAND and body[1] in ASKED:
            if len(body) < len(words):
                # A variable set in front (`COMITIA_HOME=... comitia run`): a host's
                # rule may not see the start, and `comitia check` never prints one.
                return "wrapped"
            plain += 1
            continue
        if _names_asked(words) or any(_mentions(script, 1) for script in _scripts(words)):
            return "wrapped"
    # The rule sees a plain command only as written, `comitia run`: not "comitia" run.
    if plain > len(_LITERAL_START.findall(text)):
        return "wrapped"
    return "plain" if plain else None


ASK_REASON = (
    "Only you may approve this comitia command. Check it is the one `comitia check` "
    "printed, with the plan you read, before you allow it."
)
# The hook dialects `comitia hook` speaks, past Claude Code's (which Codex shares).
DIALECTS = ("antigravity", "cursor")


def _strings(value: Any) -> Iterator[str]:
    """Every string in a JSON value, however deep."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def _antigravity_decision(data: Mapping[str, Any]) -> dict[str, Any] | None:
    """Antigravity's PreToolUse: always ask about a plain comitia command only the user
    may approve, refuse a wrapped one; else no answer, which leaves the call to
    Antigravity (an empty object would refuse it)."""
    call = data.get("toolCall")
    if not isinstance(call, dict):
        return None
    arguments = call.get("args")
    if call.get("name") == "run_command":
        command = arguments.get("CommandLine") if isinstance(arguments, dict) else None
        start = asked_start(command) if isinstance(command, str) else None
    else:
        # Typed into a shell already running, say: never the plain command it asks about.
        starts = {asked_start(text) for text in _strings(arguments)}
        start = "wrapped" if starts & {"plain", "wrapped"} else None
    if start == "wrapped":
        return {"decision": "deny", "reason": HOOK_REASON}
    if start == "plain":
        return {"decision": "force_ask", "reason": ASK_REASON}
    return None


def _cursor_decision(data: Mapping[str, Any]) -> dict[str, Any]:
    """Cursor's beforeShellExecution: ask about a plain comitia command only the user may
    approve, refuse a wrapped one; else an empty answer, which leaves it to Cursor."""
    command = data.get("command")
    start = asked_start(command) if isinstance(command, str) else None
    if start == "wrapped":
        return {"permission": "deny", "user_message": HOOK_REASON, "agent_message": HOOK_REASON}
    if start == "plain":
        return {"permission": "ask", "user_message": ASK_REASON}
    return {}


def hook_decision(payload: str, dialect: str | None = None) -> dict[str, Any] | None:
    """comitia's hook: refuse a wrapped comitia command; else say nothing.

    ``dialect`` is the host's, when not Claude Code's: Antigravity's also always asks
    about the plain command, and Cursor's asks about it.
    """
    if dialect in DIALECTS:
        try:
            data = json.loads(payload)
            if not isinstance(data, dict):
                return None if dialect == "antigravity" else {}
            if dialect == "antigravity":
                return _antigravity_decision(data)
            return _cursor_decision(data)
        except Exception:
            # A hook that breaks must not let a run through unasked.
            if COMMAND not in _unquoted(payload):
                return None if dialect == "antigravity" else {}
            if dialect == "antigravity":
                return {"decision": "deny", "reason": HOOK_REASON}
            return {"permission": "deny", "user_message": HOOK_REASON}
    try:
        data = json.loads(payload)
        command = data["tool_input"]["command"]
        if not isinstance(command, str):
            return None
        refuse = wrapped(command)
    except (ValueError, KeyError, TypeError):
        return None
    except Exception:
        # A hook that breaks must not let a wrapped run through.
        refuse = COMMAND in _unquoted(payload)
    if not refuse:
        return None
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": HOOK_REASON,
        }
    }


# -- setting up ----------------------------------------------------------------------------


def skill_text() -> str:
    return resources.files("comitia").joinpath("skill", "SKILL.md").read_text(encoding="utf-8")


def _install_skill(
    root: Path, directory: Path, *, label: str = "", force: bool = False, preview: bool = False
) -> list[str]:
    relative = directory / SKILL_NAME / "SKILL.md"
    skill = root / relative
    if skill.is_symlink() or not skill.resolve().is_relative_to(root.resolve()):
        raise HostError(f"Cannot write the skill through {skill}.")
    text = skill_text()
    if skill.is_file() and skill.read_bytes().replace(b"\r\n", b"\n") == text.encode("utf-8"):
        return []
    if skill.exists() and not force:
        target = {_CLAUDE_SKILL_DIR: "claude", Path(".grok/skills"): "grok"}.get(directory, "codex")
        command = f"comitia setup --skill-only --host {target} --force"
        return [f"kept existing {relative}. Use {command} to replace it"]
    if not preview:
        skill.parent.mkdir(parents=True, exist_ok=True)
        skill.write_bytes(text.encode("utf-8"))
    return [f"wrote the `{SKILL_NAME}` skill{label} to {relative}"]


def setup_skills(
    root: Path, hosts: Sequence[str], *, force: bool, preview: bool = False
) -> list[str]:
    """Install the discussion skill without configuring host permissions or hooks."""
    tool_directories = {"claude": _CLAUDE_SKILL_DIR, "grok": Path(".grok/skills")}
    directories = dict.fromkeys(tool_directories.get(host, _SHARED_SKILL_DIR) for host in hosts)
    try:
        for directory in directories:
            skill = root / directory / SKILL_NAME / "SKILL.md"
            if skill.is_symlink() or not skill.resolve().is_relative_to(root.resolve()):
                raise HostError(f"Cannot write the skill through {skill}.")
        return [
            change
            for directory in directories
            for change in _install_skill(root, directory, force=force, preview=preview)
        ]
    except (OSError, RuntimeError) as exc:
        raise HostError(f"Could not install the discussion skill: {exc}") from exc


def _add(items: list[Any], value: str) -> bool:
    if value in items:
        return False
    items.append(value)
    return True


def setup_claude(root: Path, *, strict: bool, preview: bool = False) -> list[str]:
    """Install the skill, the permission rules and the hook for Claude Code in this project.

    Returns what changed. Existing settings are kept; rules are only added. Unless
    ``strict``, no ``ask`` rules and no hook: Claude Code's own permission settings decide.
    The rules that let the read-only commands run unasked, and running comitia outside
    the sandbox, are added under every policy: neither approves anything.
    """
    changes = _install_skill(root, _CLAUDE_SKILL_DIR, preview=preview)

    path = root / ".claude" / "settings.json"
    settings = _read(path)
    permissions = settings.setdefault("permissions", {})
    if not isinstance(permissions, dict):
        raise HostError(f"`permissions` in {path} is not an object.")
    # Unless strict, the ask rules and the hook are left out, so their lists are not made.
    ask = permissions.setdefault("ask", []) if strict else permissions.get("ask", [])
    allow = permissions.setdefault("allow", [])
    sandbox = settings.setdefault("sandbox", {})
    excluded = sandbox.setdefault("excludedCommands", []) if isinstance(sandbox, dict) else None
    hooks = settings.setdefault("hooks", {}) if strict else settings.get("hooks", {})
    if isinstance(hooks, dict):
        before = hooks.setdefault("PreToolUse", []) if strict else hooks.get("PreToolUse", [])
    else:
        before = None
    if (
        not isinstance(ask, list)
        or not isinstance(allow, list)
        or not isinstance(excluded, list)
        or not isinstance(before, list)
    ):
        raise HostError(f"The permission, sandbox or hook lists in {path} are not lists.")
    changed = False
    for command in ASKED if strict else ():
        if _add(ask, _rule(command)):
            changed = True
            changes.append(f"Claude Code now asks you before every `comitia {command}`")
    for command in ALLOWED:
        changed |= _add(allow, _rule(command))
    if strict and not _has_hook(settings):
        before.append({"matcher": "Bash", "hooks": [{"type": "command", "command": HOOK}]})
        changed = True
        changes.append(
            "Claude Code now stops a wrapped `comitia run` (`env comitia run`, say) "
            "and has the agent run the plain command it asks you about"
        )
    if _add(excluded, SANDBOX_EXCLUDED):
        changed = True
        changes.append("comitia runs outside Claude Code's sandbox, so the CLIs reach their logins")
    if changed:
        if not preview:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
        changes.append(f"updated {path.relative_to(root)}")
    return changes
