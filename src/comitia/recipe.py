"""Recipes: who discusses and how. What they discuss comes with each run.

A recipe is a plain YAML file the user owns, in ``recipes/`` of their project.
Starter recipes ship with the package; ``recipe new`` copies one.
"""

from __future__ import annotations

import re
from importlib import resources
from pathlib import Path
from typing import Any, Literal

import yaml
from crossby.api import AIToolID, EffortLevel, RestrictionChannel
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from comitia.settings import Approval

RECIPES_DIR = "recipes"
DEFAULT_TURN_TIMEOUT = 15 * 60.0
DEFAULT_MAX_ROUNDS = 4
MAX_ROUNDS = 20
_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")
# How a lead names a participant in a consultation or panel: `@id`.
_ADDRESSABLE = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")
_DURATION = re.compile(r"(\d+(?:\.\d+)?)\s*(s|m|h)?")
# A lead questions the others: one in a consultation, several in a panel.
DISCUSSIONS = frozenset({"consultation", "panel"})


class RecipeError(Exception):
    """A recipe cannot be found or is not valid."""


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class CapacityCandidate(_Model):
    tool: AIToolID
    model: str = Field(min_length=1)
    effort: EffortLevel | None = None

    @field_validator("model")
    @classmethod
    def _model_is_named(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("choose an explicit model")
        return value.strip()


class Seat(_Model):
    """A tool with its model and effort: a participant's, or the report writer's."""

    tool: AIToolID
    model: str | None = None
    effort: EffortLevel | None = None
    capacity_candidates: tuple[CapacityCandidate, ...] = Field(default=(), max_length=6)


class Participant(Seat):
    """One agent in a discussion."""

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
    def _one_source_of_instructions(self) -> Participant:
        if self.instructions is not None and self.persona is not None:
            raise ValueError(f"{self.id}: give instructions or a persona folder, not both")
        return self


class Limits(_Model):
    turn_timeout: float = DEFAULT_TURN_TIMEOUT
    # In a consultation or panel: the most messages the lead may send the others.
    max_rounds: int = Field(default=DEFAULT_MAX_ROUNDS, ge=1, le=MAX_ROUNDS)

    @field_validator("turn_timeout", mode="before")
    @classmethod
    def _parse_duration(cls, value: Any) -> Any:
        if isinstance(value, str):
            match = _DURATION.fullmatch(value.strip())
            if not match:
                raise ValueError("a duration looks like 90s, 15m or 1h")
            return float(match[1]) * {"s": 1, "m": 60, "h": 3600}[match[2] or "s"]
        return value

    @field_validator("turn_timeout")
    @classmethod
    def _positive(cls, value: float) -> float:
        if not 0 < value <= 6 * 3600:
            raise ValueError("turn_timeout must be between 1s and 6h")
        return value


class Recipe(_Model):
    """A reusable description of a discussion.

    ``answers``: each participant reviews on its own. ``consultation``: the lead
    questions one other participant. ``panel``: the lead questions several,
    addressing each by ``@id``.
    """

    format: Literal["answers", "consultation", "panel"] = "answers"
    participants: tuple[Participant, ...] = Field(min_length=1)
    # In a consultation or panel: the participant who leads; by default the first.
    lead: str | None = None
    # In a panel: whether each participant also sees the others' replies ("shared"),
    # or only what the lead sends it ("private").
    visibility: Literal["private", "shared"] = "private"
    limits: Limits = Limits()
    # What the report should focus on; its format is fixed.
    report_instructions: str | None = None
    # Who writes the report; by default the lead's tool, model and effort, or in
    # `answers` the first participant's.
    synthesizer: Seat | None = None
    # Every company the material may reach. A request, not a permission:
    # only the user's approval of the plan allows them.
    providers: tuple[str, ...] | None = None
    # Restrictions every participant must have, beyond read-only.
    require_blocked: frozenset[RestrictionChannel] = frozenset()
    # Who approves a run of this recipe. Only tightens the project's `.comitia.yml`:
    # the stricter of the two applies.
    approval: Approval | None = None

    @field_validator("providers", mode="before")
    @classmethod
    def _lowercase(cls, value: Any) -> Any:
        if isinstance(value, list | tuple):
            return tuple(str(item).strip().lower() for item in value)
        return value

    @model_validator(mode="after")
    def _ids_are_unique(self) -> Recipe:
        ids = [item.id for item in self.participants]
        if len(set(ids)) != len(ids):
            raise ValueError("participant ids must be unique")
        if "writer" in ids:
            raise ValueError("`writer` names the report writer; choose another participant id")
        return self

    @model_validator(mode="after")
    def _discussion_is_coherent(self) -> Recipe:
        if self.format not in DISCUSSIONS:
            if self.lead is not None:
                raise ValueError("`lead` is for a consultation or a panel; `answers` has none")
            if self.visibility != "private":
                raise ValueError("`visibility` is for a panel")
            return self
        count = len(self.participants)
        if self.format == "consultation" and count != 2:
            raise ValueError(
                f"a consultation is a lead and one other participant, not {count}; "
                "a lead with several is a `panel`"
            )
        if self.format == "panel" and count < 3:
            raise ValueError(
                "a panel is a lead and at least two others; a lead and one is a `consultation`"
            )
        if self.format == "consultation" and self.visibility != "private":
            raise ValueError("`visibility` is for a panel")
        ids = [item.id for item in self.participants]
        if self.lead is not None and self.lead not in ids:
            raise ValueError(f"`lead` names no participant: {self.lead}")
        for item in self.participants:
            if not _ADDRESSABLE.fullmatch(item.id) or item.id in {"all", "lead"}:
                raise ValueError(
                    f"{item.id}: in a {self.format} the lead addresses participants as @id, "
                    "so an id is lowercase letters, digits and -, and not `all` or `lead`"
                )
            # The lead answers from the project: a folder of its own is for the others.
            # Search commands loosen a seat's restrictions, which a panel sets for all.
            lead = self.lead or self.participants[0].id
            limited = (
                [("persona", item.persona), ("skills", item.skills), ("mcp", item.mcp)]
                if item.id == lead
                else []
            )
            for key, value in [*limited, ("search_commands", item.search_commands)]:
                if value:
                    where = "the lead" if key != "search_commands" else f"a {self.format}"
                    raise ValueError(
                        f"{item.id}: `{key}` is not for {where} yet; give it `instructions`"
                    )
        if self.isolated:
            raise ValueError(
                f"isolation (reads_outside_workspace) works in `answers` only for now: in a "
                f"{self.format} every participant answers from the project"
            )
        return self

    @property
    def discussion(self) -> bool:
        return self.format in DISCUSSIONS

    @property
    def lead_participant(self) -> Participant | None:
        """Who leads a consultation or panel; ``None`` in `answers`."""
        if not self.discussion:
            return None
        chosen = self.lead or self.participants[0].id
        return next(item for item in self.participants if item.id == chosen)

    @property
    def writer(self) -> Seat:
        first = self.lead_participant or self.participants[0]
        return self.synthesizer or Seat(tool=first.tool, model=first.model, effort=first.effort)

    @property
    def isolated(self) -> bool:
        return RestrictionChannel.READS_OUTSIDE_WORKSPACE in self.require_blocked


class LoadedRecipe(_Model):
    name: str
    # Where it was read from; ``None`` for a starter run straight from the package.
    path: Path | None
    text: str
    recipe: Recipe


def parse(text: str, *, name: str) -> Recipe:
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise RecipeError(f"{name} is not valid YAML: {exc}") from None
    if not isinstance(data, dict):
        raise RecipeError(f"{name} must be a mapping of recipe keys.")
    try:
        return Recipe.model_validate(data)
    except ValidationError as exc:
        errors = exc.errors()

        def explained(error: Any) -> bool:
            # A list whose only item is invalid is also reported as too short; the item says why.
            loc = tuple(error["loc"])
            return error["type"] == "too_short" and any(
                len(other["loc"]) > len(loc) and tuple(other["loc"][: len(loc)]) == loc
                for other in errors
            )

        problems = "; ".join(
            f"{'.'.join(str(part) for part in error['loc']) or 'recipe'}: {error['msg']}"
            for error in errors
            if not explained(error)
        )
        raise RecipeError(f"{name} is not a valid recipe: {problems}") from None


def starters() -> dict[str, str]:
    """Every starter recipe shipped with the package, by name."""
    found: dict[str, str] = {}
    for entry in resources.files("comitia").joinpath("starters").iterdir():
        if entry.name.endswith(".yml"):
            found[entry.name[: -len(".yml")]] = entry.read_text(encoding="utf-8")
    return dict(sorted(found.items()))


def load(root: Path, reference: str) -> LoadedRecipe:
    """A recipe by path, by name in ``recipes/``, or a starter by name."""
    candidates = [Path(reference)]
    if not Path(reference).is_absolute():
        candidates = [
            root / reference,
            root / RECIPES_DIR / f"{reference}.yml",
            root / RECIPES_DIR / f"{reference}.yaml",
        ]
    for candidate in candidates:
        if candidate.is_file():
            text = candidate.read_text(encoding="utf-8")
            return LoadedRecipe(
                name=candidate.stem,
                path=candidate.resolve(),
                text=text,
                recipe=parse(text, name=str(candidate)),
            )
    shipped = starters()
    if reference in shipped:
        text = shipped[reference]
        return LoadedRecipe(
            name=reference, path=None, text=text, recipe=parse(text, name=f"starter {reference}")
        )
    known = ", ".join(shipped) or "none"
    raise RecipeError(
        f"No recipe `{reference}` in {root / RECIPES_DIR}, and no starter by that name "
        f"(starters: {known})."
    )


_BLANK = """\
# A recipe says who discusses and how; what they discuss comes with each run.
# format: answers (each on its own), consultation (the lead questions one other)
# or panel (the lead questions several, by @id).
format: answers
participants:
  - {id: claude, tool: claude}
  # - {id: gemini, tool: antigravity-cli, model: gemini-4-carbon, effort: high,
  #    instructions: personas/skeptical-pm.md}
  # - {id: security, tool: claude, skills: [skills/threat-model]}   # its own folder, with the skill
limits: {turn_timeout: 15m}
# report_instructions: What the report should focus on.
# providers: [anthropic]      # every company the material may reach
"""


def new(root: Path, name: str, *, starter: str | None = None) -> Path:
    """Write ``recipes/NAME.yml``, from scratch or from a starter; never overwrites."""
    if not _ID.fullmatch(name):
        raise RecipeError("A recipe name is lowercase letters, digits, - and _.")
    if starter is None:
        text = _BLANK
    else:
        shipped = starters()
        if starter not in shipped:
            raise RecipeError(f"No starter `{starter}` (starters: {', '.join(shipped)}).")
        text = shipped[starter]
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


def duration(seconds: float) -> str:
    """A turn timeout as a recipe writes it: ``15m``, ``90s``."""
    if seconds >= 3600 and seconds % 3600 == 0:
        return f"{int(seconds // 3600)}h"
    if seconds >= 60 and seconds % 60 == 0:
        return f"{int(seconds // 60)}m"
    return f"{seconds:g}s"


def render(recipe: Recipe) -> str:
    """A recipe as YAML, with only what differs from the defaults."""
    participants = []
    for item in recipe.participants:
        entry: dict[str, Any] = {"id": item.id, "tool": item.tool.value}
        if item.model:
            entry["model"] = item.model
        if item.effort:
            entry["effort"] = item.effort.value
        if item.capacity_candidates:
            entry["capacity_candidates"] = [
                candidate.model_dump(mode="json", exclude_none=True)
                for candidate in item.capacity_candidates
            ]
        if item.instructions:
            entry["instructions"] = item.instructions
        if item.persona:
            entry["persona"] = item.persona
        if item.skills:
            entry["skills"] = list(item.skills)
        if item.search_commands:
            entry["search_commands"] = True
        if item.mcp:
            entry["mcp"] = list(item.mcp)
        participants.append(entry)
    limits: dict[str, Any] = {"turn_timeout": duration(recipe.limits.turn_timeout)}
    if recipe.discussion:
        limits["max_rounds"] = recipe.limits.max_rounds
    data: dict[str, Any] = {"format": recipe.format, "participants": participants}
    if recipe.lead is not None:
        data["lead"] = recipe.lead
    if recipe.visibility != "private":
        data["visibility"] = recipe.visibility
    data["limits"] = limits
    if recipe.report_instructions:
        data["report_instructions"] = recipe.report_instructions
    if recipe.synthesizer is not None:
        writer: dict[str, Any] = {"tool": recipe.synthesizer.tool.value}
        if recipe.synthesizer.model:
            writer["model"] = recipe.synthesizer.model
        if recipe.synthesizer.effort:
            writer["effort"] = recipe.synthesizer.effort.value
        if recipe.synthesizer.capacity_candidates:
            writer["capacity_candidates"] = [
                candidate.model_dump(mode="json", exclude_none=True)
                for candidate in recipe.synthesizer.capacity_candidates
            ]
        data["synthesizer"] = writer
    if recipe.providers is not None:
        data["providers"] = list(recipe.providers)
    if recipe.require_blocked:
        data["require_blocked"] = sorted(channel.value for channel in recipe.require_blocked)
    if recipe.approval is not None:
        data["approval"] = recipe.approval
    return yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=100)


def save(root: Path, name: str, text: str) -> Path:
    """Write ``recipes/NAME.yml`` after checking it is a valid recipe; replaces it whole."""
    if not _ID.fullmatch(name):
        raise RecipeError("A recipe name is lowercase letters, digits, - and _.")
    parse(text, name=name)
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
