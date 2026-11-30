"""The project's own settings, in ``.comitia.yml`` at its root.

The file is the user's: an agent can write a recipe, so a recipe may only tighten
what this file sets, and there is no flag or environment variable for it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

SETTINGS_FILE = ".comitia.yml"

# Who approves a run: the host's own permission flow (``host``), nobody (``none``), or
# only the user's own prompt (``strict``).
Approval = Literal["host", "none", "strict"]
_RANK: dict[Approval, int] = {"none": 0, "host": 1, "strict": 2}


class SettingsError(Exception):
    """``.comitia.yml`` cannot be read or is not valid."""


class ProjectSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    approval: Approval = "host"
    # Read by `comitia panel` (#36); validated there.
    panels: dict[str, Any] = Field(default_factory=dict)


def load_settings(root: Path) -> ProjectSettings:
    """The settings in ``root``'s ``.comitia.yml``; the defaults if there is none."""
    path = root / SETTINGS_FILE
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ProjectSettings()
    except (OSError, UnicodeDecodeError) as exc:
        raise SettingsError(f"{path} cannot be read: {exc}") from None
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise SettingsError(f"{path} is not valid YAML: {exc}") from None
    if data is None:
        return ProjectSettings()
    if not isinstance(data, dict):
        raise SettingsError(f"{path} must be a mapping of settings, such as `approval: host`.")
    try:
        return ProjectSettings.model_validate(data)
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(part) for part in error['loc']) or 'settings'}: {error['msg']}"
            for error in exc.errors()
        )
        raise SettingsError(f"{path} is not valid: {problems}") from None


def effective_approval(project: Approval, recipe: Approval | None) -> Approval:
    """The stricter of the project's preset and the recipe's; a recipe only tightens."""
    if recipe is None:
        return project
    return recipe if _RANK[recipe] > _RANK[project] else project
