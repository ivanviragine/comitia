"""Single durable decision point for each call, independent of report rendering."""

from __future__ import annotations

import copy
import json
import os
import threading
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from typing import Any

from comitia import locking, store, visibility
from comitia.plan import Inputs, Plan, PlanError, _hash, attempts_left, has_contribution
from comitia.settings import Approval, effective_approval


def digest(value: Any) -> str:
    return store.sha256(json.dumps(value, sort_keys=True, allow_nan=False).encode())


class HistoricalRunError(PlanError):
    """A known older format cannot be opened by this release."""


def verify_plan(run: store.RunFolder) -> Plan:
    """Verify a saved plan before following its links, without rereading material."""
    data = store.read_json(run.plan)
    if isinstance(data, dict) and data.get("version") == 1:
        raise HistoricalRunError("Unsupported run format. Historical run left untouched.")
    if not isinstance(data, dict) or data.get("version") != 2:
        raise PlanError("Unsupported run format. Historical run left untouched.")
    plan = Plan.model_validate(data, context="saved_plan")
    if (
        plan.spec is None
        or _hash(plan) != plan.plan_id
        or plan.root != str(run.root.resolve())
        or plan.refusals
    ):
        raise PlanError("Plan or captured inputs changed")
    return plan


def verify(run: store.RunFolder) -> tuple[Plan, Inputs]:
    plan = verify_plan(run)
    inputs = Inputs.model_validate(store.read_json(run.inputs))
    if store.sha256(inputs.model_dump_json(exclude_unset=True).encode()) != plan.inputs_sha:
        raise PlanError("Plan or captured inputs changed")
    for item in plan.material:
        try:
            captured = (run.material / item.copy_name).read_bytes()
        except OSError:
            # A human handoff may not disclose even the original filename.
            raise PlanError(
                "Cannot read captured material. Check its availability and permissions."
            ) from None
        if store.sha256(captured) != item.sha256:
            raise PlanError("Captured material changed")
    return plan, inputs


def saved_approval(run: store.RunFolder, plan: Plan | None = None) -> Approval:
    """Start or resume can require stricter approval than the original plan."""
    if plan is None:
        plan, _ = verify(run)
    approved = run.read_state().get("approval")
    if approved not in (None, "none", "host", "strict"):
        raise PlanError("Invalid saved approval policy")
    return effective_approval(plan.approval, approved)


@contextmanager
def execution_lock(run: store.RunFolder) -> Iterator[None]:
    """Only a valid v2 folder may be locked. Startup verifies the capture under this lock."""
    verify_plan(run)
    with locking.exclusive(run.path / ".execution", wait=False):
        yield


@contextmanager
def lease(run: store.RunFolder) -> Iterator[None]:
    with execution_lock(run):
        verify(run)
        yield


WRITER_DAMAGED = "Cannot verify the saved exchange. Restore its records before resuming."


class Ledger:
    """Read under a lease when updating. Reports are disposable views of this file."""

    def __init__(
        self,
        run: store.RunFolder,
        *,
        cancel: threading.Event | None = None,
        require_existing: bool = False,
    ):
        self.cancel = cancel
        self.run = run
        self.path = run.path / "records.json"
        if self.path.exists():
            self.data: dict[str, Any] = store.read_json(self.path)
        elif require_existing:
            # Losing the call history must never authorize a fresh schedule.
            raise PlanError("Missing records.json. Restore the run's records before continuing.")
        else:
            self.data = {"calls": {}, "outputs": {}, "pending": None, "sealed": None}
        if not isinstance(self.data, dict):
            raise store.StoreError("Invalid run ledger")
        request = self.data.get("pending")
        if isinstance(request, dict) and isinstance(request.get("prompt"), str):
            if request.pop("expires", None) == 0:
                request["obsolete"] = True
            self._restrict_saved_prompt(request)

    def _restrict_saved_prompt(self, request: dict[str, Any]) -> None:
        """Older v2 workers rendered private revision reasons into critic prompts.

        Project the stored evidence in memory before display or reply matching.
        Do not alter the exchange, regenerate unrelated fields or lose a queued reply.
        """
        header, boundary, raw = request["prompt"].rpartition(visibility.EVIDENCE_HEADER)
        owner_claims = request.get("key") == "claims-owner" and header.startswith(
            "Role owner · claims\n"
        )
        if not boundary or (not owner_claims and '"revision"' not in raw):
            return
        try:
            rows = json.loads(raw)
            if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
                raise ValueError("Invalid evidence rows")
            if not owner_claims and not any(row.get("kind") == "revision" for row in rows):
                return
            plan = verify_plan(self.run)
            assert plan.spec is not None
            if owner_claims and plan.format == "critique":
                # Correct only the earlier generated citation list. The queued
                # answer must still pass validation against genuine turn IDs.
                own = visibility.own_turns(rows, "owner")
                if not own:
                    request.update(
                        obsolete=True, prompt="No contribution to cite. Resume without a reply."
                    )
                    return
                old = ", ".join(sorted(own | {"v0"}))
                current = ", ".join(sorted(own))
                header = header.replace(f"Allowed IDs: {old}.", f"Allowed IDs: {current}.", 1)
            visible = visibility.prompt_evidence(plan.spec, request["role"], rows)
        except (PlanError, KeyError, ValueError, TypeError, RecursionError) as exc:
            raise store.StoreError("Cannot verify saved request evidence") from exc
        request["prompt"] = header + boundary + visible

    @property
    def pending_request(self) -> dict[str, Any] | None:
        """Expose an unanswered request only. Queued answers belong to the worker."""
        request: dict[str, Any] | None = self.data["pending"]
        if not request or "reply" in request:
            return None
        if request.get("key") == "synthesis":
            try:
                if not self.obsolete_writer(verify_plan(self.run)):
                    return request
            except store.StoreError:
                # Show the waiting state without displaying an unverifiable prompt.
                return dict(
                    request, instructions=None, prompt=WRITER_DAMAGED, blocked=True
                )
            return dict(
                request,
                obsolete=True,
                instructions=None,
                prompt="No synthesis is needed. Resume without a reply.",
            )
        return request

    def obsolete_writer(self, plan: Plan) -> bool:
        if plan.source is not None or (self.data.get("pending") or {}).get("key") != "synthesis":
            return False
        if not self.contributed(plan):
            return True
        assert plan.spec and plan.spec.synthesizer
        rows = self.snapshot()["records"]
        # A completed zero-finding review can still be selected as claims.
        claims = (
            self.reviewed
            and (plan.format == "independent" or plan.visibility != "private")
            and "claims" in plan.spec.synthesizer.inputs
        )
        return not claims and not visibility.synthesizer_view(plan.spec, rows)

    def save(self) -> None:
        # Serialize publication of human requests against the terminal's
        # final audience check and write. Never hold this over a provider call.
        gate = self.run.path / ".handoff"
        if self.data["pending"] is not None or not gate.exists():
            with locking.exclusive(gate, cancel=self.cancel):
                store.write_json(self.path, self.data)
        else:
            store.write_json(self.path, self.data)
        with self.path.open("r+b") as f:
            os.fsync(f.fileno())
        if os.name == "nt":
            return  # Opening a directory for fsync requires a POSIX descriptor.
        parent = os.open(self.path.parent, os.O_RDONLY)
        try:
            os.fsync(parent)
        finally:
            os.close(parent)

    def uncertain(self, plan: Plan) -> list[str]:
        """Queued human answers can be recovered locally without another dispatch."""
        return [
            key
            for key, call in self.data["calls"].items()
            if call["state"] == "started" and plan.seat(call["role"]).tool != "human"
        ]

    def reviewer_family(self, plan: Plan, who: str) -> str | None:
        """Prefer the actual claim session, including an unknown custom model."""
        sessions = self.data["calls"].get(f"claims-{who}", {}).get("sessions")
        if sessions and "route" in sessions[-1]:
            family: str | None = sessions[-1]["route"]["family"]
            return family
        return plan.seat(who).family

    def begin(
        self, key: str, role: str, phase: str, limit: int, *, attempt_id: str | None = None
    ) -> None:
        call = self.data["calls"].get(key, {})
        attempts = call.get("attempts", 0)
        if call.get("state") == "started":
            raise store.StoreError(f"{key} has an uncertain outcome. No automatic replay.")
        if call.get("state") == "committed" or attempts_left(call, limit) <= 0:
            raise store.StoreError(f"{key} cannot run again")
        # Keep observed session metadata across retries, never rejected answers.
        self.data["calls"][key] = {
            "role": role,
            "phase": phase,
            "attempts": attempts + 1,
            "retry_from": call.get("retry_from", 0),
            **({"final_only": True} if call.get("final_only") else {}),
            **{k: call[k] for k in ("provisional", "gaps", "fragment_sha") if k in call},
            "sessions": call.get("sessions", []),
            "attempt_ids": list(call.get("attempt_ids", [])) + ([attempt_id] if attempt_id else []),
            "refused_ids": list(call.get("refused_ids", [])),
            "undispatched": call.get("undispatched", 0),
            "state": "started",
            "started": store.now(),
        }
        try:
            self.save()
        except (OSError, store.StoreError):
            # No dispatch can occur until begin returns. A later failure-state
            # save must not publish a phantom attempt or consume retry budget.
            if call:
                self.data["calls"][key] = call
            else:
                del self.data["calls"][key]
            # Replacement may have succeeded before a later flush failed.
            # Restore the disk copy as well when the replaced entry is visible.
            with suppress(OSError, store.StoreError):
                if Ledger(self.run).data["calls"].get(key, {}).get("state") == "started":
                    self.save()
            raise

    def contributed(self, plan: Plan) -> bool:
        assert plan.spec
        committed = (
            key for key, call in self.data["calls"].items() if call["state"] == "committed"
        )
        if plan.source is not None:
            return any(committed)
        return has_contribution(plan.spec, committed)

    def finish(
        self, key: str, *, value: Any = None, error: str | None = None, **metadata: Any
    ) -> None:
        call = self.data["calls"][key]
        if call["state"] != "started":
            raise store.StoreError("No pending attempt")
        if not error:
            call.pop("provisional", None)
            call.pop("gaps", None)
            call.pop("fragment_sha", None)
        call.update(
            state="failed" if error else "committed",
            value=copy.deepcopy(value),
            error=error,
            finished=store.now(),
            **copy.deepcopy(metadata),
        )
        self.save()

    @property
    def retryable(self) -> set[str]:
        """A human handoff or an uncertain dispatch is a different decision from a retry."""
        if self.data["pending"] is not None:
            return set()
        return {
            key for key, call in self.data["calls"].items()
            if call["state"] == "failed" and call.get("failure_code") != "uncertain"
        }

    def reopen(self, turns: dict[str, Any]) -> None:
        """Keep the previous generation readable by children already bound to it."""
        sealed = self.data.get("sealed")
        if not sealed:
            return
        current = self.snapshot()
        # A repair may withdraw a provisional claim with notes. Never recycle its ID.
        last_id = self.data.get("last_finding", 0)
        for row in current["records"]:
            if row["kind"] == "claims":
                last_id = max(last_id, int(row["id"][1:]))
        self.data["last_finding"] = last_id
        self.data.setdefault("history", {})[sealed["digest"]] = dict(
            sealed, incomplete=self.incomplete, reviewed=self.reviewed, turns=turns
        )
        self.data["previous"] = sealed["digest"]
        self.data["sealed"] = None
        self.data["outputs"] = {}

    @property
    def incomplete(self) -> bool:
        """A previous synthesizer's failure does not invalidate the underlying exchange."""
        return any(
            key != "synthesis" and call["state"] != "committed"
            for key, call in self.data["calls"].items()
        )

    @property
    def reviewed(self) -> bool:
        return any(
            call["phase"] == "claims" and call["state"] == "committed"
            for call in self.data["calls"].values()
        )

    @property
    def reusable(self) -> bool:
        sealed = self.data["sealed"]
        # Check the same ledger snapshot that the worker will actually consume.
        return (
            self.data["pending"] is None
            and bool(sealed)
            and (
                self.reviewed
                or any(
                    row["kind"] not in {"goal", "material"} and row["id"] != "v0"
                    for row in sealed["body"]["records"]
                )
            )
        )

    def seal(self, plan: Plan, records: list[dict[str, Any]]) -> dict[str, Any]:
        body = {
            "run": self.run.id,
            "plan": plan.plan_id,
            "records": records,
            "providers": plan.providers,
            "visibility": plan.visibility,
        }
        if self.data.get("previous"):
            # A successful reviewer returning no findings can change coverage
            # without adding any rows to the sealed exchange.
            body.update(incomplete=self.incomplete, reviewed=self.reviewed)
        sealed = {"body": body, "digest": digest(body)}
        if self.data["sealed"] and self.data["sealed"] != sealed:
            # Pre-fix v2 workers used a null audience for revision reasons.
            # Accept only that exact older representation, after verifying
            # the digest. Never rewrite a seal used by a downstream plan.
            if plan.format == "critique" and plan.visibility == "private" and plan.spec:
                readers = visibility.revision_readers(plan.spec)
                legacy = [
                    dict(row, audience=None)
                    if row["kind"] == "revision" and row["audience"] == readers
                    else row
                    for row in records
                ]
                self.snapshot(digest(dict(body, records=legacy)))
                return dict(self.data["sealed"])
            raise store.StoreError("Cannot replace a sealed exchange")
        self.data["sealed"] = copy.deepcopy(sealed)
        self.save()
        return sealed

    def generation(self, expected: str | None = None) -> tuple[dict[str, Any], bool, bool]:
        sealed = self.data.get("sealed")
        earlier = expected is not None and (
            not isinstance(sealed, dict) or sealed.get("digest") != expected
        )
        if earlier:
            sealed = self.data.get("history", {}).get(expected)
        if (
            not isinstance(sealed, dict)
            or not isinstance(sealed.get("body"), dict)
            or digest(sealed["body"]) != sealed.get("digest")
            or (expected is not None and expected != sealed["digest"])
        ):
            raise store.StoreError("Missing or changed exchange")
        body = dict(copy.deepcopy(sealed["body"]))
        if earlier:
            coverage = body if "reviewed" in body else sealed
            return body, coverage["reviewed"], coverage["incomplete"]
        return body, self.reviewed, self.incomplete

    def snapshot(self, expected: str | None = None) -> dict[str, Any]:
        return self.generation(expected)[0]
