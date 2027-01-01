"""Declarative contracts shared by planning, execution and the editors."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from string import Template
from typing import Any, Literal, Self

import yaml
from crossby.api import AIToolID, EffortLevel, RestrictionChannel
from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator, model_validator

from comitia.settings import Approval

_ID = re.compile(r"[a-z][a-z0-9_-]{0,31}")
SOURCES = {
    "lead": {"answer", "decision"},
    "exchange": {"transcript", "aggregate", "artifact"},
    "participants": {"responses", "findings"},
    "synthesizer": {
        "recommendation",
        "summary",
        "plan",
        "document",
        "comparison",
        "ideas",
        "custom",
    },
}
KINDS: dict[str, type | tuple[type, ...]] = {
    "string": str,
    "integer": int,
    "number": (int, float),
    "boolean": bool,
}


# What a participant can look like in the browser. Crossby draws them, see web/static/faces.js.
ICONS = (
    "analyst",
    "architect",
    "buyer",
    "correctness",
    "cto",
    "delivery",
    "designer",
    "editor",
    "expert",
    "operations",
    "product",
    "reviewer",
    "security",
    "skeptic",
    "support",
    "tester",
)


class UniqueLoader(yaml.SafeLoader):
    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[Any, Any]:
        seen: set[str] = set()
        for key, _ in node.value:
            name = self.construct_object(key)
            if not isinstance(name, str) or name in seen:
                raise ValueError(f"expected unique string keys at line {key.start_mark.line + 1}")
            seen.add(name)
        return super().construct_mapping(node, deep=deep)


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


SYNTHESIZER_ID = "synthesizer"


class CapacityCandidate(Contract):
    tool: AIToolID
    model: str = Field(min_length=1)
    effort: EffortLevel | None = None

    @field_validator("model")
    @classmethod
    def _model_is_named(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("choose an explicit model")
        return value.strip()


class Participant(Contract):
    tool: AIToolID | None = None
    human: bool = False
    model: str | None = None
    effort: EffortLevel | None = None
    # Preserve existing v2 approval hashes for recipes without alternatives.
    capacity_candidates: tuple[CapacityCandidate, ...] = Field(
        default=(), exclude_if=lambda choices: not choices
    )
    instructions: str | None = None
    persona: str | None = None
    skills: tuple[str, ...] = ()
    mcp: tuple[str, ...] = ()
    stance: str | None = None
    # Only a picture. Nobody who takes part is told, and plans without one stay as they were.
    icon: str | None = Field(default=None, exclude_if=lambda icon: icon is None)

    @field_validator("icon")
    @classmethod
    def drawn_icon(cls, value: str | None, info: ValidationInfo) -> str | None:
        if value is not None and value not in ICONS and info.context != "saved_plan":
            raise ValueError("choose one of " + ", ".join(ICONS))
        return value

    @field_validator("stance")
    @classmethod
    def nonblank_stance(cls, value: str | None, info: ValidationInfo) -> str | None:
        if value is not None and not value.strip() and info.context != "saved_plan":
            raise ValueError("stance must contain a position to defend")
        return value

    @model_validator(mode="after")
    def occupant(self) -> Self:
        if self.human == (self.tool is not None):
            raise ValueError("choose one tool or human: true")
        if self.human and (
            self.model
            or self.effort
            or self.skills
            or self.mcp
            or self.persona
            or self.capacity_candidates
        ):
            raise ValueError("a human needs no agent configuration")
        if self.persona and self.instructions:
            raise ValueError("choose persona or instructions")
        return self


class Lead(Contract):
    authority: Literal["moderate", "decide"]
    participant: str | None = None
    tool: AIToolID | None = None
    human: bool = False
    model: str | None = None
    effort: EffortLevel | None = None
    # Preserve existing v2 approval hashes for recipes without alternatives.
    capacity_candidates: tuple[CapacityCandidate, ...] = Field(
        default=(), exclude_if=lambda choices: not choices
    )
    instructions: str | None = None

    def resolve(self, roles: dict[str, Participant]) -> tuple[str, Participant]:
        attrs = self.model_dump(exclude={"authority", "participant"}, exclude_defaults=True)
        if self.participant is not None:
            if attrs or self.participant not in roles:
                raise ValueError("lead must name one existing participant or define its own role")
            return self.participant, roles[self.participant]
        return "lead", Participant.model_validate(attrs)


class Synthesizer(Participant):
    inputs: tuple[
        Literal[
            "goal",
            "material",
            "shared_turns",
            "responses",
            "claims",
            "verdict",
            "aggregate",
            "artifact",
        ],
        ...,
    ] = ("goal", "shared_turns", "responses")

    @model_validator(mode="after")
    def own_context(self) -> Self:
        if self.persona or self.skills or self.mcp or self.stance or not self.inputs:
            raise ValueError("use synthesizer instructions and explicit inputs")
        if self.icon is not None:
            raise ValueError("only participants have an icon")
        return self


class Exchange(Contract):
    type: Literal[
        "independent", "consultation", "panel", "discussion", "debate", "critique", "delphi"
    ]
    visibility: Literal["shared", "private"] = "private"
    max_rounds: int = Field(default=4, ge=1)
    reviser: str | None = None
    minimum: int = Field(default=3, ge=2)
    statistic: Literal["mean", "median"] = "median"
    precision: int = Field(default=2, ge=0, le=8)

    @model_validator(mode="before")
    @classmethod
    def fixed_rounds(cls, value: Any) -> Any:
        if isinstance(value, dict) and value.get("type") == "debate":
            return {"max_rounds": 3, **value}
        return value


class Output(Contract):
    type: str
    source: Literal["lead", "participants", "exchange", "synthesizer"]
    primary: bool = False
    grouping: Literal["synthesizer"] | None = None
    template: str | None = None
    fields: dict[str, Literal["string", "integer", "number", "boolean"]] = Field(
        default_factory=dict
    )

    @model_validator(mode="after")
    def valid(self) -> Self:
        if self.type not in SOURCES[self.source]:
            raise ValueError(f"{self.source} cannot produce {self.type}")
        if self.grouping and self.type != "findings":
            raise ValueError("only findings use grouping")
        if (self.type == "custom") != bool(self.fields) or len(self.fields) > 64:
            raise ValueError("only custom outputs take 1–64 fields")
        if self.template is not None and self.type not in {"custom", "document"}:
            raise ValueError("templates need a document or custom output")
        if self.fields and any(not re.fullmatch("[a-z][a-z0-9_]{0,63}", k) for k in self.fields):
            raise ValueError("invalid field identifier")
        if self.template is not None:
            t = Template(self.template)
            fields = set(self.fields) if self.fields else {"body"}
            if not t.is_valid() or set(t.get_identifiers()) != fields or len(self.template) > 65536:
                raise ValueError("template must refer to exactly the declared fields")
        return self

    def validate_value(self, value: Any) -> None:
        if self.fields:
            validate_fields(self.fields, value)
        elif self.type in {"responses", "findings", "transcript"}:
            if not isinstance(value, list):
                raise ValueError(f"{self.type} requires a list")
            for record in value:
                required = (
                    ("id", "title", "severity")
                    if self.type == "findings"
                    else ("id", "kind", "role")
                )
                if not isinstance(record, dict) or any(
                    not isinstance(record.get(key), str) or not record[key].strip()
                    for key in required
                ):
                    raise ValueError("Invalid direct output record")
                if self.type != "findings" and record.get("value") is None:
                    raise ValueError("Missing record value")
        elif self.type == "aggregate":
            validate_fields({"count": "integer", "value": "number", "statistic": "string"}, value)
            if value["count"] < 1 or value["statistic"] not in ("mean", "median"):
                raise ValueError("invalid aggregate")
        elif not isinstance(value, str) or not value.strip():
            raise ValueError(f"{self.type} requires non-empty text")


def validate_fields(fields: Mapping[str, str], values: Any) -> None:
    if not isinstance(values, dict) or fields.keys() != values.keys():
        raise ValueError(f"expected exactly the fields {sorted(fields)}")
    for name, kind in fields.items():
        v = values[name]
        if (
            (isinstance(v, float) and not math.isfinite(v))
            or not isinstance(v, KINDS[kind])
            or isinstance(v, bool) != (kind == "boolean")
        ):
            raise ValueError(f"{name} requires {kind}")


class Recipe(Contract):
    # For people choosing a recipe. Binding drops it, so it never changes a plan.
    description: str | None = Field(
        default=None, min_length=1, max_length=300, exclude_if=lambda text: text is None
    )
    participants: dict[str, Participant] = Field(min_length=1)
    exchange: Exchange
    lead: Lead | None = None
    synthesizer: Synthesizer | None = None
    outputs: dict[str, Output] = Field(min_length=1)
    parameters: dict[str, Literal["string", "integer", "number", "boolean"]] = Field(
        default_factory=dict
    )
    reuse_inputs: tuple[str, ...] = ("responses", "shared_turns", "aggregate", "verdict")
    providers: tuple[str, ...] | None = None
    require_blocked: tuple[RestrictionChannel, ...] = ()
    approval: Approval | None = None
    turn_timeout: int = Field(default=900, ge=1, le=21600)
    attempts: int = Field(default=2, ge=1)

    def model_post_init(self, context: Any) -> None:
        # Earlier v2 plans could contain an unused stance. Keep their exact
        # approved inputs readable without accepting it in a new recipe.
        if context == "saved_plan":
            return
        for name, participant in self.participants.items():
            if participant.stance is not None and not self._uses_stance(name):
                raise ValueError(f"{name}: stance is only for discussion and debate speakers")

    def _uses_stance(self, name: str) -> bool:
        return self.exchange.type in {"discussion", "debate"} and (
            self.lead is None or self.lead.participant != name
        )

    @property
    def effective_roles(self) -> dict[str, Participant]:
        """Compare roles without an icon, or an earlier v2 stance that never reached a speaker."""
        return {
            name: role.model_copy(
                update={"icon": None, "stance": role.stance if self._uses_stance(name) else None}
            )
            for name, role in self.roles.items()
        }

    @property
    def needs_responses(self) -> bool:
        return (
            "findings" not in self.kinds
            or bool(self.kinds & {"responses", "transcript"})
            or (self.synthesizer is not None and "responses" in self.synthesizer.inputs)
        )

    @property
    def primary(self) -> str:
        return next((k for k, v in self.outputs.items() if v.primary), next(iter(self.outputs)))

    @property
    def lead_id(self) -> str | None:
        return self.lead.resolve(self.participants)[0] if self.lead else None

    @property
    def conversation(self) -> bool:
        """One person asks and agents answer, with nothing else for that person to fill in.

        Findings ask the lead for a list of claims afterwards, and a synthesis asks for its text.
        """
        return (
            self.exchange.type in {"panel", "consultation"}
            and [who for who, role in self.roles.items() if role.human] == [self.lead_id]
            and not (self.synthesizer and self.synthesizer.human)
            and "findings" not in self.kinds
        )

    @property
    def roles(self) -> dict[str, Participant]:
        roles = dict(self.participants)
        if self.lead:
            key, role = self.lead.resolve(roles)
            roles[key] = role
        return roles

    def closing_turn(self, who: str) -> str | None:
        """The final contribution required before this role can extract claims."""
        if self.exchange.type not in {"discussion", "debate"}:
            return None
        if who == self.lead_id:
            return "closing-lead"
        return f"round-{self.exchange.max_rounds}-{who}"

    @property
    def kinds(self) -> set[str]:
        return {out.type for out in self.outputs.values()}

    @model_validator(mode="after")
    def consistent(self) -> Self:
        if any(not _ID.fullmatch(k) for k in [*self.participants, *self.outputs, *self.parameters]):
            raise ValueError("use lowercase names with digits, underscores or hyphens")
        if set(self.participants) & {"lead", SYNTHESIZER_ID, "all"}:
            raise ValueError("lead, all and synthesizer are reserved")
        mode = self.exchange.type
        count = len(self.roles) - int(bool(self.lead))
        if count < 1:
            raise ValueError("expected at least one participant besides the lead")
        if mode in {"independent", "delphi"} and self.lead:
            raise ValueError(f"{mode} has no lead")
        if mode in {"consultation", "panel"} and not self.lead:
            raise ValueError("explicit lead required")
        if (mode == "consultation" and count != 1) or (mode == "panel" and count < 2):
            raise ValueError("a consultation needs one other role, a panel at least two")
        if (
            mode == "debate"
            and "max_rounds" in self.exchange.model_fields_set
            and self.exchange.max_rounds != 3
        ):
            raise ValueError("debate has exactly three rounds")
        if mode == "debate" and (
            count < 2 or any(not r.stance for k, r in self.roles.items() if k != self.lead_id)
        ):
            raise ValueError("debate needs at least two declared stances")
        if mode == "critique" and (
            self.exchange.reviser not in self.participants
            or count < 2
            or self.exchange.reviser == self.lead_id
        ):
            raise ValueError("critique needs a named reviser and a critic")
        if mode == "delphi" and (
            self.exchange.visibility != "private"
            or (
                self.synthesizer
                and set(self.synthesizer.inputs) - {"aggregate", "goal", "material"}
            )
        ):
            raise ValueError("Delphi shares only approved anonymous aggregates")
        if mode == "delphi" and (
            self.exchange.minimum > count
            or self.kinds - {"aggregate", "transcript", *SOURCES["synthesizer"]}
        ):
            raise ValueError("Delphi requires enough respondents and anonymous outputs")
        if len(self.outputs) > 1 and sum(o.primary for o in self.outputs.values()) != 1:
            raise ValueError("choose exactly one primary output")
        if self.kinds & SOURCES["lead"] and not self.lead:
            raise ValueError("lead output requires lead")
        if "decision" in self.kinds and self.lead and self.lead.authority != "decide":
            raise ValueError("a moderator cannot decide")
        for kind, exchange_type in (("artifact", "critique"), ("aggregate", "delphi")):
            if kind in self.kinds and mode != exchange_type:
                raise ValueError(f"{kind} requires {exchange_type}")
        grouping = any(o.grouping for o in self.outputs.values())
        if bool(self.synthesizer) != bool(grouping or self.kinds & SOURCES["synthesizer"]):
            raise ValueError("provide a synthesizer exactly when used")
        if sum(bool(o.grouping) for o in self.outputs.values()) > 1:
            raise ValueError("group findings once")
        if grouping and mode != "independent" and self.exchange.visibility == "private":
            raise ValueError("grouping requires shareable claims")
        if self.synthesizer and grouping and "claims" not in self.synthesizer.inputs:
            raise ValueError("grouping requires claims input")
        return self


def parse(text: str) -> Recipe:
    return Recipe.model_validate(yaml.load(text, Loader=UniqueLoader))


def render(recipe: Recipe) -> str:
    data = recipe.model_dump(mode="json", exclude_defaults=True, exclude={"providers"})
    return yaml.safe_dump(data, sort_keys=False)
