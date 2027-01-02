"""Let an installed tool take the places of tools that this computer does not have."""

from __future__ import annotations

from crossby.ai_tools import AbstractAITool
from crossby.api import AIToolID

from comitia import contract, host

# Tried in this order when a recipe names no installed tool of its own.
_USUAL = tuple(
    dict.fromkeys((AIToolID.CLAUDE, AIToolID.CODEX, AIToolID.ANTIGRAVITY_CLI, *AIToolID))
)


def name(tool: AIToolID) -> str:
    return AbstractAITool.get(tool).capabilities().display_name


def _takes_part(tool: AIToolID) -> bool:
    return AbstractAITool.get(tool).capabilities().supports_headless and host._is_installed(tool)


def choices(spec: contract.Recipe) -> dict[str, set[AIToolID]]:
    """The tools that could fill each place an agent takes."""
    roles: dict[str, contract.Participant | contract.Synthesizer] = dict(spec.roles)
    if spec.synthesizer:
        roles["synthesizer"] = spec.synthesizer
    found = {}
    for who, role in roles.items():
        options = {candidate.tool for candidate in role.capacity_candidates}
        if role.tool and (not options or role.model):
            options.add(role.tool)
        if options:
            found[who] = options
    return found


def vacant(spec: contract.Recipe) -> dict[str, set[AIToolID]]:
    """The places that no installed tool can fill, with the tools they asked for."""
    places = choices(spec)
    tools = {tool for options in places.values() for tool in options}
    installed = {tool for tool in tools if host._is_installed(tool)}
    return {who: options for who, options in places.items() if options.isdisjoint(installed)}


def suggest(spec: contract.Recipe) -> AIToolID | None:
    """An installed tool that could take the vacant places, one the recipe uses if possible."""
    used = sorted({tool for options in choices(spec).values() for tool in options})
    return next((tool for tool in (*used, *_USUAL) if _takes_part(tool)), None)


def apply(spec: contract.Recipe, tool: AIToolID) -> tuple[contract.Recipe, str | None]:
    """Give ``tool`` every vacant place. Returns the new recipe and what changed."""
    if not host._is_installed(tool):
        raise ValueError(f"{name(tool)} is not installed here, so it cannot stand in.")
    adapter = AbstractAITool.get(tool)
    caps = adapter.capabilities()
    if not caps.supports_headless:
        raise ValueError(f"{name(tool)} cannot take part in a run, so it cannot stand in.")
    places = vacant(spec)
    if not places:
        return spec, None

    def fill(role: contract.Participant | contract.Lead) -> dict[str, object]:
        # A model belongs to one tool. An effort carries over when the new tool has it.
        # Some tools ignore or refuse an effort on their default model.
        keeps = (
            caps.supports_effort
            and tool is not AIToolID.GROK
            and role.effort in caps.supported_efforts
            and bool(adapter.effort_args(role.effort))
        )
        return {
            "tool": tool, "model": None, "effort": role.effort if keeps else None,
            "capacity_candidates": (),
        }

    update: dict[str, object] = {"participants": {
        who: role.model_copy(update=fill(role)) if who in places else role
        for who, role in spec.participants.items()
    }}
    if spec.lead and spec.lead.participant is None and spec.lead_id in places:
        update["lead"] = spec.lead.model_copy(update=fill(spec.lead))
    if spec.synthesizer and "synthesizer" in places:
        update["synthesizer"] = spec.synthesizer.model_copy(update=fill(spec.synthesizer))
    notes = [
        f"{who} uses {name(tool)} instead of "
        + " or ".join(name(option) for option in sorted(options)) + "."
        for who, options in places.items()
    ]
    notes.append("With fewer different tools, their answers are less independent.")
    return spec.model_copy(update=update), " ".join(notes)
