"""One approval and execution boundary for the CLI, UI and embedded callers."""

from __future__ import annotations

import hmac
import json
import secrets
from collections.abc import Callable
from pathlib import Path
from typing import Any

from crossby import api

from comitia import (
    contract,
    control,
    engine,
    inspection,
    plan,
    recipe,
    records,
    runner,
    store,
    visibility,
)
from comitia.settings import Approval, effective_approval, load_settings

Approve = Callable[[Approval], str]

_PREVIEW_KEY = secrets.token_bytes(32)
_PRIVATE_REFUSAL = (
    "Preflight refused for private run. Ask the owner to check the approved "
    "inputs, access and installed tools."
)


def load(root: Path, ref: str) -> contract.Recipe:
    for path in (root / ref, root / "recipes" / f"{ref}.yml", root / "recipes" / f"{ref}.yaml"):
        if path.is_file():
            return contract.parse(path.read_text(encoding="utf-8"))
    if ref in recipe.builtins():
        return contract.parse(recipe.builtins()[ref])
    raise plan.PlanError(f"Unknown recipe {ref}")


def check(
    root: Path,
    name: str,
    spec: contract.Recipe,
    materials: list[Path],
    *,
    goal: str | None = None,
    origin: str | None = None,
    launch_key: str | None = None,
    prior: str | int | None = None,
    source: int | None = None,
    params: dict[str, Any] | None = None,
    preflight: plan.Preflight = api.preflight,
    catalog: tuple[str, str | None] | None = None,
) -> tuple[plan.Plan, plan.Inputs]:
    if params is not None and not isinstance(params, dict):
        raise plan.PlanError("Parameters must be a JSON object")
    return plan.bind(
        root,
        name,
        spec,
        materials,
        goal=goal,
        origin=origin,
        launch_key=launch_key,
        prior=prior,
        source=source,
        params=params,
        preflight=preflight,
        catalog=catalog,
    )


def present(p: plan.Plan, inputs: plan.Inputs, show: Callable[[str], None]) -> str:
    """Record the plan only when presentation succeeds."""
    if (
        p.refusals
        or p.plan_id != plan._hash(p)
        or store.sha256(inputs.model_dump_json().encode()) != p.inputs_sha
    ):
        raise plan.PlanError("Cannot present a changed or refused plan")
    shown = p.plan_id
    show(plan.render(p, inputs.instructions))
    store.record_shown(Path(p.root), shown, plan.Observations.capture(p).model_dump())
    return shown


def check_message(p: plan.Plan, message: dict[str, Any]) -> str:
    """Encode what a human lead says next, or last, as the lead's own turn would."""
    if not control.led_by_one_person(p):
        raise plan.PlanError("Only a person who leads alone can write ahead.")
    assert p.spec
    if "final" in message:
        words = message["final"]
        if not isinstance(words, str) or not words.strip() or not store.exportable(words):
            raise plan.PlanError("Write a closing note first.")
        return json.dumps({"final": words}, ensure_ascii=False)
    members = [who for who in p.spec.roles if who != p.lead]
    question, targets = message.get("question"), message.get("to")
    if not isinstance(question, str) or not question.strip() or not store.exportable(question):
        raise plan.PlanError("Write a message first.")
    if (
        not isinstance(targets, list)
        or not targets
        or any(who not in members for who in targets)
        or len(set(targets)) != len(targets)
    ):
        raise plan.PlanError("Choose who should answer.")
    return json.dumps({"question": question, "to": targets}, ensure_ascii=False)


def start(
    p: plan.Plan,
    inputs: plan.Inputs,
    shown: str,
    approve: Approve,
    *,
    message: dict[str, Any] | None = None,
) -> store.RunFolder:
    root = Path(p.root)
    opening = check_message(p, message) if message is not None else None
    if (
        p.version != 2
        or not p.spec
        or p.refusals
        or shown != p.plan_id
        or plan._hash(p) != shown
        or store.sha256(inputs.model_dump_json().encode()) != p.inputs_sha
    ):
        raise plan.PlanError("Plan changed or refused. Check again.")
    required = effective_approval(load_settings(root).approval, p.approval)

    def decide() -> str:
        via = approve(required)
        if not via:
            raise plan.PlanError("Approval required")
        if (
            plan._hash(p) != shown
            or store.sha256(inputs.model_dump_json().encode()) != p.inputs_sha
        ):
            raise plan.PlanError("Approval inputs changed")
        return via

    if p.launch_key:
        from comitia.integration import reserve

        return reserve(p, inputs, required, decide)
    via = decide()
    folder = engine.prepare(root, p, inputs)
    if opening is not None:
        # Saved before any worker starts, so a failed launch cannot lose the words.
        ledger = records.Ledger(folder)
        ledger.data["message"] = opening
        ledger.save()
    folder.update_state(approval=required, approved_via=via)
    return folder


class PreflightRefusedError(plan.PlanError):
    """An otherwise valid request failed the approved plan's recheck."""


class FreshPlanRequiredError(PreflightRefusedError):
    """Fixed recovery guidance safe for a private handoff."""

    def __init__(self) -> None:
        super().__init__("Approved inputs changed. Check a new plan.")


def _checked_plan(
    p: plan.Plan,
    inputs: plan.Inputs,
    preflight: plan.Preflight,
    *,
    approved: Approval,
    resuming: bool,
    calls: dict[str, Any] | None,
    private: bool,
) -> plan.Recheck:
    """Apply the same disclosure policy before approval and at worker startup."""
    try:
        checked = plan.recheck(
            p, inputs, preflight=preflight, approved=approved, resuming=resuming, calls=calls
        )
    except (plan.PlanError, OSError) as exc:
        if private:
            raise PreflightRefusedError(_PRIVATE_REFUSAL) from None
        if isinstance(exc, OSError):
            raise PreflightRefusedError(
                "Cannot recheck the plan. Check file access and storage, then retry."
            ) from exc
        raise PreflightRefusedError(str(exc)) from exc
    if checked.refusals:
        if private:
            if checked.requires_new_plan:
                raise FreshPlanRequiredError()
            raise PreflightRefusedError(_PRIVATE_REFUSAL)
        raise PreflightRefusedError(" ".join(checked.refusals))
    return checked


def revalidate(run: store.RunFolder, preflight: plan.Preflight = api.preflight) -> plan.Plan:
    p, inputs = records.verify(run)
    assert p.spec
    latest = effective_approval(load_settings(run.root).approval, records.saved_approval(run, p))
    state = run.read_state()
    if latest != effective_approval(state.get("approval", p.approval), None):
        raise PreflightRefusedError("Policy changed. Reapprove before continuing.")
    ledger = records.Ledger(run, require_existing=True)
    _checked_plan(
        p,
        inputs,
        preflight,
        approved=latest,
        resuming=bool(state.get("resuming")),
        calls=ledger.data["calls"],
        private=ledger.data["pending"] is not None or p.format == "delphi",
    )
    return p


def _project_calls(p: plan.Plan, ledger: records.Ledger, uncertain: str | None) -> dict[str, Any]:
    """Quota preflight and approval must use the same remaining schedule."""
    calls: dict[str, Any] = dict(ledger.data["calls"])
    assert p.spec
    retry = ledger.retryable
    for key in retry:
        call = calls[key]
        if call.get("skip") or plan.attempts_left(call, p.spec.attempts) <= 0:
            calls[key] = dict(call, skip=False, retry_from=call["attempts"])
    # Allow for dependent generation in preview and quota demand. The worker
    # checks actual visible evidence before spending another session.
    if retry - {"synthesis"}:
        affected = set()
        contributors = set()
        for key in retry:
            if key.startswith(("claims-", "judge-")):
                affected.add("claims")
            elif key.startswith("response-"):
                affected.update(("responses", "claims"))
                contributors.add(calls[key]["role"])
            elif key != "synthesis":
                contributors.add(calls[key]["role"])
                affected.update(visibility.expected_evidence(p.spec))
        refresh = set()
        if p.spec.synthesizer and affected.intersection(p.spec.synthesizer.inputs):
            refresh.add("synthesis")
        if contributors:
            # Keep the original questions and paid independent answers. A
            # closing decision must consider any newly recovered replies.
            for key, call in calls.items():
                if key == "closing-lead" or (
                    key.startswith("lead-") and "final" in (call.get("value") or {})
                ):
                    contributors.add(call["role"])
                    refresh.add(key)
                if key.startswith("judge-") and (
                    p.format != "independent" or call["role"] in contributors
                ):
                    refresh.add(key)
            refresh.update(f"claims-{who}" for who in contributors)
        for key in refresh:
            call = calls.get(key, {})
            if call.get("state") == "committed":
                calls[key] = dict(call, state="refresh", retry_from=call["attempts"])
                if key.startswith("lead-"):
                    calls[key]["final_only"] = True
    if uncertain != "skip":
        return calls
    return {**calls, **{k: dict(calls[k], skip=True) for k in ledger.uncertain(p)}}


def resume_versions(
    run: store.RunFolder,
    preflight: plan.Preflight,
    *,
    hide_roles: bool = False,
    uncertain: str | None = None,
) -> tuple[dict[str, str | None], list[str]]:
    p, inputs = records.verify(run)
    required = effective_approval(load_settings(run.root).approval, records.saved_approval(run, p))
    ledger = records.Ledger(run, require_existing=True)
    private = hide_roles or p.format == "delphi" or ledger.data["pending"] is not None
    checked = _checked_plan(
        p,
        inputs,
        preflight,
        approved=required,
        resuming=True,
        calls=_project_calls(p, ledger, uncertain),
        private=private,
    )
    versions = checked.versions
    changes = []
    if checked.quota_warning:
        changes.append(checked.quota_warning)
    if versions and p.format == "delphi":
        return versions, [*changes, "The installed tool version changed. The run can continue."]
    for who, version in versions.items():
        seat = p.seat(who)
        label = seat.tool if private else f"{who} ({seat.tool})"
        changes.append(f"{label} changed from {seat.version} to {version}")
    return versions, changes


def _resume_work(
    run: store.RunFolder,
    p: plan.Plan,
    ledger: records.Ledger,
    *,
    prior_evidence: dict[str, Any] | None,
    hidden: bool,
    uncertain: str | None = None,
) -> dict[str, Any]:
    """Use the same schedule for a dry run and a locked interactive approval."""
    assert p.spec
    calls = _project_calls(p, ledger, uncertain)
    kept, todo, missing = [], [], []
    budget = 0
    lost = ledger.uncertain(p)
    source_rows = None
    if p.source is not None:
        parent = records.Ledger(store.find_run(run.root, p.source))
        source_rows = parent.snapshot(p.source_digest)["records"]
    repeats: dict[str, int] = {}
    for key, who in plan.schedule(
        p.spec, p.seats, source_rows, p.prior, calls, prior_evidence, repeats=repeats
    ).items():
        call = calls.get(key, {})
        name = "private turn" if hidden else key
        left = plan.attempts_left(call, p.spec.attempts)
        human = p.seat(who).tool == "human"
        if call.get("state") == "committed":
            kept.append(name)
        elif call.get("skip") or (left <= 0 and not (human and call.get("state") == "started")):
            missing.append(name)
        else:
            count = repeats.get(key, 1)
            todo.append(name if count == 1 or hidden else f"{name} ({count} rounds)")
            if not human:
                budget += left * count
    choices = []
    if lost:
        if any(plan.attempts_left(calls[k], p.spec.attempts) > 0 for k in lost):
            choices.append("retry")
        choices.append("skip")
    if p.format == "delphi":
        # Even the number of placeholder rows reveals private participation.
        # Bind approval to these exact calls, without returning a guessable
        # digest of anonymous estimates. A restart requires a fresh preview.
        snapshot = records.digest([run.id, p.plan_id, ledger.data["calls"], uncertain])
        return dict(
            run=run.id,
            revision=hmac.digest(_PREVIEW_KEY, snapshot.encode(), "sha256").hex(),
            anonymous=True,
            kept=[],
            todo=[],
            missing=[],
            max_sessions=p.max_sessions,
            uncertain=choices,
        )
    return dict(
        run=run.id, kept=kept, todo=todo, missing=missing, max_sessions=budget, uncertain=choices
    )


def preview_resume(
    run: store.RunFolder, *, preflight: plan.Preflight | None = None, uncertain: str | None = None
) -> dict[str, Any]:
    """Read the ledger and repeat preflight without approval, dispatch or recovery."""
    p, inputs = records.verify(run)
    assert p.spec
    state = control.current_status(run.read_state())
    if state not in {"interrupted", "waiting", "stopped", "failed", "partial"}:
        raise plan.PlanError("Run cannot resume")
    ledger = records.Ledger(run, require_existing=True)
    hidden = p.format == "delphi" or ledger.data["pending"] is not None or state == "waiting"
    work = _resume_work(
        run, p, ledger, prior_evidence=inputs.prior_evidence, hidden=hidden, uncertain=uncertain
    )
    if uncertain is not None and uncertain not in work["uncertain"]:
        raise plan.PlanError("Use --check alone to see the available recovery choices.")
    changes: list[str] = []
    refusals: list[str] = []
    try:
        if uncertain is not None:
            _, changes = resume_versions(
                run, preflight or api.preflight, hide_roles=hidden, uncertain=uncertain
            )
        elif hidden and p.format != "delphi":
            _, changes = resume_versions(run, preflight or api.preflight, hide_roles=True)
        else:
            _, changes = resume_versions(run, preflight or api.preflight)
    except FreshPlanRequiredError as exc:
        refusals.append(str(exc))
    except plan.PlanError as exc:
        refusals.append(_PRIVATE_REFUSAL if hidden else str(exc))
    request = ledger.pending_request
    if request and request.get("blocked"):
        refusals.append(records.WRITER_DAMAGED)
    awaiting_reply = bool(request and not request.get("obsolete") and not request.get("blocked"))
    return dict(
        **work,
        awaiting_reply=awaiting_reply,
        changes=changes,
        refusals=refusals,
        resume_command=None
        if work["uncertain"] or refusals or awaiting_reply
        else f"comitia resume {run.id}",
    )


def resume(
    run: store.RunFolder,
    approve: Approve,
    *,
    role: str | None = None,
    request_id: str | None = None,
    reply: str | None = None,
    uncertain: str | None = None,
    preflight: plan.Preflight | None = None,
    show_changes: Callable[[list[str]], None] | None = None,
    show_work: Callable[[dict[str, Any]], None] | None = None,
    hide_roles: bool = False,
) -> None:
    with records.lease(run):
        p, inputs = records.verify(run)
        ledger = records.Ledger(run, require_existing=True)
        pending = ledger.data["pending"]
        if ledger.obsolete_writer(p) and reply is not None:
            raise plan.PlanError("No synthesis is needed. Resume without a reply.")
        if reply is not None and (not isinstance(reply, str) or not store.exportable(reply)):
            raise plan.PlanError("A human reply must be UTF-8 text.")
        if reply is not None and (
            not pending
            or role != pending["role"]
            or request_id != pending["id"]
            or pending.get("blocked") or pending.get("obsolete")
            or "reply" in pending
        ):
            raise plan.PlanError("Stale or mismatched human reply")
        state = control.current_status(run.read_state())
        if state not in {
            "interrupted",
            "waiting",
            "stopped",
            "failed",
            "partial",
        }:
            raise plan.PlanError("Run cannot resume")
        lost = ledger.uncertain(p)
        if lost:
            assert p.spec
            if uncertain not in ("retry", "skip"):
                raise plan.PlanError(
                    "Uncertain agent calls. Check status and choose retry or skip."
                )
            if uncertain == "retry" and all(
                plan.attempts_left(ledger.data["calls"][key], p.spec.attempts) <= 0
                for key in lost
            ):
                raise plan.PlanError("No attempts left. Use --uncertain skip.")
        elif uncertain is not None:
            raise plan.PlanError("No uncertain agent calls")
        required = effective_approval(
            load_settings(run.root).approval, records.saved_approval(run, p)
        )
        private = pending is not None or state == "waiting" or p.format == "delphi"
        hidden = private or hide_roles
        _, changes = resume_versions(
            run, preflight or api.preflight, hide_roles=hidden, uncertain=uncertain
        )
        if show_changes is not None:
            show_changes(changes)
        if show_work is not None:
            show_work(
                _resume_work(
                    run,
                    p,
                    ledger,
                    prior_evidence=inputs.prior_evidence,
                    hidden=hidden,
                    uncertain=uncertain,
                )
            )
        via = approve(required)
        if not via:
            raise plan.PlanError("Approval required")
        projected = _project_calls(p, ledger, uncertain)
        changed = projected != ledger.data["calls"]
        if changed:
            if ledger.retryable - {"synthesis"}:
                ledger.reopen(inspection.turns(run))
            ledger.data["calls"] = projected
        for key in lost:
            ledger.data["calls"][key].update(
                state="failed",
                failure_code="uncertain",
                finished=store.now(),
                skip=uncertain == "skip",
                resolved_via=via,
            )
        if reply is not None:
            pending["reply"] = reply
        if changed or lost or reply is not None:
            ledger.save()
        run.update_state(
            status="starting",
            reason=None,
            ended=None,
            pid=None,
            approved_via=via,
            approval=required,
            resumed_at=store.now(),
            resuming=True,
        )


def say(
    run: store.RunFolder,
    approve: Approve,
    message: dict[str, Any],
    *,
    preflight: plan.Preflight | None = None,
) -> list[str]:
    """Go on with a stopped chat. Answers that never came stay missing."""
    with records.lease(run):
        p, _inputs = records.verify(run)
        ledger = records.Ledger(run, require_existing=True)
        if control.current_status(run.read_state()) not in {"interrupted", "stopped", "failed"}:
            raise plan.PlanError("This chat is not stopped.")
        if ledger.data["pending"] is not None or "message" in ledger.data:
            raise plan.PlanError("An earlier message is still waiting. Resume the chat first.")
        queued = check_message(p, message)
        assert p.spec
        if "final" not in message and control.messages_left(p, ledger.data["calls"]) < 1:
            raise plan.PlanError("No messages left in this chat. Continue in a new one.")
        required = effective_approval(
            load_settings(run.root).approval, records.saved_approval(run, p)
        )
        _, changes = resume_versions(
            run, preflight or api.preflight, uncertain="skip" if ledger.uncertain(p) else None
        )
        via = approve(required)
        if not via:
            raise plan.PlanError("Approval required")
        calls = ledger.data["calls"]
        for key, who in control.unanswered(calls).items():
            call = calls.setdefault(
                key, {"role": who, "phase": "reply", "attempts": 0, "sessions": []}
            )
            if call.get("state") == "started":
                # The process died mid-call, so nobody knows whether it was answered.
                call.update(failure_code="uncertain", resolved_via=via)
            call.setdefault("failure_code", "cancelled")
            call.setdefault("finished", store.now())
            call.update(state="failed", skip=True)
        ledger.data["message"] = queued
        ledger.save()
        run.update_state(
            status="starting",
            reason=None,
            ended=None,
            pid=None,
            approved_via=via,
            approval=required,
            resumed_at=store.now(),
            resuming=True,
        )
        return changes


def _start_worker(run: store.RunFolder) -> None:
    try:
        if not run.read_state().get("approved_via"):
            raise plan.PlanError("Approval required")
        revalidate(run)
    except Exception as exc:
        if (
            run.read_state().get("status") == "starting"
            and store.read_json(run.plan).get("version") == 2
        ):
            run.update_state(status="failed", reason=str(exc), pid=None, stop_token=None)
        raise


def execute(run: store.RunFolder, **kwargs: Any) -> dict[str, Any]:
    return runner.execute(run, before_start=_start_worker, **kwargs)
