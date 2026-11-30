"""Panel recipes for ``comitia panel``: ``panels:`` in ``.comitia.yml`` or ``.crossby.yml``.

``PanelLeadConfig``, ``PanelMemberConfig`` and ``PanelConfig`` are copied from crossby
v0.71.0 (``crossby/models/config.py``). ``.comitia.yml`` comes first; a project that
still keeps its panels in ``.crossby.yml``, where ``crossby panel`` read them, works too.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from comitia import store
from comitia.settings import SETTINGS_FILE, SettingsError, load_settings

CROSSBY_FILE = ".crossby.yml"


class PanelLeadConfig(BaseModel):
    """``panels.<name>.lead``: the agent that holds the goal."""

    model_config = ConfigDict(extra="forbid")

    # A person leads instead of an agent (comitia panel reads the terminal).
    human: bool = False
    tool: str | None = None
    model: str | None = None
    effort: str | None = None
    # The lead's folder, relative to the project root.
    folder: str = "."

    @model_validator(mode="after")
    def _tool_or_human(self) -> PanelLeadConfig:
        if self.human == (self.tool is not None):
            raise ValueError("set either tool or human: true")
        return self


class PanelMemberConfig(BaseModel):
    """``panels.<name>.members[]``: one read-only member.

    With ``persona_folder`` comitia provisions that folder in the tool's own
    layout (``instructions`` becomes its instruction file, ``skills`` its
    skills, ``files`` maps material paths to source files). Otherwise the
    member answers from ``folder`` and ``instructions`` travels in the
    envelope.
    """

    model_config = ConfigDict(extra="forbid")

    id: str
    name: str | None = None
    # A person takes this seat instead of an agent.
    human: bool = False
    tool: str | None = None
    model: str | None = None
    effort: str | None = None
    folder: str = "."
    persona_folder: str | None = None
    instructions: str | None = None
    skills: list[str] = Field(default_factory=list)
    files: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _tool_or_human(self) -> PanelMemberConfig:
        if self.human == (self.tool is not None):
            raise ValueError("set either tool or human: true")
        if self.human and (self.persona_folder or self.instructions or self.skills or self.files):
            raise ValueError("a human member takes no folder, instructions, skills or files")
        return self


class PanelConfig(BaseModel):
    """``panels.<name>``: a recipe for ``comitia panel``."""

    model_config = ConfigDict(extra="forbid")

    lead: PanelLeadConfig
    members: list[PanelMemberConfig]
    visibility: Literal["private", "shared"] = "private"
    max_rounds: int = Field(default=5, ge=1)
    concurrency: int = Field(default=4, ge=1)
    timeout: float = Field(default=1800.0, gt=0)
    turn_timeout: float = Field(default=600.0, gt=0)
    # A file whose text replaces the lead's opening notice wording.
    notice: str | None = None
    require_blocked: list[str] = Field(default_factory=list)
    # Seconds a human seat may take to reply.
    human_timeout: float = Field(default=1800.0, gt=0)


class PanelsError(Exception):
    """The file that names the panels cannot be read, or a panel in it is not valid."""


@dataclass(frozen=True)
class Panels:
    """The panel recipes a project names, and where they came from."""

    recipes: dict[str, PanelConfig]
    # The file they were read from; None when no file names any.
    source: Path | None
    # The folder each recipe's paths are relative to: its file's.
    root: Path


def load_panels(start: Path) -> Panels:
    """The panels of the project ``start`` is in.

    ``panels:`` in ``.comitia.yml`` at the project root, when it has any; otherwise
    in the nearest ``.crossby.yml`` at or above ``start``, as ``crossby panel`` found it.
    """
    project = store.project_root(start)
    try:
        settings = load_settings(project)
    except SettingsError as exc:
        raise PanelsError(str(exc)) from None
    if settings.panels:
        path = project / SETTINGS_FILE
        return Panels(_validated(settings.panels, path), path, project)
    found = _crossby_file(start)
    if found is None:
        return Panels({}, None, start)
    block = _read(found).get("panels") or {}
    if not isinstance(block, dict):
        raise PanelsError(f"{found}: `panels` must be a mapping of panel names to recipes.")
    return Panels(_validated(block, found), found, found.parent)


def _crossby_file(start: Path) -> Path | None:
    for folder in (start, *start.parents):
        candidate = folder / CROSSBY_FILE
        if candidate.exists() or candidate.is_symlink():
            return candidate
    return None


def _read(path: Path) -> dict[str, Any]:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        raise PanelsError(f"{path} cannot be read: {exc}") from None
    except yaml.YAMLError as exc:
        raise PanelsError(f"{path} is not valid YAML: {exc}") from None
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise PanelsError(f"{path} must be a mapping.")
    return data


def _validated(block: dict[str, Any], path: Path) -> dict[str, PanelConfig]:
    recipes: dict[str, PanelConfig] = {}
    for name, value in block.items():
        try:
            recipes[str(name)] = PanelConfig.model_validate(value)
        except ValidationError as exc:
            problems = "; ".join(
                f"{'.'.join(str(part) for part in error['loc']) or 'panel'}: {error['msg']}"
                for error in exc.errors()
            )
            raise PanelsError(f"{path}: panel `{name}` is not valid: {problems}") from None
    return recipes
