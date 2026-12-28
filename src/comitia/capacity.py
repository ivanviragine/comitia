"""Quota evidence for a bounded plan, separate from its approved bindings."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from itertools import product
from math import prod
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from crossby import api
from pydantic import BaseModel, Field

if TYPE_CHECKING:
    from comitia.plan import PlanSeat

MAX_CAPACITY_ALLOCATIONS = 4096
REVIEW_WORKFLOW = "comitia.review"
DISCUSSION_WORKFLOW = "comitia.discussion"


class Load(BaseModel, frozen=True):
    seat: str
    target: api.CapacityTarget | None = None
    reason: str | None = None
    sessions: int
    # A new conversation has one verifiable launch. Its remaining sends resume
    # a native session, for which Crossby does not verify the model-to-pool mapping.
    resumed: int = 0


class PoolDemand(BaseModel):
    name: str
    period: str | None
    unit: Literal["requests", "percentage_points"]
    remaining: float | None
    remaining_percent: float | None
    observed_at: datetime | None
    source: str | None
    seats: list[str]
    sessions: int
    estimated_sessions: int
    demand: float | None
    # An estimate for the continuation only if it stays on the same pool.
    continuation_demand: float | None = None
    confidence: Literal["low", "medium"] | None
    fit: Literal["fits", "exceeds", "unknown"]
    resets_at: datetime | None


class PanelCapacity(BaseModel):
    pools: list[PoolDemand] = Field(default_factory=list)
    unknown: list[str] = Field(default_factory=list)
    limiting_window: PoolDemand | None = None
    searched_allocations: int | None = None
    total_allocations: int | None = None

    @property
    def exceeded(self) -> list[PoolDemand]:
        return [pool for pool in self.pools if pool.fit == "exceeds"]


def observations(
    loads: list[Load], *, estimate_runs: bool = True
) -> dict[api.CapacityTarget, api.CapacityPreview]:
    # One batch lets Crossby give the same identity to readings of one launch scope,
    # even if it cannot identify that account across separate observations.
    targets = tuple(dict.fromkeys(load.target for load in loads if load.target is not None))
    if not targets:
        return {}
    try:
        readings = api.preview_capacity(targets, estimate_runs=estimate_runs)
    except (api.UsageHistoryError, OSError, ValueError):
        readings = [
            api.CapacityPreview(target=target, status="unknown", reason="Quota probe failed.")
            for target in targets
        ]
    return dict(zip(targets, readings, strict=True))


def eligible(reading: api.CapacityPreview | None) -> bool:
    return (
        reading is not None
        and reading.status == "available"
        and bool(reading.windows)
        and all(
            window.fit != "exceeds"
            and (
                window.reading.unlimited
                or (window.remaining_percent or 0) > 0
                or (window.remaining_requests or 0) > 0
            )
            for window in reading.windows
        )
    )


def _demand(
    rows: list[tuple[Load, api.CapacityPreview, api.CapacityWindow]],
    unit: Literal["requests", "percentage_points"],
) -> PoolDemand:
    _, reading, window = rows[0]
    remaining = window.remaining_requests if unit == "requests" else window.remaining_percent
    sessions = sum(load.sessions for load, _, _ in rows)
    measured = [(load, item.estimate) for load, _, item in rows if item.estimate is not None]
    known = sum(load.sessions - load.resumed for load, _ in measured)
    demand = sum((load.sessions - load.resumed) * item.quantity for load, item in measured)
    continuation = sum(load.resumed * item.quantity for load, item in measured)
    exceeds = (
        not window.reading.unlimited
        and remaining is not None
        and (remaining <= 0 or demand > remaining)
    )
    return PoolDemand(
        name=window.reading.name,
        period=window.reading.period,
        unit=unit,
        remaining=remaining,
        remaining_percent=window.remaining_percent,
        observed_at=reading.observed_at,
        source=reading.source,
        seats=sorted({load.seat for load, _, _ in rows}),
        sessions=sessions,
        estimated_sessions=known,
        demand=demand if known else None,
        continuation_demand=continuation if any(load.resumed for load, _ in measured) else None,
        confidence=(
            ("low" if any(item.confidence == "low" for _, item in measured) else "medium")
            if known
            else None
        ),
        fit=(
            "exceeds"
            if exceeds
            else "fits"
            if window.reading.unlimited or (known == sessions and remaining is not None)
            else "unknown"
        ),
        resets_at=window.reading.resets_at,
    )


def assess(
    loads: list[Load], readings: dict[api.CapacityTarget, api.CapacityPreview]
) -> PanelCapacity:
    groups: dict[
        tuple[str, str, Literal["requests", "percentage_points"]],
        list[tuple[Load, api.CapacityPreview, api.CapacityWindow]],
    ] = defaultdict(list)
    unknown: list[str] = []
    for load in loads:
        if load.target is None:
            unknown.append(f"{load.seat} ({load.sessions} sessions): {load.reason}")
            continue
        reading = readings[load.target]
        if reading.status != "available" or not reading.windows:
            reason = reading.reason or "Pool or current quota could not be verified."
            unknown.append(f"{load.seat} ({load.sessions} sessions): {reason}")
            continue
        if load.resumed:
            unknown.append(f"{load.seat}: pool unverified for up to {load.resumed} resumed turns.")
        if any(
            window.estimate is None and not window.reading.unlimited for window in reading.windows
        ):
            unknown.append(
                f"{load.seat} ({load.target.workflow}): estimated consumption unavailable."
            )
        for window in reading.windows:
            unit = (
                window.estimate.unit
                if window.estimate
                else ("requests" if window.reading.unit == "requests" else "percentage_points")
            )
            groups[(window.pool_key, window.window_id, unit)].append((load, reading, window))
    pools = [_demand(rows, unit) for (_, _, unit), rows in groups.items()]
    return PanelCapacity(
        pools=pools,
        unknown=list(dict.fromkeys(unknown)),
        limiting_window=max(pools, key=_pressure, default=None),
    )


def _pressure(pool: PoolDemand) -> float:
    if pool.remaining is None:
        return -1.0
    if pool.remaining <= 0:
        return float("inf")
    if pool.demand is not None:
        return pool.demand / pool.remaining
    return 1.0 - pool.remaining_percent / 100 if pool.remaining_percent is not None else -1.0


def rank(panel: PanelCapacity) -> tuple[bool, int, float]:
    limiting = panel.limiting_window
    return bool(panel.exceeded), len(panel.unknown), _pressure(limiting) if limiting else 0.0


def describe(panel: PanelCapacity) -> list[str]:
    lines: list[str] = []
    if (
        panel.searched_allocations is not None
        and panel.total_allocations is not None
        and panel.searched_allocations < panel.total_allocations
    ):
        lines.append(
            f"Compared {panel.searched_allocations} of {panel.total_allocations} allocations. "
            "Use fewer alternatives so every allocation can be compared."
        )
    for pool in panel.pools:
        kind = pool.unit.replace("_", " ")
        demand = f"{pool.demand:g} {kind}" if pool.demand is not None else "unavailable"
        left = f"{pool.remaining:g} {kind}" if pool.remaining is not None else "unavailable"
        freshness = (
            pool.observed_at.isoformat(timespec="seconds") if pool.observed_at else "unknown"
        )
        label = "Limiting window" if pool == panel.limiting_window else "Window"
        status = {"fits": "fits", "exceeds": "exceeds headroom", "unknown": "fit unknown"}[pool.fit]
        lines.append(
            f"{label} {pool.name} ({pool.period or 'period unknown'}), {', '.join(pool.seats)}. "
            f"Demand {demand} for {pool.estimated_sessions}/{pool.sessions} sessions, "
            f"{left} remaining, {status}. Confidence {pool.confidence or 'unknown'}."
        )
        if pool.continuation_demand is not None:
            total = (pool.demand or 0) + pool.continuation_demand
            risk = (
                " It would exceed current headroom."
                if pool.remaining is not None and total > pool.remaining
                else ""
            )
            lines.append(
                f"  Estimated demand reaches {total:g} {kind} if resumed turns "
                f"draw from this pool.{risk}"
            )
        lines.append(f"  {pool.source or 'Provider'} reading at {freshness}.")
    lines.extend(f"Unknown · {reason}" for reason in panel.unknown)
    return lines


def workflow(exchange: str, key: str) -> str:
    if exchange == "independent" or key.startswith(("claims-", "judge-")) or key == "synthesis":
        return REVIEW_WORKFLOW
    return DISCUSSION_WORKFLOW


def target(seat: PlanSeat, path: Path, kind: str) -> api.CapacityTarget:
    assert seat.model
    return api.CapacityTarget(
        tool=api.AIToolID(seat.tool),
        model=seat.model,
        working_dir=path,
        effort=api.EffortLevel(seat.effort) if seat.effort else None,
        workflow=kind,
    )


def check_route(seat: PlanSeat, path: Path) -> None:
    if seat.companies:
        try:
            actual = api.route(api.AIToolID(seat.tool), seat.model, project=path)
        except api.RouteError as exc:
            raise ValueError(f"{seat.id}: cannot confirm the launch route") from exc
        if set(actual.companies) != set(seat.companies) or actual.family != seat.family:
            raise ValueError(f"{seat.id}: the native launch route differs from the planned route")


class LaunchRefusedError(Exception):
    """No provider was contacted for this attempt."""


def verify_launch(seat: PlanSeat, path: Path) -> None:
    try:
        check_route(seat, path)
    except ValueError as exc:
        raise LaunchRefusedError(str(exc)) from exc


def before_launch(seat: PlanSeat, path: Path, kind: str) -> api.CapacityPreview:
    verify_launch(seat, path)
    current = target(seat, path, kind)
    probe = Load(seat=seat.id, target=current, sessions=1)
    reading = observations([probe], estimate_runs=False)[current]
    if not eligible(reading):
        raise LaunchRefusedError("Quota unavailable for the approved binding. Check again.")
    return reading


@dataclass
class Option:
    seat: PlanSeat
    path: Path | None = None
    refusals: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    loads: list[Load] = field(default_factory=list)

    def prepare(self, demand: dict[str, int]) -> None:
        if self.path and not self.refusals:
            try:
                check_route(self.seat, self.path)
            except ValueError as exc:
                self.refusals.append(str(exc))
        for kind, count in demand.items():
            # V2 issues fresh asks for every turn, including after a human pause.
            if self.refusals or not self.path or not self.seat.model:
                self.loads.append(
                    Load(
                        seat=self.seat.id,
                        sessions=count,
                        reason="No explicit model or verified launch workspace.",
                    )
                )
            else:
                self.loads.append(
                    Load(
                        seat=self.seat.id, sessions=count, target=target(self.seat, self.path, kind)
                    )
                )


def allocate(
    groups: list[list[Option]],
    required: set[str],
    demand: dict[str, dict[str, int]],
    refusals: list[str],
    *,
    pinned: bool,
) -> tuple[tuple[Option, ...], PanelCapacity]:
    """Compare complete assignments so seats on the same account compete for headroom."""
    for group in groups:
        for option in group:
            option.prepare(demand.get(option.seat.id, {}))
    readings = observations([load for group in groups for option in group for load in option.loads])
    unavailable: list[str] = []
    viable_groups = []
    for group in groups:
        who = group[0].seat.id
        viable = [
            option
            for option in group
            if not option.refusals
            and (
                who not in required
                or all(load.target and eligible(readings[load.target]) for load in option.loads)
            )
        ]
        if not viable:
            refusals.extend(dict.fromkeys(reason for o in group for reason in o.refusals))
            if who in required:
                for option in group:
                    for load in option.loads:
                        if load.target is None or eligible(readings[load.target]):
                            continue
                        reading = readings[load.target]
                        detail = reading.reason or "No verified remaining quota."
                        unavailable.append(
                            f"{who} · {option.seat.tool} · {option.seat.model} · {detail}"
                        )
                if (
                    demand.get(who)
                    and all(o.seat.folder == "own" and not o.seat.project for o in group)
                    and not any(
                        load.target and readings[load.target].windows
                        for o in group
                        for load in o.loads
                    )
                ):
                    refusals.append(
                        f"{who}: no candidate combines workspace isolation with verified quota. "
                        "For Claude Code, check the Claude.ai login and use explicit "
                        "Sonnet or Opus model IDs. "
                        "Remove capacity_candidates to use a fixed tool that enforces "
                        "isolation. Check the new plan."
                    )
                    viable_groups.append(group[:1])
                    continue
                refusals.append(
                    f"{who}: approved binding lacks verified headroom. Check again."
                    if pinned
                    else f"{who}: no candidate passed preflight with verified headroom."
                )
            viable = group[:1]
        viable_groups.append(viable)

    def evidence(options: tuple[Option, ...]) -> PanelCapacity:
        return assess([load for choice in options for load in choice.loads], readings)

    total = prod(len(group) for group in viable_groups)
    if total > MAX_CAPACITY_ALLOCATIONS:
        refusals.append(
            f"{total} allocations exceed the exact preview limit of "
            f"{MAX_CAPACITY_ALLOCATIONS}. Narrow the candidate lists and check again."
        )
        chosen = tuple(group[0] for group in viable_groups)
        searched = 0
    else:
        chosen = min(product(*viable_groups), key=lambda options: rank(evidence(options)))
        searched = total
    preview = evidence(chosen)
    preview.unknown.extend(dict.fromkeys(unavailable))
    preview.total_allocations = total
    preview.searched_allocations = searched
    if preview.exceeded:
        refusals.append(
            "The approved plan exceeds current quota. Check again."
            if pinned
            else "No allocation within the estimated headroom was found."
        )
    return chosen, preview
