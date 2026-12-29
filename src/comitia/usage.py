"""Public counters for completed work. Never project raw provider records."""

from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from crossby import api

from comitia import capacity, plan

_LOG = logging.getLogger(__name__)

_TOKEN_LABELS = {
    "input_tokens": "input",
    "output_tokens": "output",
    "cached_tokens": "cached",
    "total_tokens": "total",
}

Row = dict[str, Any]


def _summary(sessions: list[Row], incomplete: bool) -> Row:
    usage = [_metrics(s) for s in sessions]
    costs = [u["reported_cost_usd"] for u in usage if u.get("reported_cost_usd") is not None]
    steps = [u["tool_steps"] for u in usage if u.get("tool_steps") is not None]
    models = [s.get("provenance", {}).get("observed_model") for s in sessions]
    return {
        "count": None if incomplete else len(sessions),
        "recorded_count": len(sessions),
        "session_seconds": (
            None
            if incomplete or any(s.get("duration_seconds") is None for s in sessions)
            else sum(s["duration_seconds"] for s in sessions)
        ),
        "reported_cost_usd": sum(costs) if costs else None,
        "cost_reports": len(costs),
        "tool_steps": sum(steps) if steps else None,
        "step_reports": len(steps),
        "observed_models": sorted({m for m in models if m}),
    }


def summarize(p: plan.Plan, data: Row, status: str) -> Row | None:
    if p.format == "delphi" or data["pending"] is not None or status not in {"done", "partial"}:
        return None
    calls = data["calls"]
    by_role: dict[str, Row] = {}
    all_sessions = []
    incomplete = False
    for seat in p.seats:
        turns = [c for c in calls.values() if c["role"] == seat.id]
        sessions = [s for c in turns for s in c.get("sessions", [])]
        # Older ledgers have attempts but no session log. A later retry can
        # have telemetry for just the last attempt. Human turns use no session.
        missing = seat.tool != "human" and any(
            c.get("attempts", 0) > len(c.get("sessions", [])) + c.get("undispatched", 0)
            for c in turns
        )
        incomplete = incomplete or missing
        all_sessions.extend(sessions)
        claims = calls.get("claims-" + seat.id, {})
        stated = len(claims["value"]) if claims.get("state") == "committed" else None
        details = {**_summary(sessions, missing), "stated": stated}
        by_role[seat.id] = {**details, "description": _describe(details)}
    total = _summary(all_sessions, incomplete)
    tokens = _tokens(all_sessions)
    return {
        **total,
        "by_role": by_role,
        "description": _describe(total),
        "tokens_by_tool": tokens,
        "token_lines": _token_lines(tokens),
    }


def _describe(info: Row) -> str:
    count = info["count"]
    recorded = info["recorded_count"]
    seconds = info["session_seconds"]
    if count is None:
        parts = ["Session total unknown"]
        if recorded:
            parts.append(f"{recorded} recorded")
    else:
        parts = [f"{count} session" + ("" if count == 1 else "s")]
    parts.append("Time unknown" if seconds is None else f"{seconds:.1f}s")
    if info.get("stated") is not None:
        noun = "finding" if info["stated"] == 1 else "findings"
        parts.append(f"{info['stated']} {noun} stated")
    if info["observed_models"]:
        parts.append("observed " + ", ".join(info["observed_models"]))
    for name, value in [
        (
            "step_reports",
            f"{info['tool_steps']} tool step" + ("" if info["tool_steps"] == 1 else "s"),
        ),
        ("cost_reports", f"${info['reported_cost_usd'] or 0:.4f} reported"),
    ]:
        known = info[name]
        if known:
            if count is None:
                value += f" ({known}/{recorded} recorded sessions)"
            elif known != count:
                value += f" ({known}/{count} sessions)"
            if name == "cost_reports":
                value += " [Provider]"
            parts.append(value)
    return " · ".join(parts)


def _metrics(session: Row) -> Row:
    metrics: Row = session.get("usage") or {}
    # Session-scoped totals can overlap earlier invocations.
    return {} if metrics.get("scope") == "session" else metrics


def _tokens(sessions: list[Row]) -> dict[str, Row]:
    tokens: dict[str, Row] = {}
    for session in sessions:
        tool = session.get("provenance", {}).get("tool") or "unknown"
        group = tokens.setdefault(tool, {"turns": 0, "reported_turns": {}})
        group["turns"] += 1
        metrics = _metrics(session)
        for field in _TOKEN_LABELS:
            value = metrics.get(field)
            group.setdefault(field, None)
            if value is not None:
                group[field] = (group[field] or 0) + value
                group["reported_turns"][field] = group["reported_turns"].get(field, 0) + 1
    return tokens


def _token_lines(tokens: dict[str, Row]) -> list[str]:
    token_lines = []
    for tool, group in tokens.items():
        metrics = []
        for field, label in _TOKEN_LABELS.items():
            value = group.get(field)
            shown = "unavailable"
            if value is not None:
                covered = group["reported_turns"][field]
                shown = f"{value:,} ({covered}/{group['turns']} turns)"
            metrics.append(f"{label} {shown}")
        token_lines.append(f"Reported tokens · {tool} · " + ", ".join(metrics))
    return token_lines


def record(
    *,
    attempt_id: str,
    project: Path,
    working_dir: Path | None,
    tool: api.AIToolID | str,
    model: str | None,
    effort: api.EffortLevel | str | None,
    workflow: str,
    started_at: datetime,
    finished_at: datetime,
    outcome: str,
    metrics: dict[str, Any] | None,
    source: str,
    scope: Literal["invocation", "session"] = "invocation",
    before: api.CapacityPreview | None = None,
    private_workspace: bool = False,
) -> None:
    """Keep the native report and its accounting scope, including failed usage."""
    try:
        usage = None
        if metrics is not None:
            try:
                usage = api.RunUsage.model_validate(
                    {
                        **metrics,
                        "source": metrics.get("source") or source,
                        "scope": metrics.get("scope", scope),
                    }
                )
            except ValueError:
                _LOG.warning("Comitia received invalid provider usage metrics")
        attempt = api.UsageAttempt.model_validate(
            {
                "attempt_id": attempt_id,
                "app": "comitia",
                "workflow": workflow,
                "project": project.resolve(),
                "working_dir": working_dir.resolve() if working_dir is not None else None,
                "tool": tool,
                "model": model,
                "effort": effort,
                "started_at": started_at,
                "finished_at": finished_at,
                "outcome": outcome,
                "usage": usage,
            }
        )
        if (
            before is not None
            and outcome != "cancelled"
            and any(window.can_measure_account_delta for window in before.windows)
        ):
            try:
                load = capacity.Load(seat="", target=before.target, sessions=1)
                after = capacity.observations([load], estimate_runs=False)[before.target]
                charges = api.measure_capacity_charges(attempt, before, after)
                attempt = attempt.model_copy(update={"quota_charges": charges})
            except (api.UsageHistoryError, OSError, ValueError) as exc:
                _LOG.warning("Could not measure Comitia quota (%s)", type(exc).__name__)
        if private_workspace:
            # Comitia's generated launch path contains the role and turn ID.
            # Use it for quota matching only, never in shared usage history.
            attempt = attempt.model_copy(update={"working_dir": None})
        try:
            api.record_usage_attempt(attempt)
        except (api.UsageHistoryError, OSError):
            # Metadata can be retried safely, even if the first commit succeeded.
            api.record_usage_attempt(attempt)
    except (api.UsageHistoryError, OSError, ValueError) as exc:
        _LOG.warning("Could not record Comitia usage (%s)", type(exc).__name__)
