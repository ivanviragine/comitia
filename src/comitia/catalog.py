"""What a recipe can choose from: the tools crossby can ask, their models and efforts.

Read from crossby's adapters (``crossby.ai_tools``, a supported export), so the
lists follow the installed adapters. Grok Build lists models from the signed-in
account, and a recipe can supply any model ID its backend accepts.
"""

from __future__ import annotations

import json
import shutil
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from crossby.ai_tools import AbstractAITool
from crossby.api import AIToolID, RouteError, family_of, route

from comitia.plan import PERSONA_INSTRUCTIONS


def _model_family(
    tool: AIToolID, model: str, project: Path, env: Mapping[str, str] | None, home: Path | None
) -> str | None:
    if tool is not AIToolID.GROK:
        return family_of(model)
    try:
        return route(tool, model, project=project, env=env, home=home).family
    except RouteError:
        return None


def tools(
    project: Path, *, env: Mapping[str, str] | None = None, home: Path | None = None
) -> list[dict[str, Any]]:
    """Every tool that can take part, with what its form fields may hold."""
    found: list[dict[str, Any]] = []
    for tool in AIToolID:
        try:
            adapter = AbstractAITool.get(tool)
            caps = adapter.capabilities()
            if not caps.supports_headless:
                continue
            models = [
                {
                    "id": model.id,
                    "tier": model.tier.value if model.tier else None,
                    "family": _model_family(tool, model.id, project, env, home),
                }
                for model in adapter.get_models()
            ]
            found.append(
                {
                    "id": tool.value,
                    "name": caps.display_name,
                    "installed": shutil.which(caps.binary) is not None,
                    "models": models if caps.supports_model_flag else [],
                    "takes_model": bool(caps.supports_model_flag),
                    "effort_requires_model": tool is AIToolID.GROK,
                    "efforts": [e.value for e in caps.supported_efforts]
                    if caps.supports_effort
                    else [],
                }
            )
        except Exception:
            # An adapter this crossby cannot describe still works by name in the YAML.
            continue
    return found


def skills(root: Path) -> list[str]:
    """Skill folders of the project: each holds a ``SKILL.md``."""
    found = set()
    for pattern in ("skills/*", "*/skills/*", ".claude/skills/*", ".agents/skills/*"):
        for path in root.glob(f"{pattern}/SKILL.md"):
            found.add(path.parent.relative_to(root).as_posix())
    return sorted(found)


def mcp(root: Path) -> list[str]:
    """Names of the MCP servers the project defines in ``.mcp.json``."""
    try:
        declared = json.loads((root / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]
    except (OSError, ValueError, KeyError, TypeError):
        return []
    return sorted(declared) if isinstance(declared, dict) else []


def personas(root: Path) -> list[str]:
    """Folders of the project that hold a persona: an ``instructions.md``."""
    found = []
    for pattern in (f"*/{PERSONA_INSTRUCTIONS}", f"*/*/{PERSONA_INSTRUCTIONS}"):
        for path in root.glob(pattern):
            relative = path.parent.relative_to(root)
            if not any(part.startswith(".") for part in relative.parts):
                found.append(relative.as_posix())
    return sorted(found)
