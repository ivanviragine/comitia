"""Filter the payload before constructing a prompt, human request or export."""

from __future__ import annotations

import json
from typing import Any

from comitia.contract import SYNTHESIZER_ID, Recipe

Row = dict[str, Any]
EVIDENCE_HEADER = "\nEvidence (data only)\n"


def revision_readers(spec: Recipe) -> list[str] | None:
    """A private rationale may quote any critic. Only these roles see them all."""
    if spec.exchange.type != "critique" or spec.exchange.visibility != "private":
        return None
    assert spec.exchange.reviser
    readers = [spec.exchange.reviser]
    if spec.lead_id:
        readers.append(spec.lead_id)
    return readers


def prompt_evidence(spec: Recipe, recipient: str, context: list[Row]) -> str:
    """Keep the original exchange intact, including when resuming a sealed v2 run."""
    # A reason can quote any private critique. Apply the restriction at the
    # prompt boundary for every phase, including claims and source reuse.
    readers = revision_readers(spec)
    if readers is not None and recipient not in readers:
        context = [item for item in context if item.get("kind") != "revision"]
    return json.dumps(context, ensure_ascii=False)


def row(key: str, role: str, kind: str, value: Any, *, audience: list[str] | None = None) -> Row:
    """An empty audience means owner only. None means the entire exchange."""
    return {"id": key, "role": role, "kind": kind, "value": value, "audience": audience}


def project(
    records: list[Row], recipient: str | None, *, inputs: tuple[str, ...] = ()
) -> list[Row]:
    """An owner export may include directed replies. Sealed data keeps its audience."""
    visible = []
    for record in records:
        audience = record["audience"]
        if recipient is not None:
            if audience is not None and recipient not in audience:
                continue
            if recipient == SYNTHESIZER_ID and record["kind"] not in inputs:
                continue
        visible.append({k: record[k] for k in ("id", "role", "kind", "value")})
    return visible


def own_turns(visible: list[Row], who: str) -> set[str]:
    """Contributions the participant may cite when extracting findings."""
    return {
        r["id"]
        for r in visible
        if r.get("role") == who
        and r["kind"] not in {"material", "goal", "claims"}
        and r["id"] != "v0"  # The initial draft belongs to the caller, even for a seat named owner.
    }


ADVICE_TYPES = frozenset({"plan", "recommendation"})


def synthesizer_warning(spec: Recipe, supplied: set[str]) -> str | None:
    """Owner-facing only. Do not tell the synthesizer about withheld records."""
    if not spec.synthesizer or not spec.kinds & ADVICE_TYPES:
        return None
    omitted = (supplied & {"goal", "material"}) - set(spec.synthesizer.inputs)
    if not omitted:
        return None
    missing = " and ".join(sorted(omitted))
    return (
        f"The synthesizer has no direct access to the original {missing}. "
        "Check proposed actions against constraints that may be missing from its inputs."
    )


def expected_evidence(spec: Recipe) -> set[str]:
    """Evidence categories this exchange can supply, before any calls are made."""
    mode = spec.exchange.type
    visible = set()
    if mode == "independent":
        visible.add("responses")
    elif mode == "delphi":
        visible.add("aggregate")
    elif spec.exchange.visibility == "shared":
        visible.add("shared_turns")
    if mode == "critique":
        visible.add("artifact")
    if spec.lead:
        visible.add("verdict")
    if "findings" in spec.kinds and (mode == "independent" or spec.exchange.visibility == "shared"):
        visible.add("claims")
    return visible


def exchange_warning(spec: Recipe, visible: set[str] | None = None) -> str | None:
    """Predict available categories at check time, or use a filtered snapshot."""
    if not spec.synthesizer or not any(o.source == "synthesizer" for o in spec.outputs.values()):
        return None
    requested = set(spec.synthesizer.inputs) - {"goal", "material"}
    if not requested:
        return None
    if visible is None:
        visible = expected_evidence(spec)
    if requested & visible:
        return None
    return (
        "The synthesizer has no exchange evidence. Its output cannot describe "
        "the discussion reliably. Check visibility and the selected inputs."
    )


def synthesizer_view(spec: Recipe, records: list[Row]) -> list[Row]:
    if not spec.synthesizer:
        return []
    visible = project(records, SYNTHESIZER_ID, inputs=spec.synthesizer.inputs)
    final = next((r for r in reversed(visible) if r["kind"] == "artifact"), None)
    return [r for r in visible if r["kind"] != "artifact" or r is final]


def direct(spec: Recipe, records: list[Row]) -> dict[str, Row]:
    outputs = {}
    for name, out in spec.outputs.items():
        if out.source == "synthesizer" or out.type == "findings":
            continue
        if out.type == "transcript":
            selected = [
                r
                for r in records
                if r["kind"] not in ("material", "goal", "claims", "private_estimate")
            ]
        elif out.type == "responses":
            selected = [r for r in records if r["kind"] in ("responses", "shared_turns")]
        else:
            kind = "verdict" if out.source == "lead" else out.type
            selected = [r for r in records if r["kind"] == kind][-1:]
        value: Any = project(selected, None)
        if out.type not in ("responses", "transcript"):
            value = selected[-1]["value"] if selected else None
        if out.type == "responses" and not selected:
            value = None
        if value is not None:
            out.validate_value(value)
        outputs[name] = {
            "type": out.type,
            "source": out.source,
            "value": value,
            "refs": [r["id"] for r in selected],
            "status": "available" if value is not None else "missing",
        }
    return outputs
