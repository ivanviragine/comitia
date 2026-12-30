"""Project-local launch receipts and owner-only integration views."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable
from pathlib import Path

from comitia import engine, findings, locking, plan, records, store
from comitia.settings import Approval
from comitia.usage_summary import Row, summarize


class ExistingLaunchError(Exception):
    def __init__(self, run: store.RunFolder):
        self.run = run
        super().__init__(f"Launch already assigned to run {run.id}")


def binding(p: plan.Plan) -> Row:
    assert p.spec
    return {
        "integration_version": 1,
        "origin": p.origin,
        "launch_key": p.launch_key,
        "plan_id": p.plan_id,
        "root": p.root,
        "recipe_sha": p.recipe_sha,
        "material": [m.model_dump() for m in p.material],
        "declared": {name: out.type for name, out in p.spec.outputs.items()},
        "primary": p.spec.primary,
    }


def _path(root: Path, key: str) -> Path:
    if not re.fullmatch("[0-9a-f]{32}", key):
        raise plan.PlanError("Invalid launch key")
    return store.project_store(root) / "launches" / (key + ".json")


def lookup(root: Path, key: str) -> store.RunFolder:
    path = _path(root, key)
    if not path.is_file():
        raise plan.PlanError("Unknown launch. Check the run list before approving another launch.")
    saved = store.read_json(path)
    if not saved.get("run"):
        raise plan.PlanError("Launch reservation incomplete. Inspect runs before retrying.")
    folder = store.find_run(root, saved["run"])
    p, _ = records.verify(folder)
    if (
        p.launch_key != key
        or saved["plan_digest"] != records.digest(p.dump())
        or not folder.read_state().get("approved_via")
    ):
        raise plan.PlanError("Launch no longer matches the approval")
    return folder


def reserve(
    p: plan.Plan, inputs: plan.Inputs, required: Approval, decide: Callable[[], str]
) -> store.RunFolder:
    """Only the creator may dispatch. Interrupted reservations fail closed."""
    launch_key = p.launch_key
    assert launch_key
    root = Path(p.root)
    store.prepare_project_store(root)
    path = _path(root, launch_key)
    path.parent.mkdir(mode=0o700, exist_ok=True)
    lock = path.with_suffix(".lock")

    def replay() -> None:
        if path.exists():
            previous = lookup(root, launch_key)
            if not plan.matches(records.verify_plan(previous), p):
                raise plan.PlanError("Launch key already bound to another plan")
            raise ExistingLaunchError(previous)
    # Avoid repeating a preview on replay. A strict prompt must not hold the lock.
    if path.exists():
        with locking.exclusive(lock):
            replay()
    via = decide()
    with locking.exclusive(lock):
        replay()
        digest = records.digest(p.dump())
        store.write_json(path, {"plan_digest": digest})
        run = engine.prepare(root, p, inputs)
        # Publish the number first. Once approved_via is durable, lookup can
        # always find the run. A crash before approval still fails closed.
        store.write_json(path, {"plan_digest": digest, "run": run.id})
        run.update_state(approval=required, approved_via=via)
        return run


def projection(
    folder: store.RunFolder, report: Row, *, linked: bool = False, members: bool = False
) -> Row:
    p, _ = records.verify(folder)
    ledger = records.Ledger(folder)
    if ledger.data.get("pending") is not None or report["status"] == "waiting":
        return {"usage_summary_v1": {"withheld": True}}
    calls = ledger.data["calls"]
    result: Row = {}
    if linked:
        if not p.launch_key or lookup(folder.root, p.launch_key).id != folder.id:
            raise plan.PlanError("Cannot verify launch")
        result.update(binding(p))
    if p.format == "delphi":
        return {**result, "usage_summary_v1": {"withheld": True}}
    if linked:
        result["completed"] = [
            s.id
            for s in p.seats
            if any(
                c["role"] == s.id
                and c["state"] == "committed"
                and (
                    c["phase"] == "claims"
                    if "findings" in result["declared"].values() and s.role == "participant"
                    else True
                )
                for c in calls.values()
            )
        ]
        result["disagreements"] = []
        if folder.findings.is_file() and "findings" in result["declared"].values():
            result["disagreements"] = [
                d.model_dump(mode="json") for d in findings.load(folder).disagreements
            ]
    findings_rows = [
        finding
        for out in report["outputs"].values()
        if out["type"] == "findings"
        for finding in out.get("value") or []
    ]
    phases: dict[str, list[Row]] = defaultdict(list)
    retry_ids: set[str] = set()
    rows: list[Row] = []
    by_role = {}
    unknown = False
    frozen = report["status"] in {"done", "partial"}
    revision = sum(c["attempts"] for c in calls.values())
    for seat in p.seats:
        if seat.tool == "human":
            continue
        turns = [c for c in calls.values() if c["role"] == seat.id]
        items: list[Row] = []
        gap = False
        for c in turns:
            phase_start = len(items)
            sessions = c.get("sessions", [])
            items.extend(sessions)
            known = {s.get("attempt_id") for s in sessions}
            refused = set(c.get("refused_ids", []))
            for key in c.get("attempt_ids", []):
                if key not in known:
                    items.append(
                        {"attempt_id": key, "status": "refused" if key in refused else "uncertain"}
                    )
            phases[c["phase"]].extend(items[phase_start:])
            if len(c.get("attempt_ids", [])) == c["attempts"]:
                retry_ids.update(c.get("attempt_ids", [])[1:])
            else:
                gap = True
        unknown |= gap
        rows.extend(items)
        info = summarize(
            items,
            owner="comitia",
            run=folder.id,
            segment=seat.role,
            frozen=frozen,
            revision=revision,
            incomplete=gap,
        )
        info.update(
            retained=len(
                {
                    f["id"]
                    for f in findings_rows
                    if seat.id in f.get("raised_by", []) and f["status"] == "open"
                }
            ),
            resolved=len(
                {
                    f["id"]
                    for f in findings_rows
                    if seat.id in f.get("raised_by", []) and f["status"] == "resolved"
                }
            ),
            rounds=len(turns),
            retries=sum(max(0, c["attempts"] - 1) for c in turns),
            claims=sum(
                len(c["value"])
                for c in turns
                if c["phase"] == "claims" and c["state"] == "committed"
            ),
            missing=sum(c["state"] != "committed" for c in turns),
        )
        by_role[seat.id] = info
    result["usage_by_role"] = by_role
    result["usage_summary_v1"] = summarize(
        rows,
        owner="comitia",
        run=folder.id,
        segment="panel",
        frozen=frozen,
        revision=revision,
        members=members,
        incomplete=unknown,
    )

    def subset(items: list[Row]) -> Row:
        info = summarize(
            items,
            owner="comitia",
            run=folder.id,
            segment="subset",
            frozen=frozen,
            revision=revision,
            incomplete=unknown,
        )
        return {
            "returned": info["returned"],
            "uncertain": info["uncertain"],
            "basis": info["basis"],
            **info["metrics"]["reported_cost_usd"],
        }

    disagreements = None
    if folder.findings.is_file() and p.spec and "findings" in p.spec.kinds:
        disagreements = (
            len(result["disagreements"]) if linked else len(findings.load(folder).disagreements)
        )
    result["insights_v1"] = {
        "version": 1,
        "owner": "comitia",
        "run": folder.id,
        "revision": revision,
        **outcomes(
            report["outputs"],
            findings_rows,
            folder.id,
            p.prior,
            {
                fid
                for c in calls.values()
                if c["phase"] == "recheck" and c["state"] == "committed"
                for fid in c["value"]
            },
        ),
        "disagreements": disagreements,
        "missing_turns": sum(x["missing"] for x in by_role.values()),
        "claims": sum(x["claims"] for x in by_role.values()),
        "phases": {phase: subset(items) for phase, items in phases.items()},
        "retries": subset([row for row in rows if row.get("attempt_id") in retry_ids]),
        "unsuccessful": subset(
            [
                row
                for row in rows
                if row.get("status") not in {None, "refused", "uncertain", "succeeded"}
                or row.get("validation") == "invalid_output"
            ]
        ),
    }
    return result


def outcomes(
    outputs: Row, findings_rows: list[Row], run: int, prior: int | None, judged: set[str]
) -> Row:
    """Count unique findings once, even in multiple outputs and across multiple seats."""
    distinct = {f["id"]: f for f in findings_rows}
    revisited = []
    for finding in distinct.values():
        history = {entry["run"]: entry["status"] for entry in finding.get("history", [])}
        if (
            prior is not None
            and history.get(prior) == "open"
            and run in history
            and finding["id"] in judged
        ):
            revisited.append(finding["status"])
    decisions = [out for out in outputs.values() if out["type"] == "decision"]
    return {
        "decisions": sum(out.get("value") is not None for out in decisions),
        "missing_outputs": sum(out.get("value") is None for out in outputs.values()),
        "open": sum(f["status"] == "open" for f in distinct.values()),
        "new_open": sum(
            f["status"] == "open" and f.get("first_run") == run for f in distinct.values()
        ),
        "corroborated_open": sum(
            f["status"] == "open" and len(set(f.get("raised_by", []))) >= 2
            for f in distinct.values()
        ),
        "rechecked": len(revisited),
        "resolved": revisited.count("resolved"),
        "still_open": revisited.count("open"),
    }


def insight_lines(data: Row) -> list[str]:
    stats = data.get("insights_v1")
    if not stats:
        return ["Usage insights withheld"]
    lines = [
        f"{stats['decisions']} decision outputs · {stats['missing_outputs']} missing outputs · "
        f"{stats['missing_turns']} incomplete AI turns",
        f"{stats['claims']} AI claims · {stats['open']} open findings · {stats['new_open']} new · "
        f"{stats['corroborated_open']} raised by multiple seats",
        f"{stats['rechecked']} previously open revisited · {stats['resolved']} resolved · "
        f"{stats['still_open']} still open",
    ]
    if stats["disagreements"] is not None:
        lines.append(f"{stats['disagreements']} recorded disagreements")
    for phase, item in [
        *stats["phases"].items(),
        ("Retries (included)", stats["retries"]),
        ("Unsuccessful (included)", stats["unsuccessful"]),
    ]:
        usd = (
            f"${item['amount']} reported [Provider]"
            if item["amount"] is not None
            else "Cost unknown"
        )
        n = item["returned"] + item["uncertain"] if item["uncertain"] is not None else "?"
        lines.append(f"{phase} · {usd} · {item['reported']}/{n} priced")
    return lines
