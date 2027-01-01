"""Evidence collection. A participant can cite only its own committed turns."""

from __future__ import annotations

import json
from functools import partial
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from comitia import findings as fd
from comitia import revisions, store, visibility
from comitia.contract import SYNTHESIZER_ID

if TYPE_CHECKING:
    from comitia.runner import Runner


class Claim(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    title: str = Field(min_length=1)
    severity: Literal["blocker", "advice"]
    detail: str = ""
    quote: str = ""
    turns: list[str] = Field(default_factory=list)
    same_as: str | None = None


class IncompleteError(ValueError):
    """Only validated fragments and fixed diagnostics can enter the report."""

    def __init__(self, valid: Any, errors: dict[str, str]):
        super().__init__("Incomplete answer")
        self.valid = valid
        self.errors = errors


def collect(work: Runner) -> None:
    blind = work.plan.format == "independent" and work.plan.prior is not None
    outcome, matches = (fd.Outcome(run=work.run.id), {}) if blind else revisions.recheck(work)
    prior = {f.id: f for f in outcome.findings}
    tasks = {}
    for who in work.spec.roles:
        key = f"claims-{who}"
        visible = visibility.project(work.rows, who)
        own = visibility.own_turns(visible, who)
        interactive = work.plan.format != "independent"
        if interactive and not own:
            # A pre-upgrade owner seat may have been asked for claims based
            # only on the caller's v0. It cannot contribute those claims.
            if (work.data.get("pending") or {}).get("key") == key:
                work.data["pending"] = None
                work.ledger.save()
            continue

        closing = work.spec.closing_turn(who)

        if closing and closing not in own:
            work.failures.append(key)
            continue

        # Only the original participant may link its own claims. Never expose
        # other roles' notes or allow a link to another claim from this round.
        permitted = {fid: f for fid, f in prior.items() if who in f.raised_by}

        def validate(
            text: str,
            links: frozenset[str] = frozenset(permitted),
            allowed: set[str] = own,
            need_refs: bool = interactive,
            last: str | None = closing,
        ) -> list[dict[str, Any]]:
            items = json.loads(text)
            if not isinstance(items, list):
                raise ValueError("Expected a list of claims")
            claims = []
            errors = {}
            for number, item in enumerate(items, 1):
                label = f"claim {number}"
                try:
                    claim = Claim.model_validate(item)
                except ValueError:
                    errors[label] = "invalid claim"
                    continue
                if claim.same_as is not None and claim.same_as not in links:
                    errors[label] = "unknown prior finding"
                elif last and last not in claim.turns:
                    errors[label] = "missing closing turn"
                elif set(claim.turns) - allowed or (need_refs and not claim.turns):
                    errors[label] = "invalid turn reference"
                elif not store.exportable(claim.model_dump()):
                    errors[label] = "invalid text"
                else:
                    claims.append(claim.model_dump())
            if errors:
                raise IncompleteError(claims, errors)
            return claims

        action = "Extract only your own claims." if interactive else "Review independently."
        if own:
            rule = "Cite at least one" if interactive else "Optionally cite"
            action += (
                f" {rule} of your own turn IDs in turns. Allowed IDs: {', '.join(sorted(own))}."
            )
        else:
            action += ' Use "turns": [] for every claim. You have no previous turns.'
        action += " Use quote for verbatim material evidence. Never put material IDs in turns."
        if blind:
            action += " Report all current issues, including repeats. Omit same_as until recheck."
        if permitted:
            visible.append(
                {
                    "id": "prior-findings",
                    "findings": [
                        f.model_dump(
                            mode="json",
                            include={
                                "id",
                                "title",
                                "detail",
                                "quotes",
                                "status",
                                "dismissal",
                                "notes",
                            },
                        )
                        for f in permitted.values()
                    ],
                }
            )
            action += (
                " For a repeated issue, even if reworded, include same_as with its earlier "
                "finding ID. Respect dismissals. A repeat of a dismissed issue records "
                "an objection and keeps the dismissal. Omit same_as for new issues."
            )
        if closing:
            action += f" Include your last turn {closing} in every claim."
        structured = work.plan.seat(who).tool == "antigravity-cli"
        fields = "{title, severity: blocker or advice, detail, quote, turns: [IDs]}"
        if structured:
            action += (
                f' Return one object {{"claims": [{fields}]}}.'
                ' Use {"claims": []} for no findings.'
            )
        else:
            action += f" Return JSON list {fields}. Use [] for no findings."
        tasks[who] = partial(
            work.call,
            who,
            key,
            "claims",
            action,
            visible,
            validate,
            schema={
                "type": "object",
                "properties": {"claims": {"type": "array", "items": Claim.model_json_schema()}},
                "required": ["claims"],
                "additionalProperties": False,
            }
            if structured
            else None,
        )
    # Commit every independent first view before exposing any earlier evidence.
    collected = {who: items for who, items in work.batch(tasks) if items is not None}
    if blind:
        outcome, matches = revisions.recheck(work, collected)
        prior = {f.id: f for f in outcome.findings}
    # Partial first views may be read, but cannot vote an earlier issue closed.
    for who in tasks:
        if provisional := work.data["calls"].get(f"claims-{who}", {}).get("provisional"):
            collected[who] = provisional
    refreshed: dict[str, list[fd.Finding]] = {}
    sequence = max((f.number for f in outcome.findings), default=0)
    sequence = max(sequence, work.data.get("last_finding", 0))
    retained: dict[str, list[fd.Finding]] = {}
    if previous := work.data.get("previous"):
        for row in work.ledger.snapshot(previous)["records"]:
            if row["kind"] == "claims":
                finding = fd.Finding.model_validate(row["value"])
                sequence = max(sequence, finding.number)
                if finding.first_run == work.run.id:
                    retained.setdefault(row["role"], []).append(finding)
    for who, items in collected.items():
        permitted = {fid: f for fid, f in prior.items() if who in f.raised_by}
        key = f"claims-{who}"
        partial_claims = f"claims-{who}" in work.failures
        for number, item in enumerate(items, 1):
            refs = [
                fd.TurnRef(run=work.plan.source or work.run.id, turn=k, participant=who)
                for k in item["turns"]
            ] + [fd.TurnRef(run=work.run.id, turn=key, participant=who)]
            family = work.ledger.reviewer_family(work.plan, who)
            finding = fd.Finding(
                id=f"F{sequence + 1}",
                title=item["title"],
                provisional=partial_claims,
                severity=item["severity"],
                detail=item["detail"],
                quotes=[item["quote"]] if item["quote"] else [],
                first_run=work.run.id,
                raised_by=[who],
                families=[family] if family else [],
                turns=refs,
                history=[fd.HistoryEntry(run=work.run.id, status="open", note="raised")],
            )
            link = matches.get((who, number)) if blind else item.get("same_as")
            earlier = permitted.get(link or "") or next(
                (
                    f
                    for f in permitted.values()
                    if f.title == finding.title
                    and f.detail == finding.detail
                    and f.quotes == finding.quotes
                ),
                None,
            )
            if earlier and not partial_claims:
                earlier.turns.extend(refs)
                closed = earlier.status == "dismissed" or earlier.closure is not None
                if not closed and family and family not in earlier.families:
                    earlier.families.append(family)
                if closed:
                    earlier.objections.append(
                        fd.Objection(
                            run=work.run.id,
                            participant=who,
                            text=finding.detail or finding.title,
                            turn=refs[-1],
                        )
                    )
                else:
                    earlier.status = "open"
                    earlier.evidence = None
                    refreshed.setdefault(earlier.id, []).append(finding)
                earlier.history.append(
                    fd.HistoryEntry(run=work.run.id, status=earlier.status, note="raised again")
                )
            else:
                if blind and permitted and f"judge-{who}" in work.failures:
                    finding.remarks.append(
                        f"Prior matching failed in run {work.run.id}. "
                        "Check for a repeat of an earlier or dismissed "
                        "finding before acting on this claim."
                    )
                previous_claims = retained.get(who, [])
                same = next(
                    (f for f in previous_claims if f.matches_claim(finding.model_dump())), None
                )
                if same:
                    finding.id = same.id
                    previous_claims.remove(same)
                else:
                    sequence += 1
                outcome.findings.append(finding)
    saved: dict[str, Any] = {}
    if work.data.get("sealed"):
        # A paused synthesis must see precisely the claims it approved, even
        # when a newer build knows how to add more attribution metadata.
        saved = {
            row["id"]: row["value"]
            for row in work.ledger.snapshot()["records"]
            if row["kind"] == "claims"
        }
    # Match against the unchanged prior claims first. Keep IDs and audit
    # history, but report and post the evidence from this revision.
    for fid, fresh in refreshed.items():
        earlier = prior[fid]
        if fid in saved:
            # An already sealed review must still match authenticated posting
            # and the exact wording already shown to its synthesizer.
            sealed = fd.Finding.model_validate(saved[fid])
            earlier.refreshed_in = sealed.refreshed_in
            earlier.title, earlier.detail = sealed.title, sealed.detail
            earlier.quotes, earlier.severity = sealed.quotes, sealed.severity
            continue
        earlier.refreshed_in = work.run.id
        earlier.title = fresh[0].title
        earlier.severity = "blocker" if any(f.severity == "blocker" for f in fresh) else "advice"
        details = [
            f.detail if f.title == earlier.title else f"{f.title} {f.detail}".strip() for f in fresh
        ]
        earlier.detail = "\n\n".join(dict.fromkeys(filter(None, details)))
        earlier.quotes = list(dict.fromkeys(q for f in fresh for q in f.quotes))
    store.write_json(work.run.findings, outcome.model_dump(mode="json"))
    for finding in outcome.findings:
        audience = list(finding.raised_by)
        if not interactive_private(work):
            audience.append(SYNTHESIZER_ID)
        work.rows.append(
            visibility.row(
                finding.id,
                finding.raised_by[0],
                "claims",
                saved.get(finding.id, finding.model_dump(mode="json")),
                audience=audience,
            )
        )


class Group(BaseModel):
    model_config = ConfigDict(extra="forbid")
    members: list[str] = Field(min_length=1)
    severity: Literal["blocker", "advice"]


def groups(context: list[dict[str, Any]], raw: Any) -> list[dict[str, Any]]:
    claims = {r["id"]: r["value"] for r in context if r["kind"] == "claims"}
    result = []
    for n, g in enumerate(TypeAdapter(list[Group]).validate_python(raw), start=1):
        severity = "advice"
        for member in g.members:
            item = claims.pop(member, None)
            if not item or item["id"] != member:
                raise ValueError("Unknown or duplicate claim")
            if item["severity"] == "blocker":
                severity = "blocker"
        if g.severity != severity:
            raise ValueError("Group changes severity")
        result.append({"id": f"G{n}", **g.model_dump()})
    if claims:
        raise ValueError("Missing claims")
    return result


def restore(work: Runner) -> None:
    assert work.inputs.source_findings
    outcome = fd.Outcome.model_validate(work.inputs.source_findings["outcome"])
    outcome.run = work.run.id
    visible = {
        r["id"]: r
        for r in work.rows
        if r["kind"] == "claims" and SYNTHESIZER_ID in (r["audience"] or [])
    }
    if len(visible) != len(outcome.findings) or set(visible) != {f.id for f in outcome.findings}:
        raise ValueError("Incomplete claims projection")
    for f in outcome.findings:
        if not f.matches_claim(visible[f.id]["value"]):
            raise ValueError("Findings do not match the sealed participant claims")
        # Replay the exact approved projection, including a queued human prompt.
        visible[f.id]["value"] = f.model_dump(mode="json")
    store.write_json(work.run.findings, outcome.model_dump(mode="json"))
    publish(work)
    work.ledger.save()


def carry_decisions(work: Runner) -> None:
    """Respect late author decisions in the published findings, never in approved prompts."""
    captured = work.inputs.prior_evidence or work.inputs.source_findings
    if not captured or "outcome" not in captured or not work.run.findings.is_file():
        return
    original = fd.Outcome.model_validate(captured["outcome"])
    parent = store.RunFolder(work.run.root, original.run)
    if not parent.author.is_file():
        return
    # The verified snapshot supplies the finding identities. Only consult
    # decision markers in the author log, never mutable parent findings.
    current = fd.apply_annotations(parent, original.model_copy(deep=True))
    # Keep the child's own author log separate. Report rendering applies it once.
    published = fd.Outcome.model_validate(store.read_json(work.run.findings))
    linked = {(f.id, f.first_run) for f in original.findings if f.status == "open"}
    decided = {
        (f.id, f.first_run): f.status for f in original.findings if f.dismissal or f.closure
    }
    decisions = {(f.id, f.first_run): f for f in current.findings}
    changed = False
    for finding in published.findings:
        key = finding.id, finding.first_run
        if decided.get(key) == finding.status and decisions[key].status == "open":
            # The author took the decision back while this run was working.
            finding.reopen()
            finding.history.append(fd.HistoryEntry(run=parent.id, status="open", note=fd.REOPENED))
            changed = True
            continue
        if key not in linked or finding.status != "open":
            continue
        decision = decisions[key]
        # Do not copy newly authored free text into another run.
        if decision.dismissal:
            finding.status = "dismissed"
            finding.dismissal = fd.Dismissal(
                note=f"Dismissed in run {parent.id}", at=decision.dismissal.at
            )
        elif decision.closure:
            finding.status = "resolved"
            finding.closure = fd.Note(text=f"Closed in run {parent.id}", at=decision.closure.at)
        else:
            continue
        finding.history.append(fd.HistoryEntry(run=parent.id, status=finding.status))
        changed = True
    if changed:
        store.write_json(work.run.findings, published.model_dump(mode="json"))


def interactive_private(work: Runner) -> bool:
    return work.plan.format != "independent" and work.plan.visibility == "private"


def refresh(run: store.RunFolder, outputs: dict[str, Any]) -> None:
    for item in outputs.values():
        if item["type"] == "findings":
            item["value"] = [f.model_dump(mode="json") for f in fd.load(run).findings]


def publish(work: Runner) -> None:
    if not work.run.findings.is_file():
        return
    items = [f.model_dump(mode="json") for f in fd.load(work.run).findings]
    for name, out in work.spec.outputs.items():
        if out.type == "findings":
            out.validate_value(items)
            work.data["outputs"][name] = dict(
                type="findings",
                source="participants",
                refs=[f["id"] for f in items],
                status="partial" if work.failures else "available",
                value=items,
            )
