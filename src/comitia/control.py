"""Starting, watching and stopping runs: shared by the command line and the page."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from comitia import findings as fd
from comitia import plan as planning
from comitia import store
from comitia.discussion.journal import EventType

ACTIVE = frozenset({"starting", "running"})
# A run is `starting` only until its process takes over, which takes a moment.
STARTING_SECONDS = 120.0


class ControlError(Exception):
    """A run cannot be controlled as asked."""


def spawn_background(run: store.RunFolder) -> None:
    """Execute a prepared, approved run in a process of its own."""
    log = (run.path / "run.log").open("ab")
    subprocess.Popen(
        [sys.executable, "-m", "comitia", "execute", str(run.id)],
        cwd=run.root,
        stdin=subprocess.DEVNULL,
        stdout=log,
        stderr=log,
        start_new_session=True,
    )


def alive(pid: Any) -> bool:
    if not isinstance(pid, int):
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def current_status(state: dict[str, Any]) -> str:
    """A run's status; a run whose process died without ending is ``interrupted``."""
    current = str(state.get("status", "unknown"))
    if current == "running" and not alive(state.get("pid")):
        return "interrupted"
    since = state.get("resumed_at") if state.get("resuming") else state.get("started")
    if current == "starting" and _age(since) > STARTING_SECONDS:
        # Its process never took over: it died before it began.
        return "interrupted"
    return current


def _age(started: Any) -> float:
    try:
        return (datetime.now(tz=UTC) - datetime.fromisoformat(str(started))).total_seconds()
    except ValueError:
        return 0.0


def progress(folder: store.RunFolder) -> list[dict[str, Any]]:
    """Each seat: waiting, writing, answered, stopped or failed, and for how long."""
    plan = planning.Plan.model_validate(store.read_json(folder.plan))
    seats: dict[str, dict[str, Any]] = {
        seat.id: {"participant": seat.id, "model": planning.seat_label(seat), "state": "waiting"}
        for seat in plan.seats
    }
    now = datetime.now(tz=UTC)
    for event in store.read_events(folder.events):
        seat = seats.get(str(event.data.get("participant")))
        if seat is None:
            continue
        if event.type is EventType.TURN_STARTED:
            seat.update(state="writing", phase=event.data.get("phase"), since=event.ts)
        elif event.type is EventType.TURN_FINISHED:
            ended = str(event.data.get("status"))
            outcome = {"succeeded": "answered", "cancelled": "stopped"}.get(ended, "failed")
            seat.update(state=outcome, error=event.data.get("error"))
            seat["seconds"] = round(event.data.get("duration_seconds") or 0)
            seat.pop("since", None)
    for seat in seats.values():
        since = seat.pop("since", None)
        if since is not None:
            seat["seconds"] = round((now - since).total_seconds())
    return list(seats.values())


def status(folder: store.RunFolder) -> dict[str, Any]:
    state = folder.read_state()
    return {
        "run": folder.id,
        "recipe": state.get("recipe"),
        "status": current_status(state),
        "reason": state.get("reason"),
        "seats": progress(folder),
    }


def counts(outcome: fd.Outcome, prior: int | None) -> dict[str, int]:
    """How many findings stand where; a first review has no resolved or new ones."""
    items = outcome.findings
    dismissed = sum(1 for item in items if item.status == "dismissed")
    if prior is None:
        return {"open": sum(1 for item in items if item.status == "open"), "dismissed": dismissed}
    return {
        "resolved": sum(1 for item in items if item.status == "resolved"),
        "open": sum(1 for item in items if item.status == "open" and not item.new),
        "dismissed": dismissed,
        "new": sum(1 for item in items if item.new and item.status == "open"),
    }


def list_runs(root: Path) -> list[dict[str, Any]]:
    rows = []
    for run_id in store.run_ids(root):
        folder = store.RunFolder(root, run_id)
        if not folder.exists():
            continue
        plan = store.read_json(folder.plan)
        state = folder.read_state()
        row: dict[str, Any] = {
            "run": run_id,
            "recipe": plan["recipe"],
            "material": [item["path"] for item in plan["material"]],
            "goal": plan.get("goal"),
            "prior": plan.get("prior"),
            "status": current_status(state),
            "started": state.get("started"),
            "ended": state.get("ended"),
            "counts": None,
        }
        if folder.findings.is_file():
            try:
                row["counts"] = counts(fd.load(folder), plan.get("prior"))
            except (fd.FindingError, store.StoreError, ValueError):
                row["counts"] = None
        rows.append(row)
    return rows


def stop(folder: store.RunFolder) -> None:
    state = folder.read_state()
    pid = state.get("pid")
    if state.get("status") != "running" or not isinstance(pid, int) or not alive(pid):
        raise ControlError(f"Run {folder.id} is not running (status: {current_status(state)}).")
    os.kill(pid, signal.SIGTERM)
