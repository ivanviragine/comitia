"""The comitia command line: the contract an agent's skill, or a person, drives.

Every command prints ``--json``. Exit codes: 0 done (a partial result is
flagged in the output), 1 an error or a failed run, 2 the plan is refused,
3 the run was not approved.
"""

from __future__ import annotations

import json
import shlex
import signal
import sys
import threading
from pathlib import Path
from typing import Any, NoReturn

import typer

from comitia import control, diffs, engine, host, posting, recipe, report, store
from comitia import findings as fd
from comitia import plan as planning
from comitia.discussion import cli as discussion_cli
from comitia.settings import Approval, SettingsError, effective_approval, load_settings

app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="Run repeatable AI consultations and panels with the coding agents you already use.",
)
recipe_app = typer.Typer(no_args_is_help=True, help="Recipes: who discusses and how.")
app.add_typer(recipe_app, name="recipe")

EXIT_ERROR, EXIT_REFUSED, EXIT_NOT_APPROVED = 1, 2, 3
JSON = typer.Option(False, "--json", help="Print JSON.")
MATERIAL = typer.Option(None, "--material", "-m", help="A file to discuss; repeat for more.")
DIFF = typer.Option(None, "--diff", help="Discuss a Git diff, such as main...HEAD.")
PR = typer.Option(None, "--pr", help="Discuss a pull request's diff, by number (needs gh).")
GOAL = typer.Option(None, "--goal", help="The question every participant gets.")
PRIOR = typer.Option(None, "--prior", help="A run to check against: its number, or `last`.")
RUN = typer.Argument("last", help="A run: its number, or `last`.")
RUN_OPTION = typer.Option("last", "--run", help="The run the finding is in.")


def _out(as_json: bool, data: Any, text: str) -> None:
    typer.echo(json.dumps(data, indent=2, ensure_ascii=False) if as_json else text)


def _fail(message: str, *, code: int = EXIT_ERROR, as_json: bool = False) -> NoReturn:
    if as_json:
        typer.echo(json.dumps({"error": message}, ensure_ascii=False))
    else:
        typer.echo(message, err=True)
    raise typer.Exit(code)


def _interactive() -> bool:
    """Whether the user is at this terminal. One a coding agent may have made does not count."""
    return sys.stdin.isatty() and sys.stdout.isatty() and not host.under_agent()


def _confirm(question: str) -> bool:
    return typer.confirm(question, default=False)


def _root() -> Path:
    return store.project_root()


def _preset(root: Path, *, as_json: bool) -> Approval:
    """The project's approval preset, for a command with no plan of its own."""
    try:
        return load_settings(root).approval
    except SettingsError as exc:
        _fail(str(exc), as_json=as_json)


def _approve(root: Path, command: str, question: str, *, as_json: bool, approval: Approval) -> str:
    """Get approval as the preset says, or refuse; returns how it was given.

    ``none``: nobody is asked. ``host``: the user's terminal asks; under a coding agent,
    the host's own permission flow already decided, in whatever mode the user set.
    ``strict``: only the user's own prompt counts, this terminal or a host's explicit
    ``ask`` rule, and everything that could get around that rule is refused.
    """
    if approval == "none":
        return "approval: none (.comitia.yml)"
    if reason := host.grok_approval_refusal(command):
        _fail(reason, code=EXIT_NOT_APPROVED, as_json=as_json)
    if approval == "host":
        if _interactive():
            if not _confirm(question):
                _fail("Not approved; nothing ran.", code=EXIT_NOT_APPROVED, as_json=as_json)
            return "the terminal"
        if host.under_agent():
            return f"the host's own permission flow ({host.agent_name()})"
        _fail(
            f"Nobody here can approve `comitia {command}`: no terminal and no coding agent. "
            "Set `approval: none` in .comitia.yml to run unattended.",
            code=EXIT_NOT_APPROVED,
            as_json=as_json,
        )
    if _interactive():
        if not _confirm(question):
            _fail("Not approved; nothing ran.", code=EXIT_NOT_APPROVED, as_json=as_json)
        return "the terminal"
    # The command as given, so a host's rules judge exactly what is about to run.
    reason = host.refusal(root, command, invocation=[host.COMMAND, *sys.argv[1:]])
    if reason is None:
        return host.approved_via()
    _fail(reason, code=EXIT_NOT_APPROVED, as_json=as_json)


def _approval_warning(root: Path, approval: Approval, command: str = "run") -> str | None:
    if approval == "strict":
        return host.check_warning(root, command=command)
    if approval == "host":
        return host.grok_approval_refusal(command)
    return None


def _material(
    root: Path, files: list[Path] | None, diff: str | None, pr: int | None, *, as_json: bool
) -> list[Path]:
    """The files to discuss: the ones named, then the diffs asked for."""
    found = list(files or [])
    try:
        if diff is not None:
            found.append(diffs.from_range(root, diff))
        if pr is not None:
            found.append(diffs.from_pull_request(root, pr))
            warning = diffs.pull_request_head(root, pr)
            if warning:
                typer.echo(warning, err=True)
    except diffs.DiffError as exc:
        _fail(str(exc), as_json=as_json)
    return found


def _build(
    root: Path,
    reference: str,
    material: list[Path],
    goal: str | None,
    prior: str | None,
    *,
    as_json: bool,
) -> tuple[planning.Plan, planning.Inputs]:
    try:
        loaded = recipe.load(root, reference)
        return planning.build(root, loaded, material, goal=goal, prior=prior)
    except (recipe.RecipeError, planning.PlanError, store.StoreError, fd.FindingError) as exc:
        _fail(str(exc), as_json=as_json)


def _run_command(reference: str, plan: planning.Plan, goal: str | None, prior: str | None) -> str:
    parts = ["comitia", "run", reference]
    for item in plan.material:
        parts += ["--material", item.path]
    if goal:
        parts += ["--goal", goal]
    if prior:
        parts += ["--prior", str(plan.prior)]
    parts += ["--plan", plan.plan_id]
    return shlex.join(parts)


# -- recipes -------------------------------------------------------------------


@recipe_app.command("new")
def recipe_new(
    name: str,
    starter: str | None = typer.Option(None, "--from", help="A starter recipe to copy."),
    as_json: bool = JSON,
) -> None:
    """Write recipes/NAME.yml, from scratch or from a starter."""
    try:
        path = recipe.new(_root(), name, starter=starter)
    except recipe.RecipeError as exc:
        _fail(str(exc), as_json=as_json)
    _out(as_json, {"recipe": name, "path": str(path)}, f"Wrote {path}. Edit it, then check it.")


@recipe_app.command("list")
def recipe_list(as_json: bool = JSON) -> None:
    """The project's recipes, and the starters that ship with comitia."""
    root = _root()
    folder = root / recipe.RECIPES_DIR
    own = sorted(path.stem for path in folder.glob("*.y*ml")) if folder.is_dir() else []
    shipped = list(recipe.starters())
    lines = ["Your recipes (recipes/):", *(f"  {name}" for name in own or ["(none yet)"])]
    lines += ["Starters:", *(f"  {name}" for name in shipped)]
    _out(as_json, {"recipes": own, "starters": shipped}, "\n".join(lines))


# -- check and run ---------------------------------------------------------------


@app.command()
def check(
    recipe_name: str = typer.Argument(..., metavar="RECIPE"),
    material: list[Path] = MATERIAL,
    diff: str | None = DIFF,
    pr: int | None = PR,
    goal: str | None = GOAL,
    prior: str | None = PRIOR,
    as_json: bool = JSON,
) -> None:
    """Show the plan a run would follow. Starts no agent."""
    root = _root()
    material = _material(root, material, diff, pr, as_json=as_json)
    plan, inputs = _build(root, recipe_name, material, goal, prior, as_json=as_json)
    command = _run_command(recipe_name, plan, goal, prior)
    data = plan.preview()
    data["instructions"] = inputs.instructions
    # Only under `strict` does the host's own setup decide whether a run would be refused.
    warning = _approval_warning(root, plan.approval)
    # The plan's own warnings, then whether the host would refuse the run it prints.
    data["warnings"] = [*plan.warnings, *([warning] if warning else [])]
    text = planning.render(plan, inputs.instructions)
    if warning:
        text += f"\n\n! {warning}"
    if plan.refusals:
        _out(as_json, data, text)
        raise typer.Exit(EXIT_REFUSED)
    store.record_shown(root, plan.plan_id)
    data["run_command"] = command
    _out(as_json, data, f"{text}\n\nTo run exactly this plan, once the user approves:\n  {command}")


def _execute_here(run: store.RunFolder, *, resume: bool = False) -> dict[str, Any]:
    cancel = threading.Event()

    def stop(_signal: int, _frame: Any) -> None:
        cancel.set()

    previous = {sig: signal.signal(sig, stop) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        return engine.execute(run, cancel=cancel, resume=resume)
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
        if resume:
            run.update_state(resuming=False)


def _print_ending(run: store.RunFolder, state: dict[str, Any], *, as_json: bool) -> None:
    status = state.get("status")
    if status in {"done", "partial"}:
        data = report.write(run)
        _out(as_json, data, report.render_text(data))
        return
    data = {"run": run.id, "status": status, "reason": state.get("reason")}
    _out(as_json, data, f"Run {run.id} {status}: {state.get('reason')}. There is no report.")
    raise typer.Exit(EXIT_ERROR)


@app.command()
def run(
    recipe_name: str = typer.Argument(..., metavar="RECIPE"),
    material: list[Path] = MATERIAL,
    diff: str | None = DIFF,
    pr: int | None = PR,
    goal: str | None = GOAL,
    prior: str | None = PRIOR,
    plan_id: str | None = typer.Option(
        None, "--plan", help="The ID of the plan `check` showed; the run refuses any other."
    ),
    background: bool = typer.Option(
        False, "--background", help="Return at once; for people in a terminal."
    ),
    as_json: bool = JSON,
) -> None:
    """Run the approved plan and return when it ends."""
    root = _root()
    material = _material(root, material, diff, pr, as_json=as_json)
    plan, inputs = _build(root, recipe_name, material, goal, prior, as_json=as_json)
    if plan.refusals:
        _out(as_json, plan.preview(), planning.render(plan, inputs.instructions))
        raise typer.Exit(EXIT_REFUSED)
    if plan_id is not None:
        if plan_id != plan.plan_id:
            _fail(
                f"The plan changed since it was shown: it is now {plan.plan_id}, not {plan_id}, "
                "so the approval no longer holds. Run `comitia check` again and show the "
                "user the new plan.",
                code=EXIT_NOT_APPROVED,
                as_json=as_json,
            )
        if not store.was_shown(root, plan_id):
            _fail(
                f"Plan {plan_id} was never shown by `comitia check` in this project.",
                code=EXIT_NOT_APPROVED,
                as_json=as_json,
            )
    elif not _interactive():
        _fail(
            "Nothing ran. Run `comitia check` first, show the user the plan, then run the "
            "command it prints, with `--plan`.",
            code=EXIT_NOT_APPROVED,
            as_json=as_json,
        )
    if _interactive() and not as_json:
        typer.echo(planning.render(plan, inputs.instructions) + "\n")
    approved = _approve(
        root,
        "run",
        f"Run this plan ({plan.max_sessions} sessions at most)?",
        as_json=as_json,
        approval=plan.approval,
    )
    folder = engine.prepare(root, plan, inputs)
    folder.update_state(approved_via=approved, approval=plan.approval)
    if background:
        control.spawn_background(folder)
        _out(
            as_json,
            {"run": folder.id, "status": "starting"},
            f"Run {folder.id} started. `comitia status {folder.id}` shows who is writing; "
            f"`comitia report {folder.id}` prints the report when it ends.",
        )
        return
    if not as_json:
        typer.echo(f"Run {folder.id} started; it returns when it ends.", err=True)
    _print_ending(folder, _execute_here(folder), as_json=as_json)


@app.command("import-journal")
def import_command(
    journal: Path = typer.Argument(
        ..., metavar="JOURNAL", help="A `crossby converse` consultation's events.jsonl."
    ),
    material: list[Path] = MATERIAL,
    plan_id: str | None = typer.Option(
        None, "--plan", help="The ID of the plan `--check` showed; the import refuses any other."
    ),
    check_only: bool = typer.Option(
        False, "--check", help="Show the plan the import would follow. Starts no agent."
    ),
    background: bool = typer.Option(
        False, "--background", help="Return at once; for people in a terminal."
    ),
    as_json: bool = JSON,
) -> None:
    """Make a report of an earlier `crossby converse` consultation, once the user approves.

    The material is what the consultation discussed, given again: the run keeps a copy.
    """
    root = _root()
    try:
        plan, inputs = planning.build_import(root, journal, list(material or []))
    except (planning.PlanError, store.StoreError) as exc:
        _fail(str(exc), as_json=as_json)
    parts = ["comitia", "import-journal", str(journal)]
    for item in plan.material:
        parts += ["--material", item.path]
    command = shlex.join([*parts, "--plan", plan.plan_id])
    text = planning.render(plan, inputs.instructions)
    data = plan.dump()
    if plan.refusals:
        _out(as_json, data, text)
        raise typer.Exit(EXIT_REFUSED)
    if check_only:
        store.record_shown(root, plan.plan_id)
        warning = _approval_warning(root, plan.approval, "import-journal")
        if warning:
            text += f"\n\n! {warning}"
        data["import_command"] = command
        _out(
            as_json, data, f"{text}\n\nTo import exactly this, once the user approves:\n  {command}"
        )
        return
    if plan_id is not None:
        if plan_id != plan.plan_id or not store.was_shown(root, plan_id):
            _fail(
                f"This is not the plan that was shown (it is now {plan.plan_id}), so the "
                "approval no longer holds. Run `comitia import-journal ... --check` again "
                "and show the user the plan.",
                code=EXIT_NOT_APPROVED,
                as_json=as_json,
            )
    elif not _interactive():
        _fail(
            "Nothing ran. Run `comitia import-journal JOURNAL --material FILE --check` "
            "first, show the user the plan, then run the command it prints.",
            code=EXIT_NOT_APPROVED,
            as_json=as_json,
        )
    if _interactive() and not as_json:
        typer.echo(text + "\n")
    approved = _approve(
        root,
        "import-journal",
        f"Import it ({plan.max_sessions} sessions at most)?",
        as_json=as_json,
        approval=plan.approval,
    )
    copy = Path(str(plan.imported)).read_bytes()
    if store.sha256(copy) != plan.recipe_sha:
        _fail(
            f"{journal} changed after its plan was shown; nothing ran.",
            code=EXIT_NOT_APPROVED,
            as_json=as_json,
        )
    folder = engine.prepare(root, plan, inputs)
    (folder.path / planning.IMPORTED_FILE).write_bytes(copy)
    folder.update_state(approved_via=approved, approval=plan.approval)
    if background:
        control.spawn_background(folder)
        _out(as_json, {"run": folder.id, "status": "starting"}, f"Run {folder.id} started.")
        return
    if not as_json:
        typer.echo(f"Run {folder.id} started; it returns when it ends.", err=True)
    _print_ending(folder, _execute_here(folder), as_json=as_json)


@app.command(hidden=True)
def execute(run_ref: str) -> None:
    """Run an already approved, prepared run (the body of `run --background`)."""
    folder = store.find_run(_root(), run_ref)
    state = folder.read_state()
    if state.get("status") != "starting":
        _fail(f"Run {folder.id} is not waiting to start.")
    _execute_here(folder, resume=bool(state.get("resuming")))


def _resume_text(
    folder: store.RunFolder,
    plan: planning.Plan,
    inputs: planning.Inputs,
    left: engine.Remaining,
    checked: planning.Recheck,
) -> str:
    state = folder.read_state()
    lines = [
        planning.render(plan, inputs.instructions),
        "",
        f"Resume run {folder.id} · {plan.recipe} · {planning.describe_format(plan)}",
        f"It ended {control.current_status(state)}: {state.get('reason') or 'no reason recorded'}",
        f"Keeps     {'; '.join(left.kept) or 'nothing'}",
        f"Runs      {'; '.join(left.todo)}",
        f"Sessions: at most {left.max_sessions} more, each up to "
        f"{recipe.duration(plan.turn_timeout)}",
    ]
    if checked.refusals:
        lines += ["", "The plan no longer holds, so nothing will run:"]
        lines += [f"  - {reason}" for reason in checked.refusals]
    elif checked.changes:
        lines.append("Checked again just now; a tool has updated since, and resuming uses it:")
        lines += [f"  - {change}" for change in checked.changes]
    else:
        lines.append("Every participant was checked again just now and is as the plan shows.")
    return "\n".join(lines)


@app.command()
def resume(
    run_ref: str = typer.Argument(..., metavar="RUN", help="The run: its number, or `last`."),
    check_only: bool = typer.Option(
        False, "--check", help="Show what resuming would keep and run. Starts no agent."
    ),
    background: bool = typer.Option(
        False, "--background", help="Return at once; for people in a terminal."
    ),
    as_json: bool = JSON,
) -> None:
    """Take a stopped run up from where it stopped, once the user approves."""
    root = _root()
    try:
        folder = store.find_run(root, run_ref)
    except store.StoreError as exc:
        _fail(str(exc), as_json=as_json)
    why = engine.resumable(folder)
    if why is not None:
        _fail(why, as_json=as_json)
    plan = planning.Plan.model_validate(store.read_json(folder.plan))
    inputs = planning.Inputs.model_validate(store.read_json(folder.inputs))
    try:
        checked = planning.recheck(plan, inputs)
        left = engine.remaining(folder)
    except (planning.PlanError, store.StoreError, ValueError) as exc:
        _fail(f"Run {folder.id} cannot be resumed: {exc}", as_json=as_json)
    refusals = checked.refusals
    # A run planned before a stricter preset was set resumes under the stricter one.
    approval = effective_approval(_preset(root, as_json=as_json), plan.approval)
    text = _resume_text(folder, plan, inputs, left, checked)
    command = f"comitia resume {folder.id}"
    data = {
        "run": folder.id,
        "kept": left.kept,
        "todo": left.todo,
        "max_sessions": left.max_sessions,
        "refusals": refusals,
        "changes": checked.changes,
        "resume_command": command,
    }
    if refusals:
        _out(as_json, data, text)
        raise typer.Exit(EXIT_REFUSED)
    if check_only:
        warning = _approval_warning(root, approval, "resume")
        if warning:
            text += f"\n\n! {warning}"
        _out(as_json, data, f"{text}\n\nTo resume it, once the user approves:\n  {command}")
        return
    if _interactive() and not as_json:
        typer.echo(text + "\n")
    approved = _approve(
        root,
        "resume",
        f"Resume run {folder.id} ({left.max_sessions} sessions at most)?",
        as_json=as_json,
        approval=approval,
    )
    try:
        engine.claim_resume(folder, approved, checked.changes)
    except engine.ResumeError as exc:
        _fail(str(exc), as_json=as_json)
    if background:
        control.spawn_background(folder)
        _out(
            as_json,
            {"run": folder.id, "status": "starting"},
            f"Run {folder.id} resumed. `comitia status {folder.id}` shows who is writing.",
        )
        return
    if not as_json:
        typer.echo(f"Run {folder.id} resumed; it returns when it ends.", err=True)
    _print_ending(folder, _execute_here(folder, resume=True), as_json=as_json)


# -- looking at runs ---------------------------------------------------------------


def _time(seconds: int) -> str:
    return f"{seconds // 60}m {seconds % 60:02d}s" if seconds >= 60 else f"{seconds}s"


@app.command()
def status(run_ref: str = RUN, as_json: bool = JSON) -> None:
    """Who is writing, done or failed."""
    try:
        folder = store.find_run(_root(), run_ref)
    except store.StoreError as exc:
        _fail(str(exc), as_json=as_json)
    data = control.status(folder)
    lines = [f"Run {folder.id} · {data['recipe']} · {data['status']}"]
    if data["reason"]:
        lines.append(f"  {data['reason']}")
    for seat in data["seats"]:
        detail = seat["state"]
        if "seconds" in seat:
            detail += f" {_time(seat['seconds'])}"
        if seat.get("phase"):
            detail += f" · {seat['phase']}"
        if seat["state"] == "failed" and seat.get("error"):
            detail += f" · {seat['error']}"
        lines.append(f"  {seat['participant']:<10} {seat['model']:<34} {detail}")
    data.pop("recipe")
    _out(as_json, data, "\n".join(lines))


@app.command("report")
def report_command(run_ref: str = RUN, as_json: bool = JSON) -> None:
    """The report, and the path to report.html."""
    try:
        folder = store.find_run(_root(), run_ref)
        data = report.write(folder)
    except (store.StoreError, fd.FindingError) as exc:
        _fail(str(exc), as_json=as_json)
    _out(as_json, data, report.render_text(data))


@app.command()
def runs(as_json: bool = JSON) -> None:
    """Past runs, by recipe and material."""
    rows = control.list_runs(_root())
    lines = [
        f"{row['run']:>4}  {row['recipe']:<18} "
        f"{', '.join(diffs.label(path) for path in row['material']):<28} "
        f"{row['status']:<9} {row['started'] or ''}"
        + (f"  against run {row['prior']}" if row["prior"] is not None else "")
        for row in rows
    ]
    _out(as_json, {"runs": rows}, "\n".join(lines) if lines else "This project has no runs yet.")


@app.command()
def stop(run_ref: str = RUN, as_json: bool = JSON) -> None:
    """Stop a run."""
    try:
        folder = store.find_run(_root(), run_ref)
    except store.StoreError as exc:
        _fail(str(exc), as_json=as_json)
    try:
        control.stop(folder)
    except control.ControlError as exc:
        _fail(str(exc), as_json=as_json)
    _out(as_json, {"run": folder.id, "stopping": True}, f"Run {folder.id} was told to stop.")


# -- the author's word on findings ---------------------------------------------------


def _batch(
    findings: list[str] | None,
    text: str | None,
    from_file: Path | None,
    *,
    flag: str,
    as_json: bool,
) -> list[tuple[str, str]]:
    """What a command was given: finding IDs with one ``flag`` text, or ``--from-file``'s
    ``ID: text`` lines (blank lines and ``#`` comments skipped)."""
    if from_file is None:
        if not findings or text is None:
            _fail(
                f"Give one or more finding IDs with {flag} TEXT, or --from-file PATH.",
                as_json=as_json,
            )
        given = [item.strip().upper() for item in findings]
        twice = sorted({item for item in given if given.count(item) > 1})
        if twice:
            _fail(f"{', '.join(twice)} given more than once.", as_json=as_json)
        return [(item, text) for item in findings]
    if findings or text is not None:
        _fail(f"Give finding IDs with {flag} TEXT, or --from-file PATH alone.", as_json=as_json)
    try:
        lines = from_file.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError) as exc:
        _fail(f"Cannot read {from_file}: {exc}", as_json=as_json)
    pairs: list[tuple[str, str]] = []
    seen: dict[str, int] = {}
    for number, line in enumerate(lines, start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        finding, colon, rest = stripped.partition(":")
        if not colon or not finding.strip():
            _fail(f"{from_file}, line {number}: write `ID: text`.", as_json=as_json)
        key = finding.strip().upper()
        if key in seen:
            _fail(f"{from_file}, line {number}: {key} is on line {seen[key]} too.", as_json=as_json)
        seen[key] = number
        pairs.append((finding.strip(), rest.strip()))
    if not pairs:
        _fail(f"{from_file} names no finding.", as_json=as_json)
    return pairs


def _targets(
    folder: store.RunFolder, pairs: list[tuple[str, str]], *, as_json: bool
) -> list[tuple[fd.Finding, str]]:
    """Each finding with its text, all checked before anything is written."""
    try:
        outcome = fd.load(folder)
    except (store.StoreError, fd.FindingError) as exc:
        _fail(str(exc), as_json=as_json)
    found: list[tuple[fd.Finding, str]] = []
    unknown: list[str] = []
    for finding_id, text in pairs:
        try:
            found.append((outcome.get(finding_id), text))
        except fd.FindingError:
            unknown.append(finding_id)
    if unknown:
        _fail(
            f"No finding {', '.join(unknown)} in run {folder.id}; nothing was changed.",
            as_json=as_json,
        )
    empty = [target.id for target, text in found if not text.strip()]
    if empty:
        _fail(f"{', '.join(empty)}: give a text for each; nothing was changed.", as_json=as_json)
    return found


FINDINGS = typer.Argument(None, metavar="FINDING...", help="One or more finding IDs, e.g. F3.")
FROM_FILE = typer.Option(
    None, "--from-file", help="A file of `ID: text` lines, one per finding, instead."
)


@app.command()
def dismiss(
    findings: list[str] | None = FINDINGS,
    note: str | None = typer.Option(None, "--note", help="Why the author rejects them."),
    from_file: Path | None = FROM_FILE,
    run_ref: str = RUN_OPTION,
    as_json: bool = JSON,
) -> None:
    """Dismiss findings, with the author's approval once; later runs keep them dismissed.

    Several findings for one reason: `dismiss F4 F5 --note "..."`. For different reasons,
    `--from-file` with one `ID: note` line each.
    """
    root = _root()
    pairs = _batch(findings, note, from_file, flag="--note", as_json=as_json)
    try:
        folder = store.find_run(root, run_ref)
    except store.StoreError as exc:
        _fail(str(exc), as_json=as_json)
    targets = _targets(folder, pairs, as_json=as_json)
    closed = [target.id for target, _text in targets if target.status != "open"]
    if closed:
        _fail(
            f"{', '.join(closed)}: only an open finding is dismissed; nothing was changed.",
            as_json=as_json,
        )
    if len(targets) == 1:
        target, text = targets[0]
        question = f"Dismiss {target.id} “{target.title}” with the note “{text}”?"
    else:
        question = f"Dismiss these {len(targets)} findings?\n" + "\n".join(
            f"  {target.id} “{target.title}”: {text}" for target, text in targets
        )
    _approve(
        root,
        "dismiss",
        question,
        as_json=as_json,
        approval=_preset(root, as_json=as_json),
    )
    updated: list[fd.Finding] = []
    for target, text in targets:
        try:
            updated.append(fd.dismiss(folder, target.id, text))
        except fd.FindingError as exc:
            _fail(str(exc), as_json=as_json)
    report.write(folder)
    _out(
        as_json,
        _one_or_many(updated, findings, from_file),
        "\n".join(
            f"{item.id} is dismissed in run {folder.id}; later runs keep it dismissed and show it."
            for item in updated
        ),
    )


def _one_or_many(
    updated: list[fd.Finding], findings: list[str] | None, from_file: Path | None
) -> Any:
    """One finding given as one ID prints its object, as before; anything else a list."""
    items = [item.model_dump(mode="json") for item in updated]
    return items[0] if from_file is None and findings is not None and len(findings) == 1 else items


@app.command()
def post(
    run_ref: str = RUN,
    finding: list[str] = typer.Option(
        None, "--finding", "-f", help="A finding to send; repeat for more. Default: every open one."
    ),
    as_markdown: bool = typer.Option(
        False, "--markdown", help="Print the findings as Markdown instead of posting them."
    ),
    as_json: bool = JSON,
) -> None:
    """Post a run's findings on the pull request it reviewed, with the user's approval."""
    root = _root()
    try:
        folder = store.find_run(root, run_ref)
        composed = posting.compose(root, folder, list(finding or []))
    except (store.StoreError, posting.PostError) as exc:
        _fail(str(exc), as_json=as_json)
    described = {
        "run": composed.run,
        "to": composed.where,
        "digest": composed.digest,
        "findings": list(composed.findings),
        "body": composed.body,
        "comments": [vars(item) for item in composed.comments],
        "warnings": list(composed.warnings),
    }
    if as_markdown or composed.destination is None:
        note_ = (
            ""
            if as_markdown
            else f"Run {composed.run} did not review a pull request, so here it is as Markdown.\n\n"
        )
        _out(as_json, {**described, "posted": False}, note_ + posting.markdown(composed))
        return
    if not as_json:
        typer.echo(posting.preview(composed) + "\n")
    via = _approve(
        root,
        "post",
        f"Post this review of {len(composed.findings)} findings to {composed.where}?",
        as_json=as_json,
        approval=_preset(root, as_json=as_json),
    )
    try:
        url = posting.send(root, folder, composed, approved_via=via)
    except posting.PostError as exc:
        _fail(str(exc), as_json=as_json)
    _out(as_json, {**described, "posted": True, "url": url}, f"Posted to {composed.where}: {url}")


@app.command()
def note(
    findings: list[str] | None = FINDINGS,
    text: str | None = typer.Option(None, "--text", help="What was done about them."),
    from_file: Path | None = FROM_FILE,
    run_ref: str = RUN_OPTION,
    as_json: bool = JSON,
) -> None:
    """Note what was done about findings. A note is a claim, never evidence.

    Several findings with one note: `note F3 F4 --text "..."`. For different notes,
    `--from-file` with one `ID: text` line each.
    """
    pairs = _batch(findings, text, from_file, flag="--text", as_json=as_json)
    try:
        folder = store.find_run(_root(), run_ref)
    except store.StoreError as exc:
        _fail(str(exc), as_json=as_json)
    updated: list[fd.Finding] = []
    for target, given in _targets(folder, pairs, as_json=as_json):
        try:
            updated.append(fd.note(folder, target.id, given))
        except fd.FindingError as exc:
            _fail(str(exc), as_json=as_json)
    report.write(folder)
    _out(
        as_json,
        _one_or_many(updated, findings, from_file),
        "\n".join(
            f"Noted on {item.id}. It stays {item.status} until a check finds evidence."
            for item in updated
        ),
    )


# -- the host ------------------------------------------------------------------------


@app.command()
def setup(
    as_json: bool = JSON,
    skill_only: bool = typer.Option(False, "--skill-only", help="Write only the discussion skill."),
    target_host: str = typer.Option(
        "all", "--host", help="Target claude, codex, antigravity, cursor, grok, or all."
    ),
    force: bool = typer.Option(
        False, "--force", help="Replace a differing skill with --skill-only."
    ),
) -> None:
    """Install the discuss skill and optionally configure host approvals."""
    root = _root()
    installers = {
        "claude": host.setup_claude,
        "codex": host.setup_codex,
        "antigravity": host.setup_antigravity,
        "cursor": host.setup_cursor,
        "grok": host.setup_grok,
    }
    if target_host != "all" and target_host not in installers:
        _fail(
            f"Unknown host {target_host!r}. Choose from: {', '.join(installers)}, all.",
            as_json=as_json,
        )
    targets = list(installers) if target_host == "all" else [target_host]
    if skill_only:
        try:
            changes = host.setup_skills(root, targets, force=force)
        except host.HostError as exc:
            _fail(str(exc), as_json=as_json)
        text = "\n".join(f"- {change}" for change in changes) or "Already set up; nothing changed."
        _out(as_json, {"project": str(root), "changes": changes, "skill_only": True}, text)
        return
    if force:
        _fail("--force requires --skill-only.", as_json=as_json)

    approval = _preset(root, as_json=as_json)
    strict = approval == "strict"
    try:
        changes = [
            change for target in targets for change in installers[target](root, strict=strict)
        ]
    except host.HostError as exc:
        _fail(str(exc), as_json=as_json)
    text = "\n".join(f"- {change}" for change in changes) or "Already set up; nothing changed."
    # Only under `strict` does a run need the plain command a host's rule asks about.
    warning = host.path_warning() if strict else None
    if warning:
        text += f"\n! {warning}"
    note = None if strict else _setup_note(approval)
    if target_host == "grok":
        note = "For required approvals, use a terminal or the Comitia page with Grok Build."
    if note:
        text += f"\n{note}"
    data = {
        "project": str(root),
        "changes": changes,
        "warnings": [warning] if warning else [],
        "approval": approval,
        "note": note,
    }
    _out(as_json, data, text)


def _setup_note(approval: Approval) -> str:
    """What `setup` says when it installs no approval rules or hooks."""
    return (
        f"approval is `{approval}`: comitia follows your host's own permission settings. "
        "For a prompt before every run, add a rule in your host, or set `approval: strict` "
        "in .comitia.yml and run `comitia setup` again."
    )


@app.command(hidden=True)
def hook(
    dialect: str = typer.Argument(
        "", help="The host's hook dialect, past Claude Code's: antigravity or cursor."
    ),
) -> None:
    """The host's hook before a tool runs, installed by `setup`: refuses a wrapped comitia
    command (and, under Antigravity or Cursor, asks about the plain one)."""
    if dialect and dialect not in host.DIALECTS:
        _fail(f"Unknown hook dialect `{dialect}`: use {', '.join(host.DIALECTS)}.")
    decision = host.hook_decision(sys.stdin.read(), dialect or None)
    if decision is not None:
        typer.echo(json.dumps(decision))


@app.command()
def ui(
    port: int = typer.Option(0, "--port", help="The port to listen on; any free one by default."),
    no_open: bool = typer.Option(False, "--no-open", help="Do not open the browser."),
) -> None:
    """Open the page: start reviews, watch them, read reports, edit recipes."""
    from comitia import web

    interactive = _interactive()
    root = _root()
    # Under `host` and `none` the host let `comitia ui` start, as it lets any command.
    can_approve = interactive or _preset(root, as_json=False) in {"host", "none"}
    service = web.Service(root, can_approve=can_approve, from_terminal=interactive)
    try:
        server = web.serve(service, port=port)
    except OSError as exc:
        _fail(f"Could not listen on port {port}: {exc}")
    typer.echo(f"comitia for {service.root}\n  {server.url()}\nCtrl+C stops it.")
    if not can_approve:
        typer.echo(
            "Started without a terminal of yours (by an agent, say): the page shows "
            "everything, but cannot start a run or dismiss a finding.",
            err=True,
        )
    if interactive and not no_open:
        import webbrowser

        webbrowser.open(server.url())
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


# Quick consultations from the terminal: no recipe, no plan, no findings. The flags,
# defaults and exit codes are crossby's, so `crossby converse` and `crossby panel` move here.
app.command()(discussion_cli.converse)
app.command()(discussion_cli.panel)


def _not_permitted(error: PermissionError) -> str:
    """What to do when comitia may not use a file, most often inside an agent's sandbox."""
    where = f"`{error.filename}`" if error.filename else "a file it needs"
    return (
        f"comitia was not allowed to use {where} ({error.strerror or error}). If an agent runs "
        "comitia inside its sandbox, have it run comitia outside the sandbox: comitia keeps "
        f"its records in {store.home()}, and the tools it starts need their own logins."
    )


def main() -> None:
    try:
        app()
    except PermissionError as error:
        message = _not_permitted(error)
        if "--json" in sys.argv[1:]:
            typer.echo(json.dumps({"error": message}, ensure_ascii=False))
        else:
            typer.echo(message, err=True)
        sys.exit(EXIT_ERROR)
