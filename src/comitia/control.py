"""Starting, watching and stopping runs: shared by the command line and the page."""

from __future__ import annotations

import os
import secrets
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

from comitia import diffs, locking, records, store
from comitia import findings as fd
from comitia import plan as planning

ACTIVE = frozenset({"starting", "running"})
# A run is `starting` only until its process takes over, which takes a moment.
STARTING_SECONDS = 120.0


class ControlError(Exception):
    """A run cannot be controlled as asked."""


def spawn_background(run: store.RunFolder) -> None:
    """Execute a prepared, approved run in a process of its own."""
    # Ctrl+C in the UI or launching terminal must not cancel approved work.
    # start_new_session only isolates the worker on POSIX.
    flags = 0
    if sys.platform == "win32":
        flags = subprocess.CREATE_NEW_PROCESS_GROUP
    with (run.path / "run.log").open("ab") as log:
        subprocess.Popen(
            [sys.executable, "-m", "comitia", "execute", str(run.id)],
            cwd=run.root,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            start_new_session=sys.platform != "win32",
            creationflags=flags,
        )


LAUNCH_FAILED = (
    "Worker could not start. Check run folder permissions and process limits, then resume."
)


def launch_worker(run: store.RunFolder, spawn: Callable[[store.RunFolder], None]) -> bool:
    """Make a known launch failure resumable without discarding a queued answer."""
    starting = run.read_state()
    try:
        spawn(run)
    except OSError:
        try:
            with records.execution_lock(run):
                if (
                    starting.get("status") == "starting"
                    and not starting.get("pid")
                    and run.read_state() == starting
                ):
                    run.update_state(status="failed", reason=LAUNCH_FAILED, ended=store.now())
                    return False
        except locking.BusyError:
            pass  # A worker already owns this run.
    return True


def alive(pid: Any) -> bool:
    if not isinstance(pid, int) or pid <= 0 or pid > 0x7FFFFFFF:
        return False
    if sys.platform == "win32":
        # kill(pid, 0) can terminate a Windows process. Inspect a wait handle.
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.restype = wintypes.HANDLE
        handle = kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        if not handle:
            return ctypes.get_last_error() == 5  # access denied
        try:
            return kernel.WaitForSingleObject(wintypes.HANDLE(handle), 0) == 258  # WAIT_TIMEOUT
        finally:
            kernel.CloseHandle(wintypes.HANDLE(handle))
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
    if current == "starting" and _age(since) > STARTING_SECONDS and not alive(state.get("pid")):
        # Its process never took over: it died before it began.
        return "interrupted"
    return current


def _age(started: Any) -> float:
    try:
        return (datetime.now(tz=UTC) - datetime.fromisoformat(str(started))).total_seconds()
    except ValueError:
        return 0.0


def progress(
    folder: store.RunFolder, *, verified: planning.Plan | None = None
) -> list[dict[str, Any]]:
    """Each seat: waiting, writing, answered, stopped or failed, and for how long."""
    plan = verified if verified is not None else records.verify(folder)[0]
    if plan.format == "delphi":
        return []
    ledger = records.Ledger(folder)
    calls = {c["role"]: c for c in ledger.data["calls"].values()}
    pending = ledger.pending_request
    result = []
    for seat in plan.seats:
        latest = calls.get(seat.id, {})
        waiting = pending is not None and pending["role"] == seat.id
        started = latest.get("started")
        seconds = None
        if started and not waiting:
            end = (
                datetime.fromisoformat(latest["finished"])
                if latest.get("finished")
                else datetime.now(tz=UTC)
            )
            seconds = max(0, int((end - datetime.fromisoformat(started)).total_seconds()))
        result.append(
            {
                "participant": seat.id,
                "model": planning.seat_label(seat),
                "state": "waiting" if waiting else latest.get("state", "waiting"),
                "phase": pending["phase"] if pending and waiting else latest.get("phase"),
                "seconds": seconds,
                "failure_code": None if waiting else latest.get("failure_code"),
            }
        )
    return result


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


def run_label(run: int, material: list[str], goal: str | None) -> str:
    if material:
        return ", ".join(diffs.label(path) for path in material)
    text = " ".join((goal or "").split())
    text = "".join(c for c in text if c.isprintable())
    if len(text) > 72:
        return text[:71].rstrip() + "…"
    return text or f"Run {run}"


def turn_state(folder: store.RunFolder) -> tuple[str, str | None]:
    """A queued answer is private even after the public request disappears."""
    try:
        status = folder.read_state()["status"]
        ledger = records.Ledger(folder)
        if not ledger.path.exists():
            # Older runs without a ledger may still be inspected.
            if status in ("starting", "running", "stopped", "failed", "interrupted"):
                # Older workers could fail before the first ledger save. A verified
                # all-agent plan cannot be waiting for a private human turn.
                try:
                    approved = records.verify_plan(folder)
                except (ValueError, planning.PlanError):
                    return "restricted", None
                if approved.seats and not any(seat.tool == "human" for seat in approved.seats):
                    return "owner", None
                return "unstarted", None
            return "restricted", None
        if status not in {
            "running",
            "waiting",
            "starting",
            "stopped",
            "interrupted",
            "failed",
            "done",
            "partial",
        }:
            return "restricted", None
        request = ledger.data["pending"]
        if request is not None:
            if (
                status in ("done", "partial")
                or not isinstance(request, dict)
                or not all(
                    isinstance(request.get(k), str) and request[k]
                    for k in ("id", "role", "prompt", "phase", "key")
                )
            ):
                return "restricted", None
            if "reply" in request:
                return "queued", None
            return "actionable", request["id"]
        if status == "waiting":
            return "restricted", None
    except (store.StoreError, KeyError, TypeError, OSError, OverflowError):
        return "restricted", None
    return "owner", None


@lru_cache(maxsize=256)
def _list_state(root: Path, run_id: int, stamps: tuple[tuple[int, ...], ...]) -> str:
    # Cache only the audience, never the prompt. Writes replace the files atomically.
    audience = turn_state(store.RunFolder(root, run_id))[0]
    if audience == "restricted":
        # A transient read failure should be checked again even when stamps match.
        raise store.StoreError("Run unavailable")
    return audience


def _stamp(path: Path) -> tuple[int, ...]:
    s = path.stat()
    return s.st_dev, s.st_ino, s.st_size, s.st_ctime_ns, s.st_mtime_ns


def _capture_stamps(folder: store.RunFolder, plan: planning.Plan) -> tuple[tuple[int, ...], ...]:
    return (
        _stamp(folder.inputs),
        *(_stamp(folder.material / m.copy_name) for m in plan.material),
    )


@lru_cache(maxsize=64)
def _check_capture(
    root: Path, run: int, plan_id: str, stamps: tuple[tuple[int, ...], ...], minute: int
) -> None:
    """Cache only a successful read check, never the plan, inputs or audience."""
    folder = store.RunFolder(root, run)
    verified, _ = records.verify(folder)
    if verified.plan_id != plan_id or _capture_stamps(folder, verified) != stamps:
        raise store.StoreError("The capture changed during verification. Refresh the run.")


def poll_plan(folder: store.RunFolder) -> planning.Plan:
    """Avoid rehashing unchanged captures for every automatic progress refresh."""
    if folder.read_state().get("status") not in ACTIVE | {"waiting"}:
        return records.verify(folder)[0]
    plan = records.verify_plan(folder)
    try:
        stamps = _capture_stamps(folder, plan)
        _check_capture(folder.root, folder.id, plan.plan_id, stamps, int(time.monotonic() // 60))
    except OSError:
        # Use the normal privacy-safe diagnostic for missing material.
        return records.verify(folder)[0]
    return plan


def ledger_stamp(folder: store.RunFolder) -> list[int] | None:
    """Cache the identity of a finalized ledger. Moved or changed files need a fresh read."""
    try:
        return list(_stamp(folder.path / "records.json"))
    except OSError:
        return None


def _list_stamps(folder: store.RunFolder) -> tuple[tuple[int, ...], ...]:
    return _stamp(folder.state), _stamp(folder.path / "records.json")


def _listed_audience(folder: store.RunFolder) -> str:
    try:
        stamps = _list_stamps(folder)
        audience = _list_state(folder.root, folder.id, stamps)
        if audience == "owner" and stamps != _list_stamps(folder):
            # Do not serve an owner cache hit across a handoff.
            return "restricted"
        return audience
    except OSError:
        return turn_state(folder)[0]
    except store.StoreError:
        return "restricted"


def finished(folder: store.RunFolder) -> bool:
    """Only owners of finished runs may annotate or export findings."""
    return (
        folder.read_state().get("status") in ("done", "partial")
        and turn_state(folder)[0] == "owner"
    )


def history_audiences(rows: list[dict[str, Any]]) -> dict[int, tuple[str, str | None]]:
    """Only mutable rows containing owner details need handoff protection."""
    return {
        row["run"]: ("owner", None)
        for row in rows
        if row["status"] not in ("done", "unavailable")
        and not row["chat"]
        and (
            row["label"] != f"Run {row['run']}"
            or any(row[key] is not None for key in ("goal", "counts", "prior"))
            or row["material"]
            or row["reusable"]
        )
    }


def led_by_one_person(plan: planning.Plan) -> bool:
    """A chat: one person asks, agents answer. Nobody else's turn needs protection."""
    people = [seat.id for seat in plan.seats if seat.tool == "human"]
    return (
        plan.spec is not None
        and plan.source is None
        and plan.format in {"panel", "consultation"}
        and people == [plan.lead]
        # Findings also ask the lead for a list of claims. Only the run page has that form.
        and "findings" not in plan.spec.kinds
    )


def unanswered(calls: dict[str, Any]) -> dict[str, str]:
    """The replies that a chat's questions asked for and never got."""
    missing = {}
    for key, call in calls.items():
        value = call.get("value")
        if call["state"] != "committed" or not isinstance(value, dict) or "to" not in value:
            continue
        number = key.removeprefix("lead-")
        for who in value["to"]:
            reply = f"reply-{number}-{who}"
            if calls.get(reply, {}).get("state") != "committed":
                missing[reply] = who
    return missing


def messages_left(plan: planning.Plan, calls: dict[str, Any]) -> int:
    assert plan.spec
    asked = sum(1 for k, c in calls.items() if k.startswith("lead-") and c["state"] == "committed")
    return max(0, plan.spec.exchange.max_rounds - asked)


@lru_cache(maxsize=512)
def _is_chat(root: Path, run_id: int, stamp: tuple[int, ...]) -> bool:
    return led_by_one_person(records.verify_plan(store.RunFolder(root, run_id)))


def is_chat(folder: store.RunFolder) -> bool:
    """Decided by the approved plan, which never changes after it is verified."""
    try:
        return _is_chat(folder.root, folder.id, _stamp(folder.plan))
    except (planning.PlanError, store.StoreError, ValueError, KeyError, TypeError, OSError):
        return False


@contextmanager
def publication(root: Path, expected: dict[int, tuple[str, str | None]]) -> Iterator[None]:
    """Recheck the audiences and keep them stable through delivery."""
    with ExitStack() as gates:
        for run_id in sorted(expected):
            folder = store.RunFolder(root, run_id)
            if folder.read_state()["status"] != "done":
                gates.enter_context(locking.publication(folder.path / ".handoff"))
            if turn_state(folder) != expected[run_id]:
                raise ControlError("The active request changed. Refresh the run.")
        yield


def list_runs(root: Path) -> list[dict[str, Any]]:
    rows = []
    finished_ledgers = {}
    for run_id in store.run_ids(root):
        folder = store.RunFolder(root, run_id)
        if not folder.exists():
            continue
        try:
            plan = store.read_json(folder.plan)
            state = folder.read_state()
            recipe = plan["recipe"]
            material = [item["path"] for item in plan["material"]]
            if not isinstance(recipe, str) or not all(isinstance(path, str) for path in material):
                raise ValueError("Invalid saved run metadata")
            if not store.exportable((recipe, material, plan.get("goal"), plan.get("prior"), state)):
                raise ValueError("Unreadable saved run metadata")
            label = run_label(run_id, material, plan.get("goal"))
            status = current_status(state)
            complete = state.get("status") in {"done", "partial"}
            reusable = state.get("reusable")
            if (
                reusable is None
                and complete
                and plan.get("version") == 2
                and not plan.get("source")
            ):
                # Runs saved before the list included this flag.
                reusable = records.Ledger(folder).reusable
        except (store.StoreError, KeyError, TypeError, ValueError, AttributeError, OverflowError):
            # Keep the ID visible without offering an unreadable run for reuse.
            plan, state, status = {}, {}, "unavailable"
            recipe, material, label = "unknown", [], f"Run {run_id} unavailable"
            complete = reusable = False
        row: dict[str, Any] = {
            "run": run_id,
            "recipe": recipe,
            "material": material,
            "label": label,
            "goal": plan.get("goal"),
            "prior": plan.get("prior"),
            "status": status,
            "reusable": complete and bool(reusable),
            "started": state.get("started"),
            "ended": state.get("ended"),
            "counts": None,
            "can_recheck": complete and bool(material) and plan.get("origin") is None,
            "chat": bool(plan) and is_chat(folder),
        }
        if row["chat"] and row["goal"]:
            # A chat is known by its first words, whatever was attached to them.
            row["label"] = run_label(run_id, [], row["goal"])
        if plan and folder.findings.is_file():
            try:
                row["counts"] = counts(fd.load(folder), plan.get("prior"))
            except (fd.FindingError, store.StoreError, ValueError):
                row["counts"] = None
        if complete and state.get("finished_ledger"):
            finished_ledgers[run_id] = state["finished_ledger"]
        rows.append(row)
    # Do this after reading the entire history. An earlier run may have changed
    # audience while a later row's findings were being read.
    for row in rows:
        run_id = row["run"]
        folder = store.RunFolder(root, run_id)
        if run_id in finished_ledgers and finished_ledgers[run_id] == ledger_stamp(folder):
            continue
        audience = _listed_audience(folder)
        if row["chat"] and audience in {"actionable", "queued"}:
            continue  # The person being asked is the one who started it.
        if audience != "owner":
            if audience == "restricted":
                row["status"] = "unavailable"
            row.update(
                label=f"Run {run_id}",
                goal=None,
                material=[],
                counts=None,
                prior=None,
                reusable=False,
                can_recheck=False,
            )
    return rows


@contextmanager
def cancellation(folder: store.RunFolder, event: threading.Event) -> Iterator[str]:
    """Route a stop from any process to this execution's event only."""
    token = secrets.token_hex(16)
    marker = folder.path / f".stop-{token}"
    done = threading.Event()

    def listen() -> None:
        while not done.wait(0.1):
            if marker.exists():
                event.set()
                return

    watcher = threading.Thread(target=listen, daemon=True)
    watcher.start()
    try:
        yield token
    finally:
        done.set()
        watcher.join()
        marker.unlink(missing_ok=True)


def stop(folder: store.RunFolder) -> None:
    records.verify(folder)
    state = folder.read_state()
    pid = state.get("pid")
    if state.get("status") not in ACTIVE or not isinstance(pid, int) or not alive(pid):
        raise ControlError(f"Run {folder.id} is not running (status: {current_status(state)}).")
    token = state.get("stop_token")
    if not isinstance(token, str) or len(token) != 32 or not token.isalnum():
        raise ControlError("This execution does not support cooperative stopping.")
    (folder.path / f".stop-{token}").touch()
