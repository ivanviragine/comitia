"""Owner progress for a checked, shared exchange that publishes a transcript."""

from __future__ import annotations

from typing import Any

from comitia import contract, plan, records, store

Row = dict[str, Any]


def live_turns(folder: store.RunFolder, checked: plan.Plan) -> list[Row]:
    spec = checked.spec
    if (
        not spec
        or checked.source
        or checked.visibility != "shared"
        or checked.format not in {"panel", "consultation", "debate", "discussion"}
        or "transcript" not in spec.kinds
        or any(s.tool == "human" for s in checked.seats)
    ):
        return []
    try:
        ledger = records.Ledger(folder).data
        if ledger["pending"] is not None:
            return []
        calls = ledger["calls"]
        if not isinstance(calls, dict):
            return []
        result: list[Row] = []
        lead = spec.lead_id
        speakers = [role for role in spec.roles if role != lead]
        limit = spec.exchange.max_rounds

        def committed(key: str, role: str, phase: str, number: int) -> Any:
            call = calls.get(key)
            if not call or call["state"] != "committed":
                return None
            if call["phase"] != phase or call["role"] != role:
                raise ValueError
            value = call["value"]
            entry = dict(id=key, role=role, phase=phase, round=number)
            if phase == "dispatch":
                if set(value) == {"final"}:
                    entry["phase"] = "verdict"
                    value = value["final"]
                elif set(value) == {"question", "to"} and number <= limit:
                    targets = value["to"]
                    if (
                        not isinstance(targets, list)
                        or not targets
                        or not set(targets) <= set(speakers)
                        or len(set(targets)) != len(targets)
                    ):
                        raise ValueError
                    entry["to"] = targets
                    value = value["question"]
                else:
                    raise ValueError
            if not isinstance(value, str) or not value.strip():
                raise ValueError
            result.append({**entry, "value": value})
            return entry

        if checked.format in ("panel", "consultation"):
            if not lead:
                return []
            for n in range(limit + 1):
                question = committed(f"lead-{n}", lead, "dispatch", n + 1)
                if not question or "to" not in question:
                    break
                for role in question["to"]:
                    committed(f"reply-{n}-{role}", role, "reply", n + 1)
        else:
            for n in range(1, limit + 1):
                phase = (
                    ("opening", "rebuttal", "closing")[n - 1]
                    if checked.format == "debate"
                    else "discussion"
                )
                for role in speakers:
                    committed(f"round-{n}-{role}", role, phase, n)
            if lead:
                committed("closing-lead", lead, "verdict", limit + 1)
        return result if store.exportable(result) else []
    except (KeyError, TypeError, ValueError, OSError, store.StoreError, RecursionError):
        return []


def discussion_preset(spec: contract.Recipe) -> bool:
    return bool(
        spec.exchange.type == "discussion"
        and spec.exchange.visibility == "shared"
        and spec.exchange.max_rounds == 2
        and len(spec.roles) == 2
        and all(not role.human for role in spec.roles.values())
        and not spec.lead
        and not spec.synthesizer
        and len(spec.outputs) == 1
        and spec.kinds == {"transcript"}
    )
