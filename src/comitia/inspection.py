"""Read cited, committed values for the owner without exposing request or session data."""

from __future__ import annotations

import html
import json
from functools import cache
from typing import Any

from comitia import plan, records, store

Row = dict[str, Any]


def _rows(value: Any) -> list[Row]:
    """Keep usable rows even when a sibling entry is damaged."""
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def turns(
    folder: store.RunFolder,
    *,
    only: str | None = None,
    cited_by: store.RunFolder | None = None,
) -> dict[str, Row]:
    # A damaged historical plan or ledger makes its citations unavailable.
    # Never fall back to raw calls or prevent the current report from rendering.
    try:
        return {
            key: row
            for key, row in _visible_turns(folder, cited_by).items()
            if (only is None or key == only) and store.exportable(row)
        }
    except (plan.PlanError, store.StoreError, OSError, ValueError, RecursionError):
        return {}


def _visible_turns(
    folder: store.RunFolder, child: store.RunFolder | None
) -> dict[str, Row]:
    p, _ = records.verify(folder)
    ledger = records.Ledger(folder)
    # Follow the approved source/prior chain, including citations inherited
    # through another review. A later repair can replace the same call key.
    while child and child.id > folder.id:
        owner, inputs = records.verify(child)
        parent = owner.source or owner.prior
        if not parent or parent >= child.id:
            return {}
        if parent == folder.id:
            pinned = owner.source_digest or (inputs.prior_evidence or {}).get("digest")
            if pinned and pinned in ledger.data.get("history", {}):
                ledger.snapshot(pinned)
                archived: dict[str, Row] = ledger.data["history"][pinned].get("turns", {})
                return archived
            break
        child = store.RunFolder(folder.root, parent)
    calls = ledger.data.get("calls")
    outputs = ledger.data.get("outputs")
    if (
        not isinstance(calls, dict)
        or not isinstance(outputs, dict)
        or p.format == "delphi"
        or ledger.data.get("pending", True) is not None
        or folder.read_state().get("status") not in ("done", "partial")
    ):
        return {}
    # A citation alone does not publish a private response.
    private = p.format == "independent" or p.visibility == "private"
    visible: dict[str, Row] = {}
    published: dict[str, Any] = {}
    judgments: dict[str, dict[str, Row]] = {}
    for out in outputs.values():
        if not isinstance(out, dict):
            continue
        if out.get("type") in ("transcript", "responses"):
            for row in _rows(out.get("value")):
                key = row.get("id")
                if (
                    not isinstance(key, str)
                    or "value" not in row
                    or not isinstance(row.get("role"), str)
                ):
                    continue
                published[key] = row["value"]
                # Revision reasons are transcript rows derived from a revision call.
                # They have their own citation ID, but no separate call in the ledger.
                if row.get("kind") == "revision":
                    visible[key] = {"turn": key, "role": row["role"], "value": row["value"]}
        elif out.get("type") == "artifact" or out.get("source") == "lead":
            refs = out.get("refs")
            if isinstance(refs, list) and "value" in out:
                for key in refs:
                    if isinstance(key, str):
                        published[key] = out["value"]
        elif out.get("type") == "findings":
            # An open vote can include unused free text. Export just the
            # reason or verified evidence that actually reached this finding.
            for item in _rows(out.get("value")):
                if not isinstance(item.get("id"), str):
                    continue
                for event in _rows(item.get("objections")) + _rows([item.get("evidence")]):
                    ref = event.get("turn")
                    if not isinstance(ref, dict) or ref.get("run") != folder.id:
                        continue
                    key = ref.get("turn")
                    if isinstance(key, str):
                        judgments.setdefault(key, {})[item["id"]] = {
                            k: event[k] for k in ("text", "kind") if k in event
                        }
    for key, call in calls.items():
        if isinstance(call, dict) and call.get("phase") == "claims" and call.get("provisional"):
            call = dict(call, state="committed", value=call["provisional"])
        if (
            not isinstance(call, dict)
            or call.get("state") != "committed"
            or not isinstance(call.get("phase"), str)
            or not isinstance(call.get("role"), str)
            or "value" not in call
        ):
            continue
        value = call["value"]
        if call["phase"] == "recheck":
            if key not in judgments:
                continue
            value = judgments[key]
        elif call["phase"] == "revise" and not private:
            # Intermediate drafts are shared, too. Only the transcript can
            # expose the reason, under its own reason-vN citation above.
            if (
                not isinstance(value, dict)
                or not isinstance(value.get("text"), str)
                or not value["text"].strip()
            ):
                continue
            value = value["text"]
        elif private and call["phase"] != "claims":
            if key not in published:
                continue
            value = published[key]
            if (
                call["phase"] == "dispatch"
                and isinstance(call["value"], dict)
                and "final" in call["value"]
            ):
                value = {"final": value}
        visible[key] = {"turn": key, "role": call["role"], "value": value}
    return visible


def source_html(folder: store.RunFolder, report: Row) -> str:
    if report["status"] not in {"done", "partial"} or report["format"] == "delphi":
        return ""

    @cache
    def read(number: int) -> dict[str, Row]:
        return turns(store.RunFolder(folder.root, number), cited_by=folder)

    citations: dict[tuple[int, str, str], list[str]] = {}
    for output in report["outputs"].values():
        if output["type"] != "findings":
            continue
        for item in output.get("value") or []:
            for ref in item["turns"]:
                citation = (ref["run"], ref["turn"], ref["participant"])
                citations.setdefault(citation, []).append(item["id"])
    if not citations:
        return ""
    sections = ["<h2>Source turns</h2>"]
    for (number, key, role), ids in citations.items():
        label = f"{', '.join(dict.fromkeys(ids))} · Run {number} · {role} · {key}"
        turn = read(number).get(key)
        text = "Turn unavailable"
        if turn and turn["role"] == role:
            value = turn["value"]
            text = (
                value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=2)
            )
        sections.append(
            f"<details><summary>{html.escape(label)}</summary>"
            f"<pre>{html.escape(text)}</pre></details>"
        )
    return "".join(sections)
