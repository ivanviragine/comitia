"""The v2 command line."""

from __future__ import annotations

import json
import os
import re
import shlex
import signal
import sys
import threading
from collections.abc import Callable
from contextlib import nullcontext
from datetime import UTC, date, datetime, time
from pathlib import Path
from typing import Any

import typer
import yaml
from crossby import api
from crossby.api import AIToolID

from comitia import (
    __version__,
    cli,
    control,
    findings,
    integration,
    locking,
    plan,
    records,
    runner,
    service,
    standin,
    store,
)
from comitia.settings import Approval, SettingsError

app = typer.Typer(no_args_is_help=True)
app.command()(cli.ui)
app.command()(cli.setup)
app.command(hidden=True)(cli.hook)
app.command()(cli.runs)
app.command()(cli.stop)
app.command()(cli.note)
app.command()(cli.dismiss)
app.command()(cli.close)
app.command()(cli.reopen)
app.command()(cli.post)
app.add_typer(cli.recipe_app, name="recipe")


def _show_version(value: bool) -> None:
    if value:
        typer.echo(f"comitia {__version__}")
        raise typer.Exit()


@app.callback()
def root(
    version: bool = typer.Option(
        False,
        "--version",
        "-V",
        is_eager=True,
        callback=_show_version,
        help="Show the version and exit.",
    ),
) -> None:
    """Run approved human and AI recipes."""


@app.command()
def stats(
    project: Path | None = typer.Option(
        None, help="Restrict to a project or its linked worktrees."
    ),
    since: str | None = typer.Option(None, help="First included UTC day (YYYY-MM-DD)."),
    until: str | None = typer.Option(None, help="First excluded UTC day (YYYY-MM-DD)."),
    as_json: bool = cli.JSON,
) -> None:
    """Show provider prices and automatic estimates across Comitia history."""

    def boundary(day: str | None) -> datetime | None:
        return (
            datetime.combine(date.fromisoformat(day), time.min, tzinfo=UTC)
            if day is not None
            else None
        )

    try:
        data = api.usage_insights(
            app="comitia", project=project, since=boundary(since), until=boundary(until)
        )
    except (api.UsageHistoryError, OSError, ValueError) as exc:
        cli._fail(f"Cannot read Comitia history or pricing. {exc}", as_json=as_json)
    if as_json:
        cli._out(True, data, "")
        return
    if data["skipped_records"]:
        typer.echo(f"{data['skipped_records']} unreadable history records skipped.")
    if not data["groups"]:
        typer.echo("No matching Comitia attempts in Crossby history.")
        return
    labels = {
        "provider": "Provider",
        "calculated_public": "Calculated · public plan",
        "calculated_manual": "Calculated · manual fee",
        "calculated_history": "Calculated · history",
        "calculated_api": "Calculated · API equivalent",
        "calculated_manual_api": "Calculated · custom API equivalent",
    }
    for group in data["groups"]:
        typer.echo(f"{group['key']} · {group['attempts']} calls")
        coverage = group["coverage"]
        typer.echo(
            "  " + " · ".join(f"{key} {n:.1f}%" for key, n in coverage["percentages"].items())
        )
        for key, value in group["cost_sources"].items():
            typer.echo(f"  [{labels.get(key, key)}] USD {value}")
        for key, n in group["gaps"].items():
            typer.echo(f"  {n} {key.replace('_', ' ')}")
    typer.echo(
        "Estimates are separate from saved panel totals. API equivalents use standard token rates."
    )


def approve(
    command: str, as_json: bool, *, preview: Callable[[], str] | None = None
) -> service.Approve:
    def ask(policy: Approval) -> str:
        return cli._approve(
            command,
            f"Approve {command}?",
            as_json=as_json,
            approval=policy,
            preview=preview,
        )

    return ask


def resolve(
    ref: str,
    material: list[Path] | None,
    diff: str | None,
    pr: int | None,
    goal: str | None,
    prior: str | None,
    source: int | None,
    params: str,
    as_json: bool,
    origin: str | None = None,
    launch_key: str | None = None,
    stand_in: AIToolID | None = None,
) -> tuple[plan.Plan, plan.Inputs]:
    root = cli._root()
    paths = cli._material(root, material, diff, pr, as_json=as_json)
    try:
        spec = service.load(root, ref)
        if stand_in is not None:
            spec, note = standin.apply(spec, stand_in)
            if note:
                typer.echo(note, err=True)
        return service.check(
            root,
            ref,
            spec,
            paths,
            goal=goal,
            origin=origin,
            launch_key=launch_key,
            params=json.loads(params),
            prior=prior,
            source=source,
        )
    except (ValueError, plan.PlanError, yaml.YAMLError, store.StoreError) as exc:
        cli._fail(str(exc), as_json=as_json)


def _windows_word(value: str, *, ascii_only: bool = False) -> str:
    # cmd and PowerShell disagree on quotes and variable expansion. Keep
    # ordinary text visible and escape other UTF-8 bytes as _HH, including _.
    return "".join(
        c
        if c in ".-+" or (c.isalnum() and (not ascii_only or c.isascii()))
        else "".join(f"_{b:02x}" for b in c.encode())
        for c in value
    )


def _unescape_word(value: str) -> str:
    return re.sub(rb"_([0-9a-f]{2})", lambda m: bytes([int(m[1], 16)]), value.encode()).decode()


def _run_argv(cmd: list[str]) -> list[str]:
    # Shell quoting preserves terminal controls. Reuse the reversible encoding
    # when printing them literally would change the approval screen.
    if sys.platform != "win32":
        if all(word.isprintable() for word in cmd):
            return cmd
        # POSIX shells quote spaces and punctuation directly. Escape only
        # control characters and the decoder's own escape marker.
        encoded = [
            "".join(c if c != "_" and c.isprintable() else _windows_word(c) for c in word)
            for word in cmd
        ]
        return [*encoded, "--windows-args"]
    if all(re.fullmatch(r"[a-zA-Z0-9_.+-]+", word) for word in cmd):
        return cmd
    return [*map(_windows_word, cmd), "--windows-args"]


def _stand_in_hint(recipe: str) -> str:
    """Say how to run a refused recipe with a tool this computer has."""
    spec = service.load(cli._root(), recipe)
    other = standin.suggest(spec) if standin.vacant(spec) else None
    if other is None:
        return ""
    return f"\nTo let {standin.name(other)} take the missing places, add --stand-in {other.value}"


@app.command()
def check(
    recipe: str,
    material: list[Path] | None = cli.MATERIAL,
    diff: str | None = cli.DIFF,
    pr: int | None = cli.PR,
    goal: str | None = cli.GOAL,
    prior: str | None = cli.PRIOR,
    source: int | None = None,
    params: str = "{}",
    as_json: bool = cli.JSON,
    origin: str | None = None,
    launch_key: str | None = None,
    stand_in: AIToolID | None = cli.STAND_IN,
) -> None:
    """Resolve and show the exact work and access requested."""
    p, i = resolve(
        recipe, material, diff, pr, goal, prior, source, params, as_json, origin, launch_key,
        stand_in,
    )
    text = plan.render(p, i.instructions)
    if p.refusals:
        cli._out(as_json, p.preview(), text + _stand_in_hint(recipe))
        raise typer.Exit(cli.EXIT_REFUSED)
    cmd = ["comitia", "run", recipe]
    if stand_in is not None:
        cmd += ["--stand-in", stand_in.value]
    for item in p.material:
        cmd += ["--material", item.path]
    cmd += ["--plan", p.plan_id]
    if params != "{}":
        cmd += ["--params", params]
    if p.prior is not None:
        cmd += ["--prior", str(p.prior)]
    if source is not None:
        cmd += ["--source", str(source)]
    if p.goal:
        cmd += ["--goal", p.goal]
    if p.launch_key and p.origin:
        cmd += ["--origin", p.origin, "--launch-key", p.launch_key]
    argv = _run_argv(cmd)
    command = " ".join(argv) if sys.platform == "win32" else shlex.join(argv)
    command_warning = None
    if sys.platform == "linux":
        # Linux limits each exec argument (including the NUL) to 32 pages.
        limit = 32 * os.sysconf("SC_PAGESIZE")
        if any(len(os.fsencode(word)) >= limit for word in argv):
            reason = "Run argument too long for Linux. Shorten the inputs or use comitia ui."
            cli._out(as_json, {**p.preview(), "refusals": [reason]}, f"{text}\n! {reason}")
            raise typer.Exit(cli.EXIT_REFUSED)
    if sys.platform == "win32":
        length = len(command.encode("utf-16-le")) // 2
        if length > 32766:
            reason = "Run command too long for Windows. Shorten the inputs or use comitia ui."
            cli._out(as_json, {**p.preview(), "refusals": [reason]}, f"{text}\n! {reason}")
            raise typer.Exit(cli.EXIT_REFUSED)
        if length > 8191:
            command_warning = "This command exceeds the Command Prompt limit. Run it in PowerShell."

    def show(description: str) -> None:
        cli._out(
            as_json,
            {
                **p.preview(),
                **(integration.binding(p) if p.launch_key else {}),
                "run_command": command,
                **({"command_warning": command_warning} if command_warning else {}),
                "host_warning": None,
            },
            description
            + ("\n! " + command_warning if command_warning else "")
            + "\nTo run exactly this plan\n"
            + command,
        )

    service.present(p, i, show)


@app.command()
def consult(
    recipe: str,
    goal: str | None = cli.GOAL,
    material: list[Path] | None = cli.MATERIAL,
    as_json: bool = cli.JSON,
    stand_in: AIToolID | None = cli.STAND_IN,
) -> None:
    """Check a consultation or panel. Execute with the printed run command."""
    if service.load(cli._root(), recipe).exchange.type not in {"consultation", "panel"}:
        raise plan.PlanError("Expected a panel or consultation recipe")
    check(recipe, material, None, None, goal, None, None, "{}", as_json, stand_in=stand_in)


def launch(
    folder: store.RunFolder, background: bool, as_json: bool, *, worker: bool = False
) -> None:
    if background:
        if not control.launch_worker(folder, control.spawn_background):
            cli._fail(f"Run {folder.id}. {control.LAUNCH_FAILED}", as_json=as_json)
        cli._out(as_json, {"run": folder.id}, f"Started run {folder.id}")
        return
    cancel = threading.Event()

    def stop(*args: Any) -> None:
        cancel.set()

    previous = {sig: signal.signal(sig, stop) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        state = service.execute(folder, cancel=cancel)
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
    # A worker's streams are appended to run.log across human handoffs.
    if not worker:
        _show_report(folder, as_json)
    # Keep partial diagnostics and session accounting. A valid empty review
    # commits a claims call, unlike an exchange where every attempt failed.
    empty = state["status"] == "partial" and not records.Ledger(folder).contributed(
        records.verify_plan(folder)
    )
    if empty or state["status"] in {"failed", "stopped"}:
        raise typer.Exit(1)


@app.command()
def run(
    recipe: str,
    plan_id: str | None = typer.Option(None, "--plan", help="Run this exact checked plan."),
    material: list[Path] | None = cli.MATERIAL,
    diff: str | None = cli.DIFF,
    pr: int | None = cli.PR,
    goal: str | None = cli.GOAL,
    prior: str | None = cli.PRIOR,
    source: int | None = None,
    params: str = "{}",
    background: bool = False,
    as_json: bool = cli.JSON,
    origin: str | None = None,
    launch_key: str | None = None,
    stand_in: AIToolID | None = cli.STAND_IN,
    windows_args: bool = typer.Option(False, "--windows-args", hidden=True),
) -> None:
    """Run a recipe directly. Use --plan to match an earlier check."""
    if windows_args:
        # Decode values only, never options. Rebind and verify the same
        # displayed plan before asking for approval, as for literal inputs.
        try:
            recipe = _unescape_word(recipe)
            material = [Path(_unescape_word(str(item))) for item in material or []]
            params = _unescape_word(params)
            goal = _unescape_word(goal) if goal else goal
            origin = _unescape_word(origin) if origin else origin
            launch_key = _unescape_word(launch_key) if launch_key else launch_key
        except UnicodeError:
            cli._fail("Invalid Windows arguments. Repeat comitia check.", as_json=as_json)
    p, i = resolve(
        recipe, material, diff, pr, goal, prior, source, params, as_json, origin, launch_key,
        stand_in,
    )
    if p.refusals:
        text = plan.render(p, i.instructions) + _stand_in_hint(recipe)
        cli._fail(text, code=cli.EXIT_REFUSED, as_json=as_json)
    checked = plan.checked_plan(p, plan_id) if plan_id is not None else p
    if checked is None:
        cli._fail(
            "The plan changed since it was shown. Repeat comitia check.",
            code=cli.EXIT_NOT_APPROVED,
            as_json=as_json,
        )
    try:

        def preview() -> str:
            text = plan.render(p, i.instructions)
            if checked is not p:
                text += f"\nObservations changed since {checked.plan_id}."
            return text

        def ask(policy: Approval) -> str:
            if not as_json and policy == "none":
                typer.echo(preview())
            return approve("run", as_json, preview=preview)(policy)

        folder = service.start(checked, i, checked.plan_id, ask)
    except integration.ExistingLaunchError as previous:
        _show_report(previous.run, as_json)
        return
    launch(folder, background, as_json)


@app.command(hidden=True)
def execute(reference: str) -> None:
    launch(store.find_run(cli._root(), reference), False, False, worker=True)


def _work_lines(data: dict[str, Any]) -> list[str]:
    if data.get("anonymous"):
        return [
            f"Resume run {data['run']}",
            "Delphi progress stays private.",
            f"Original session limit: {data['max_sessions']}",
        ]
    lines = [
        f"Resume run {data['run']}",
        "Keeps     " + (", ".join(data["kept"]) or "nothing"),
        "May run   " + (", ".join(data["todo"]) or "nothing"),
        f"Sessions: at most {data['max_sessions']} more",
    ]
    if data["missing"]:
        lines.append("Missing   " + ", ".join(data["missing"]))
    return lines


@app.command()
def resume(
    reference: str,
    check_only: bool = typer.Option(
        False, "--check", help="Preview retained work and remaining sessions without resuming."
    ),
    role: str | None = None,
    request_id: str | None = None,
    reply: str | None = None,
    uncertain: str | None = typer.Option(
        None, help="Choose retry or skip for interrupted agent calls."
    ),
    background: bool = False,
    as_json: bool = cli.JSON,
) -> None:
    """Continue a saved run or preview remaining work with --check."""
    folder = store.find_run(cli._root(), reference)
    if check_only:
        if background or any(arg is not None for arg in (role, request_id, reply)):
            cli._fail(
                "Use --check alone or with --uncertain retry|skip and optional --json.",
                as_json=as_json,
            )
        audience = control.turn_state(folder)
        stamp = control.ledger_stamp(folder)
        try:
            data = service.preview_resume(folder, uncertain=uncertain)
        except plan.PlanError as exc:
            cli._fail(str(exc), as_json=as_json)
        lines = _work_lines(data)
        if uncertain:
            lines.append(f"Previewing --uncertain {uncertain}.")
        elif data["uncertain"]:
            lines.append(
                "Uncertain calls. Choose --uncertain "
                + " or ".join(data["uncertain"])
                + ". Retrying could duplicate work."
            )
        lines.extend(data["changes"] + data["refusals"])
        if data["awaiting_reply"]:
            lines.append("Use comitia status. Answer with --role, --request-id and --reply.")
        if data["resume_command"]:
            lines.append(data["resume_command"])
        with locking.publication(folder.path / ".handoff"):
            if control.turn_state(folder) != audience or control.ledger_stamp(folder) != stamp:
                cli._fail("The active request changed. Refresh the run.", as_json=as_json)
            cli._out(as_json, data, "\n".join(lines))
        if data["refusals"]:
            raise typer.Exit(cli.EXIT_REFUSED)
        return
    changes: list[str] = []
    work: dict[str, Any] = {}

    def approve_resume(policy: Approval) -> str:
        summary = ""

        def preview() -> str:
            # Under the lease, after preflight, on the same stream as the prompt.
            lines = _work_lines(work)
            if summary:
                lines.insert(0, summary)
            if uncertain:
                lines.append(
                    "Uncertain calls will be skipped."
                    if uncertain == "skip"
                    else "Retrying uncertain calls could duplicate work."
                )
            return "\n".join(lines)

        ask = approve("resume", as_json, preview=preview)
        if changes:
            summary = "\n".join(json.dumps(change)[1:-1] for change in changes)
            if policy == "none":
                typer.echo(summary, err=True)
        return ask(policy)

    try:
        service.resume(
            folder,
            approve_resume,
            role=role,
            request_id=request_id,
            reply=reply,
            uncertain=uncertain,
            show_changes=changes.extend,
            show_work=work.update if cli._interactive() else None,
        )
        launch(folder, background, as_json)
    except service.PreflightRefusedError as exc:
        cli._fail(str(exc), code=cli.EXIT_REFUSED, as_json=as_json)


def _show_report(
    folder: store.RunFolder,
    as_json: bool,
    *,
    progress: bool = False,
    linked: bool = False,
    summary: bool = False,
    insights: bool = False,
    members: bool = False,
) -> None:
    stamp = control.ledger_stamp(folder)
    audience = control.turn_state(folder)
    try:
        data = runner.report(folder)
        if audience[0] != "owner" and (data["goal"] is not None or data["outputs"]):
            cli._fail("The active request changed. Refresh the run.", as_json=as_json)
        if linked or summary or members or insights:
            if audience[0] != "owner":
                cli._fail("Run unavailable during handoff", as_json=as_json)
            data.update(integration.projection(folder, data, linked=linked, members=members))
        if progress:
            data["seats"] = control.progress(folder) if audience[0] == "owner" else []
        text = json.dumps(data, indent=2, ensure_ascii=False) if as_json else runner.render(data)
        if insights and not as_json:
            text += "\n" + "\n".join(integration.insight_lines(data))
    except store.StoreError as exc:
        cli._fail(str(exc), as_json=as_json)
    # A partial run can resume into a private handoff during report delivery.
    # Only a completed run has a permanent audience.
    gate = folder.path / ".handoff"
    mutable = data["status"] != "done"
    with locking.publication(gate) if mutable else nullcontext():
        if control.turn_state(folder) != audience or (
            audience[0] != "owner" and control.ledger_stamp(folder) != stamp
        ):
            cli._fail("The active request changed. Refresh the run.", as_json=as_json)
        if not as_json and sys.stdout.isatty():
            text = plan.terminal_lines(text.split("\n"))
        typer.echo(text)


@app.command()
def report(
    reference: str = cli.RUN,
    as_json: bool = cli.JSON,
    insights: bool = typer.Option(
        False, "--insights", help="Explain phase costs and panel outcomes."
    ),
    usage_summary: bool = False,
    usage_members: bool = False,
    store_id: str | None = typer.Option(None, "--store", help="Read a finished linked report."),
    rebuild: bool = typer.Option(
        False, "--rebuild", help="Restore a finished run's report files from its saved records."
    ),
) -> None:
    """Read a saved run's findings, outputs and diagnostics."""
    if (usage_summary or usage_members) and not as_json:
        raise typer.BadParameter("Usage projections require --json.")
    if store_id is not None:
        from comitia import archive

        folder = archive.find(cli._root(), store_id, reference)
        if rebuild or not control.finished(folder):
            cli._fail("Linked reports are read-only and must be finished.", as_json=as_json)
    else:
        folder = store.find_run(cli._root(), reference)
    if rebuild:
        with records.lease(folder):
            if not control.finished(folder):
                cli._fail("Only finished runs can rebuild reports.", as_json=as_json)
            runner.write(folder)
    _show_report(
        folder,
        as_json,
        summary=usage_summary,
        insights=insights,
        members=usage_members,
    )


@app.command("integration")
def integration_info(launch_key: str | None = None, as_json: bool = cli.JSON) -> None:
    """Inspect the integration version or recover an approved launch without dispatch."""
    if not launch_key:
        cli._out(as_json, {"integration_version": 1}, "Integration version 1")
        return
    folder = integration.lookup(cli._root(), launch_key)
    _show_report(folder, as_json, linked=True)


@app.command()
def status(reference: str = cli.RUN, as_json: bool = cli.JSON) -> None:
    """Show progress and any pending human reply for a run."""
    _show_report(store.find_run(cli._root(), reference), as_json, progress=True)


def main() -> None:
    try:
        app()
    except (
        ValueError,
        OSError,
        plan.PlanError,
        findings.FindingError,
        SettingsError,
        store.StoreError,
        yaml.YAMLError,
    ) as exc:
        msg = cli._not_permitted(exc) if isinstance(exc, PermissionError) else str(exc)
        if "--json" in sys.argv[1:]:
            typer.echo(json.dumps({"error": msg}))
        else:
            typer.echo(msg, err=True)
        raise SystemExit(1) from exc
