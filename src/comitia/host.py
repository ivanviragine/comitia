"""Install discussion skills and remove rules written by older releases on request."""

from __future__ import annotations

import json
import os
import re
import shutil
from collections.abc import Sequence
from importlib import import_module, resources
from pathlib import Path
from typing import Any

from crossby.ai_tools import AbstractAITool
from crossby.api import AIToolID

from comitia import __version__, store

HOSTS = ("claude", "codex", "antigravity", "cursor", "grok")
SKILL_NAME = "discuss"
_SHARED_SKILL_DIR = Path(".agents/skills")
_CLAUDE_SKILL_DIR = Path(".claude/skills")
INSTALL = f"uv tool install comitia=={__version__}"
INSTALL_HELP = (
    f"For a published build run {INSTALL}. For a checkout run uv tool install . from its root. "
    "For an unpublished Git build run uv tool install git+https://github.com/ivanviragine/"
    "comitia.git@COMMIT with COMMIT replaced by the reviewed commit SHA."
)


class HostError(Exception):
    """The skill or legacy configuration cannot be read or written."""


def prerequisites(
    root: Path, *, accounts: bool = False, versions: bool = True
) -> tuple[dict[str, Any], str]:
    """Ask the Crossby library in this environment. A host doesn't select recipe tools."""
    try:
        shared = import_module("crossby.prerequisites")
    except ModuleNotFoundError as exc:
        if exc.name != "crossby.prerequisites":
            raise
        message = (
            "Prerequisite checks require a newer Crossby library in Comitia's environment. "
            "Upgrade Comitia with its dependencies or install the matching suite builds."
        )
    else:
        try:
            report = shared.inspect_setup(
                root, product="comitia", accounts=accounts, versions=versions
            )
            return report, shared.format_setup(report)
        except (OSError, RuntimeError, ValueError):
            # A diagnostic failure must neither reveal provider output nor block local skills.
            message = "Crossby could not check prerequisites. Retry comitia setup --check."
    return {"product": "comitia", "error": message}, message


def on_path() -> bool:
    return shutil.which("comitia") is not None


def _is_installed(tool: AIToolID) -> bool:
    return shutil.which(AbstractAITool.get(tool).capabilities().binary) is not None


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
        command = f"comitia setup --host {target} --force"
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


def _read(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise HostError(f"Cannot read {path}: {exc}") from None
    if not isinstance(data, dict):
        raise HostError(f"{path} is not a settings object.")
    return data


_ASKED = ("run", "dismiss", "post", "resume")
_ALLOWED = ("check", "status", "report", "runs", "note")


def _managed_hook(entry: Any, target: str) -> bool:
    if not isinstance(entry, dict):
        return False
    if target == "cursor":
        command = entry.get("command")
        expected = {"command": command, "failClosed": True}
    else:
        hooks = entry.get("hooks")
        if not isinstance(hooks, list) or len(hooks) != 1 or not isinstance(hooks[0], dict):
            return False
        command = hooks[0].get("command")
        matcher = "run_command|send_command_input|shell_exec" if target == "antigravity" else "Bash"
        expected = {"matcher": matcher, "hooks": [{"type": "command", "command": command}]}
    if entry != expected or not isinstance(command, str):
        return False
    if target in ("claude", "codex"):
        return command == "comitia hook"
    return bool(re.fullmatch(
        r"(?:\S*[/\\])?comitia(?:\.exe)? hook " + target, command,
        flags=re.IGNORECASE if os.name == "nt" else 0,
    ))


def remove_rules(root: Path, hosts: Sequence[str], *, preview: bool) -> list[str]:
    """Only remove exact entries previously written by setup. Leave customizations alone."""
    home = Path.home()
    codex = Path(os.environ.get("CODEX_HOME") or home / ".codex").expanduser()
    paths = {
        "claude": root / ".claude/settings.json",
        "codex": codex / "hooks.json",
        "antigravity": home / ".gemini/config/hooks.json",
        "cursor": home / ".cursor/hooks.json",
    }
    updates: dict[Path, str] = {}
    for target, path in paths.items():
        if target not in hosts or not path.is_file():
            continue
        path = path.resolve()
        data = json.loads(updates[path]) if path in updates else _read(path)
        original = json.dumps(data)
        if target == "claude":
            for group, key, rules in (
                ("permissions", "ask", [f"Bash(comitia {c}:*)" for c in _ASKED]),
                ("permissions", "allow", [f"Bash(comitia {c}:*)" for c in _ALLOWED]),
                ("sandbox", "excludedCommands", ["comitia"]),
            ):
                section = data.get(group)
                if isinstance(section, dict) and isinstance(items := section.get(key), list):
                    section[key] = [item for item in items if item not in rules]
        group = "comitia" if target == "antigravity" else "hooks"
        key = "beforeShellExecution" if target == "cursor" else "PreToolUse"
        section = data.get(group)
        if isinstance(section, dict) and isinstance(items := section.get(key), list):
            section[key] = [item for item in items if not _managed_hook(item, target)]
            if target == "antigravity" and items and section == {key: []}:
                del data[group]
        if json.dumps(data) != original:
            updates[path] = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    rules_file = codex / "rules/comitia.rules"
    if "codex" in hosts and rules_file.is_file():
        lines = rules_file.read_bytes().decode("utf-8").splitlines(keepends=True)
        managed = {
            f'prefix_rule(pattern=["comitia", "{command}"], decision="prompt", '
            f'justification="only the user may approve comitia {command}")'
            for command in _ASKED
        }
        kept = [
            line for line in lines if line.removeprefix("\ufeff").rstrip("\r\n") not in managed
        ]
        if kept != lines:
            updates[rules_file] = "".join(kept)
    if not preview:
        for path, text in updates.items():
            if not text and not path.is_symlink():
                path.unlink()
            elif path == rules_file:
                # Removing lines only shortens a rule file. Keep its owner, ACLs and links.
                with path.open("r+b") as handle:
                    handle.write(text.encode("utf-8"))
                    handle.truncate()
            else:
                # Replace JSON atomically, preserving symlinks and permission bits.
                destination = path.resolve()
                store.write_text(destination, text, mode=destination.stat().st_mode & 0o777)
    return [f"Remove Comitia rules from {path}" for path in updates]
