"""Round schedules over the same committed calls used for panels."""

from __future__ import annotations

import json
import math
import statistics
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, Field

from comitia import visibility

if TYPE_CHECKING:
    from comitia.runner import Runner


def close(work: Runner) -> None:
    lead = work.spec.lead_id
    if lead and work.spec.lead:
        purpose = (
            "Make a binding decision."
            if work.spec.lead.authority == "decide"
            else "Close as moderator without a binding decision."
        )
        answer = work.call(
            lead,
            "closing-lead",
            "verdict",
            purpose,
            visibility.project(work.rows, lead),
            turn_action=dict(kind="closing", authority=work.spec.lead.authority),
        )
        if answer is not None:
            work.rows.append(visibility.row("closing-lead", lead, "verdict", answer))


class Revision(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    base: str
    text: str = Field(min_length=1)
    reason: str = Field(min_length=1)
    stop: bool


def critique(work: Runner) -> None:
    reviser = work.spec.exchange.reviser
    assert reviser
    # A rationale can quote any private critique. Only the reviser and the
    # closing lead are entitled to all of them. The new draft stays shared.
    private = work.plan.visibility == "private"
    readers = [reviser]
    if work.spec.lead_id:
        readers.append(work.spec.lead_id)
    initial = next(iter(work.inputs.material.values()))
    work.rows.append(visibility.row("v0", "owner", "artifact", initial))
    for n in range(work.spec.exchange.max_rounds):
        version = f"v{n}"
        prior = work.rows.copy()
        for who in work.spec.roles:
            if who in {reviser, work.spec.lead_id}:
                continue
            key = f"critique-{n}-{who}"
            comment = work.call(
                who,
                key,
                "critique",
                f"Critique version {version}.",
                visibility.project(prior, who),
                turn_action=dict(kind="text", round=n + 1, base=version),
            )
            if comment is not None:
                work.rows.append(
                    visibility.row(
                        key,
                        who,
                        "shared_turns",
                        {"version": version, "critique": comment},
                        audience=[who, *readers] if private else None,
                    )
                )

        def parse(text: str, expected: str = version) -> dict[str, object]:
            change = Revision.model_validate_json(text)
            if change.base != expected or not change.text.strip() or not change.reason.strip():
                raise ValueError("Stale or empty revision")
            return change.model_dump()

        key = f"v{n + 1}"
        result = work.call(
            reviser,
            key,
            "revise",
            f'JSON only: {{base:"{version}",text:full draft,reason:string,stop:boolean}}.',
            visibility.project(work.rows, reviser),
            parse,
            turn_action=dict(
                kind="revision",
                fields=["base", "text", "reason", "stop"],
                base=version,
                text=next(r["value"] for r in reversed(work.rows) if r["kind"] == "artifact"),
                round=n + 1,
            ),
        )
        if result is None:
            work.data["termination"] = f"Revision failed. Retained {version}."
            return
        work.rows.append(visibility.row(key, reviser, "artifact", result["text"]))
        work.rows.append(
            visibility.row(
                f"reason-{key}",
                reviser,
                "revision",
                {"base": version, "version": key, "reason": result["reason"]},
                audience=readers if private else None,
            )
        )
        if result["stop"]:
            work.data["termination"] = f"Reviser closed at {key}"
            break
    else:
        work.data["termination"] = "Revision limit reached"
    close(work)


def estimate(text: str) -> float:
    value = json.loads(text)
    if type(value) not in (float, int) or abs(value) > 1e100 or not math.isfinite(value):
        raise ValueError("Expected a finite JSON number of magnitude <= 1e100")
    return float(value)


def delphi(work: Runner) -> None:
    rules = work.spec.exchange
    for n in range(1, rules.max_rounds + 1):
        values: list[float] = []
        for who in work.spec.roles:
            value = work.call(
                who,
                f"estimate-{n}-{who}",
                "estimate",
                f"Round {n}. Return one finite JSON number only.",
                visibility.project(work.rows, who),
                estimate,
                turn_action=dict(kind="estimate", round=n, maximum=1e100),
            )
            if value is not None:
                values.append(value)
        if len(values) < rules.minimum:
            work.data["termination"] = f"Round {n} below minimum. Feedback withheld."
            break
        statistic = statistics.median if rules.statistic == "median" else statistics.mean
        feedback = {
            "statistic": rules.statistic,
            "count": len(values),
            "value": round(statistic(values), rules.precision),
        }
        work.rows.append(visibility.row(f"aggregate-{n}", "exchange", "aggregate", feedback))
    else:
        work.data["termination"] = "Delphi round limit reached"


def discuss(work: Runner) -> None:
    lead = work.spec.lead_id
    phases = (
        ["opening", "rebuttal", "closing"]
        if work.plan.format == "debate"
        else ["discussion"] * work.spec.exchange.max_rounds
    )
    for n, phase in enumerate(phases, 1):
        prior = work.rows.copy()
        for who, role in work.spec.roles.items():
            if who == lead:
                continue
            key = f"round-{n}-{who}"
            prompt = f"Round {n}/{len(phases)}. Give your {phase} contribution."
            if role.stance:
                prompt += f" Defend this stance: {role.stance}"
            answer = work.call(
                who,
                key,
                phase,
                prompt,
                visibility.project(prior, who),
                turn_action=dict(kind="text", round=n, stance=role.stance),
            )
            if answer is not None:
                audience = (
                    None if work.plan.visibility == "shared" else [who] + ([lead] if lead else [])
                )
                work.rows.append(
                    visibility.row(key, who, "shared_turns", answer, audience=audience)
                )
    work.data["termination"] = f"Completed {len(phases)} scheduled rounds"
    close(work)
