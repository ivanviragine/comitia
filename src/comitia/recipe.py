"""Recipes: who discusses and how. What they discuss comes with each run.

A recipe is a plain YAML file the user owns, in ``recipes/`` of their project.
Built-in recipes ship with the package; ``recipe new`` copies one.
"""

from __future__ import annotations

import re
from importlib import resources
from pathlib import Path, PureWindowsPath

from crossby.api import AIToolID, EffortLevel
from pydantic import BaseModel, ConfigDict, field_validator, model_validator

RECIPES_DIR = "recipes"
_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")


class RecipeError(Exception):
    """A recipe cannot be found or is not valid."""


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class AgentConfig(_Model):
    """Validated settings for a participant, lead or synthesizer running an agent."""

    tool: AIToolID
    model: str | None = None
    effort: EffortLevel | None = None
    id: str
    # A file of instructions (relative to the project), or literal text.
    instructions: str | None = None
    # A folder holding ``instructions.md`` and reference files the participant can read.
    persona: str | None = None
    # Skill folders of the project (each holding ``SKILL.md``) this participant gets
    # for the run, in a folder of its own.
    skills: tuple[str, ...] = ()
    # Let a tool with no search tool of its own (Antigravity) run search and read
    # commands. Such a command can also write, so the plan says writes are not blocked.
    search_commands: bool = False
    # MCP servers of the project's ``.mcp.json`` this participant gets for the run, by
    # name, on top of the ones its tool already has. In a folder of its own.
    mcp: tuple[str, ...] = ()

    @field_validator("mcp")
    @classmethod
    def _servers_are_named_once(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        cleaned = tuple(item.strip() for item in value)
        if any(not item for item in cleaned) or len(set(cleaned)) != len(cleaned):
            raise ValueError("name each MCP server once")
        return cleaned

    @field_validator("skills")
    @classmethod
    def _skills_are_named_once(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        cleaned = tuple(item.strip().rstrip("/") for item in value)
        if any(not item for item in cleaned) or len(set(cleaned)) != len(cleaned):
            raise ValueError("name each skill folder once")
        return cleaned

    @field_validator("id")
    @classmethod
    def _id_is_plain(cls, value: str) -> str:
        if not _ID.fullmatch(value):
            raise ValueError("an id is lowercase letters, digits, - and _, at most 32 characters")
        return value

    @model_validator(mode="after")
    def _one_source_of_instructions(self) -> AgentConfig:
        if self.instructions is not None and self.persona is not None:
            raise ValueError(f"{self.id}: give instructions or a persona folder, not both")
        return self


def catalog_identity(root: Path, ref: str) -> tuple[str, str | None]:
    """Return the display name and the exact project filename used for rechecks."""
    folder = root / RECIPES_DIR
    path = root / ref
    try:
        if Path(ref).name == ref:
            if path.is_file():
                # The CLI searches the project root first. Preserve that
                # source even when its contents match a catalog recipe.
                return f"./{ref}", None
            # Match the loader's order when both extensions are present.
            for extension in (".yml", ".yaml"):
                if (folder / (ref + extension)).is_file():
                    return ref, ref + extension
        if path.suffix.lower() in {".yml", ".yaml"} and path.parent.resolve() == folder.resolve():
            return path.stem, path.name
    except (OSError, RuntimeError, ValueError):
        pass
    return ref, None


def public_name(ref: str) -> str:
    """Keep local paths out of review bodies, including older saved plans."""
    path = PureWindowsPath(ref)
    return path.stem if path.suffix.lower() in {".yml", ".yaml"} else path.name


def builtins() -> dict[str, str]:
    """Every built-in recipe shipped with the package, by name."""
    found: dict[str, str] = {}
    for entry in resources.files("comitia").joinpath("builtins").iterdir():
        if entry.name.endswith(".yml"):
            found[entry.name[: -len(".yml")]] = entry.read_text(encoding="utf-8")
    return dict(sorted(found.items()))


_BLANK = """participants:
  expert: {tool: claude}
exchange: {type: independent}
outputs:
  opinion: {type: responses, source: participants}
"""


def new(root: Path, name: str, *, builtin: str | None = None) -> Path:
    """Write ``recipes/NAME.yml``, from scratch or from a built-in recipe; never overwrites."""
    if not _ID.fullmatch(name):
        raise RecipeError("A recipe name is lowercase letters, digits, - and _.")
    if builtin is None:
        text = _BLANK
    else:
        shipped = builtins()
        if builtin not in shipped:
            raise RecipeError(
                f"No built-in recipe `{builtin}` (built-in recipes: {', '.join(shipped)})."
            )
        text = shipped[builtin]
    target = root / RECIPES_DIR / f"{name}.yml"
    if target.exists():
        raise RecipeError(f"{target} already exists.")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    return target


def own(root: Path) -> dict[str, Path]:
    """The project's own recipes, by name."""
    folder = root / RECIPES_DIR
    if not folder.is_dir():
        return {}
    return {path.stem: path for path in sorted(folder.glob("*.y*ml"))}


def save(root: Path, name: str, text: str) -> Path:
    """Write ``recipes/NAME.yml`` after checking it is a valid recipe; replaces it whole."""
    if not _ID.fullmatch(name):
        raise RecipeError("A recipe name is lowercase letters, digits, - and _.")
    from comitia import contract

    contract.parse(text)
    existing = own(root).get(name)
    target = existing or root / RECIPES_DIR / f"{name}.yml"
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.tmp")
    temporary.write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8")
    temporary.replace(target)
    return target


def delete(root: Path, name: str) -> None:
    path = own(root).get(name)
    if path is None:
        raise RecipeError(f"No recipe `{name}` in {root / RECIPES_DIR}.")
    path.unlink()
