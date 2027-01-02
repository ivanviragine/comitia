"""The comitia command line: the contract an agent's skill, or a person, drives.

Every command supports ``--json``. Exit codes: 0 success or partial work,
1 an error, failed run or partial run with no committed call, 2 the plan is refused,
3 the run was not approved.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any, NoReturn

import typer

from comitia import control, diffs, host, posting, recipe, records, runner, store
from comitia import findings as fd
from comitia.settings import Approval

recipe_app = typer.Typer(no_args_is_help=True, help="Recipes: who discusses and how.")


EXIT_ERROR, EXIT_REFUSED, EXIT_NOT_APPROVED = 1, 2, 3
JSON = typer.Option(False, "--json", help="Print JSON.")
MATERIAL = typer.Option(None, "--material", "-m", help="A file to discuss; repeat for more.")
DIFF = typer.Option(None, "--diff", help="Discuss a Git diff, such as main...HEAD.")
PR = typer.Option(None, "--pr", help="Discuss a pull request's diff, by number (needs gh).")
GOAL = typer.Option(None, "--goal", help="The question every participant gets.")
PRIOR = typer.Option(None, "--prior", help="A run to check against: its number, or `last`.")
STAND_IN = typer.Option(
    None,
    "--stand-in",
    help="An installed tool to use wherever the recipe's own tool is not installed.",
)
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
    return sys.stdin is not None and sys.stdin.isatty() and (
        _prompt_stderr() or (sys.stdout is not None and sys.stdout.isatty())
    )


def _prompt_stderr() -> bool:
    """Leave stdout free for JSON when stderr reaches the terminal."""
    return sys.stderr is not None and sys.stderr.isatty()


def _confirm(question: str) -> bool:
    # input(prompt) can write to the C stderr when stdin and stdout are TTYs.
    # Print explicitly so a redirected stream cannot swallow the question.
    while True:
        typer.echo(f"{question} [y/N]: ", nl=False, err=_prompt_stderr())
        answer = sys.stdin.readline().strip().lower()
        if answer in {"", "n", "no", "y", "yes"}:
            return answer in {"y", "yes"}
        typer.echo("Please enter y or n.", err=_prompt_stderr())


def _root() -> Path:
    return store.project_root()


def _approve(
    command: str,
    question: str,
    *,
    as_json: bool,
    approval: Approval,
    preview: Callable[[], str] | None = None,
) -> str:
    """Ask once only when requested by the project or recipe."""
    if approval != "strict":
        return f"direct {command} command"
    if _interactive():
        if as_json and not _prompt_stderr():
            _fail(
                "Approval requires a visible prompt. Remove --json or keep stderr on the terminal.",
                code=EXIT_NOT_APPROVED,
                as_json=True,
            )
        if preview is not None:
            typer.echo(preview(), err=_prompt_stderr())
        if not _confirm(question):
            _fail("Not approved; nothing ran.", code=EXIT_NOT_APPROVED, as_json=as_json)
        return "the terminal"
    _fail(
        f"Strict approval requires a terminal for comitia {command}. You can also use comitia ui.",
        code=EXIT_NOT_APPROVED,
        as_json=as_json,
    )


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


@recipe_app.command("new")
def recipe_new(
    name: str,
    builtin: str | None = typer.Option(None, "--from", help="A built-in recipe to copy."),
    as_json: bool = JSON,
) -> None:
    """Write recipes/NAME.yml, from scratch or from a built-in recipe."""
    try:
        path = recipe.new(_root(), name, builtin=builtin)
    except recipe.RecipeError as exc:
        _fail(str(exc), as_json=as_json)
    _out(as_json, {"recipe": name, "path": str(path)}, f"Wrote {path}. Edit it, then check it.")


@recipe_app.command("list")
def recipe_list(
    as_json: bool = JSON,
    details: bool = typer.Option(False, "--details", help="Show outputs and required CLIs."),
) -> None:
    """The project's recipes, and the built-in recipes that ship with comitia."""
    root = _root()
    from comitia import web
    from comitia.web import drafts

    catalog = None
    warning = None
    try:
        if details:
            catalog = web.Service(root, can_approve=False).recipes()
            own = sorted(row["name"] for row in catalog["recipes"] if row["source"] == "project")
            warning = catalog["warning"]
        else:
            own = sorted(drafts.project_files(root))
    except drafts.LinkedDirectoryError as exc:
        own = []
        warning = str(exc)
    except (web.ApiError, OSError, recipe.RecipeError) as exc:
        _fail(str(exc), as_json=as_json)
    shipped = list(recipe.builtins())
    lines = ["Your recipes (recipes/):", *(f"  {name}" for name in own or ["(none yet)"])]
    lines += ["Built-in recipes:", *(f"  {name}" for name in shipped)]
    result: dict[str, Any] = {"recipes": own, "builtins": shipped}
    if catalog:
        summary = []
        invalid = []
        for row in catalog["recipes"]:
            if row["error"]:
                invalid.append(row["name"])
                lines.append(f"{row['name']} · invalid recipe")
                continue
            keys = ("name", "description", "source", "format", "primary_type", "tools", "missing",
                    "human", "flexible", "mcp")
            summary.append({key: row[key] for key in keys})
            tools = ", ".join(row["tools"]) or "human"
            description = f"{row['name']} · {row['primary_type']} · {tools}"
            if row["missing"]:
                description += " · missing " + ", ".join(row["missing"])
            lines.append(description)
            if row["description"]:
                lines.append(f"  {row['description']}")
        result["details"] = summary
        result["invalid"] = invalid
    if warning:
        lines.append(warning)
        result["warning"] = warning
    _out(as_json, result, "\n".join(lines))


def _shown_status(row: dict[str, Any]) -> str:
    """An answered chat is not stuck. It can take another message."""
    return "your turn" if row["chat"] and row["status"] == "waiting" else str(row["status"])


def _local_time(saved: str | None) -> str:
    """A saved UTC timestamp as the person's own clock shows it."""
    try:
        return datetime.fromisoformat(saved or "").astimezone().strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return saved or ""


def runs(as_json: bool = JSON, worktrees: bool = False) -> None:
    """Past runs, by recipe and material or goal."""
    root = _root()
    if worktrees:
        from comitia import archive

        history = []
        lines = []
        for run in archive.associated(root):
            try:
                pending = control.turn_state(run)[0] == "actionable"
                if not pending and not control.finished(run):
                    continue
                key = archive.key_for(run)
                status = "waiting" if pending else run.read_state()["status"]
                history.append({"store": key, "run": run.id, "status": status})
                hint = "Open the original checkout" if pending else (
                    f"comitia report {run.id} --store {key}"
                )
                lines.append(f"{key} · {run.id} · {status} · {hint}")
            except (store.StoreError, OSError, KeyError):
                continue
        _out(as_json, {"runs": history}, "\n".join(lines) or "No linked reviews.")
        return
    rows = control.list_runs(root)
    lines = [
        f"{row['run']:>4}  {row['recipe']:<18} "
        f"{row['label']:<28} "
        f"{_shown_status(row):<9} {_local_time(row['started'])}"
        + (f"  against run {row['prior']}" if row["prior"] is not None else "")
        for row in rows
    ]
    text = "\n".join(lines) if lines else "This project has no runs yet."
    try:
        with control.publication(root, control.history_audiences(rows)):
            _out(as_json, {"runs": rows}, text)
    except control.ControlError as exc:
        _fail(str(exc), as_json=as_json)
    except (OSError, store.StoreError):
        _fail("Run history unavailable. Refresh and try again.", as_json=as_json)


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
        if not findings or (text is None and flag == "--text"):
            _fail(
                "Give one or more finding IDs or use --from-file PATH."
                if flag == "--note"
                else f"Give one or more finding IDs with {flag} TEXT, or --from-file PATH.",
                as_json=as_json,
            )
        given = [item.strip().upper() for item in findings]
        twice = sorted({item for item in given if given.count(item) > 1})
        if twice:
            _fail(f"{', '.join(twice)} given more than once.", as_json=as_json)
        return [(item, text or "") for item in findings]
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
        if not finding.strip() or (not colon and (flag == "--text" or " " in finding.strip())):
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
    folder: store.RunFolder, pairs: list[tuple[str, str]], *, as_json: bool, optional: bool = False
) -> list[tuple[fd.Finding, str]]:
    """Each finding with its text, all checked before anything is written."""
    try:
        records.verify(folder)
        if not control.finished(folder):
            _fail("Wait until the run finishes to annotate findings.", as_json=as_json)
        outcome = fd.load(folder)
    except (store.StoreError, fd.FindingError, records.HistoricalRunError) as exc:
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
    if empty and not optional:
        _fail(f"{', '.join(empty)}: give a text for each; nothing was changed.", as_json=as_json)
    return found


FINDINGS = typer.Argument(None, metavar="FINDING...", help="One or more finding IDs, e.g. F3.")
FROM_FILE = typer.Option(
    None, "--from-file", help="A file of `ID: text` lines, one per finding, instead."
)


def close(
    finding: str,
    note: str = typer.Option("", "--note", help="Optional explanation."),
    run_ref: str = RUN_OPTION,
    as_json: bool = JSON,
) -> None:
    """Mark a finding resolved by the author."""
    try:
        folder = store.find_run(_root(), run_ref)
        _targets(folder, [(finding, note)], as_json=as_json, optional=True)
        updated = fd.close(folder, finding, note)
    except (fd.FindingError, store.StoreError) as exc:
        _fail(str(exc), as_json=as_json)
    runner.write(folder)
    _out(as_json, updated.model_dump(mode="json"), f"{updated.id} closed by author.")


def reopen(
    finding: str,
    run_ref: str = RUN_OPTION,
    as_json: bool = JSON,
) -> None:
    """Undo your own close or dismiss. The finding is open again."""
    try:
        folder = store.find_run(_root(), run_ref)
        _targets(folder, [(finding, "")], as_json=as_json, optional=True)
        updated = fd.reopen(folder, finding)
    except (fd.FindingError, store.StoreError) as exc:
        _fail(str(exc), as_json=as_json)
    runner.write(folder)
    _out(as_json, updated.model_dump(mode="json"), f"{updated.id} is open again.")


def dismiss(
    findings: list[str] | None = FINDINGS,
    note: str | None = typer.Option(None, "--note", help="Optional reason for dismissal."),
    from_file: Path | None = FROM_FILE,
    run_ref: str = RUN_OPTION,
    as_json: bool = JSON,
) -> None:
    """Dismiss findings by ID. Add an optional reason with --note.

    Give several IDs for one reason, or use --from-file with an ID per line
    followed by an optional colon and reason.
    """
    root = _root()
    pairs = _batch(findings, note, from_file, flag="--note", as_json=as_json)
    try:
        folder = store.find_run(root, run_ref)
    except store.StoreError as exc:
        _fail(str(exc), as_json=as_json)
    targets = _targets(folder, pairs, as_json=as_json, optional=True)
    closed = [target.id for target, _text in targets if target.status != "open"]
    if closed:
        _fail(
            f"{', '.join(closed)}: only an open finding is dismissed; nothing was changed.",
            as_json=as_json,
        )
    try:
        updated = fd.dismiss_many(folder, [(target.id, text) for target, text in targets])
    except (fd.FindingError, store.StoreError) as exc:
        _fail(str(exc), as_json=as_json)
    runner.write(folder)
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


def post(
    run_ref: str = RUN,
    finding: list[str] = typer.Option(
        None, "--finding", "-f", help="A finding to send; repeat for more. Default: every open one."
    ),
    as_markdown: bool = typer.Option(
        False, "--markdown", help="Print the findings as Markdown instead of posting them."
    ),
    as_json: bool = JSON,
    confirm: str | None = None,
    mark_undelivered: str | None = typer.Option(
        None,
        "--mark-undelivered",
        help="Record that an uncertain attempt was verified absent on the PR. Sends nothing.",
    ),
) -> None:
    """Preview a PR review. Repeat with --confirm DIGEST to post."""
    root = _root()
    try:
        folder = store.find_run(root, run_ref)
        records.verify(folder)
        if mark_undelivered is not None:
            if confirm or finding or as_markdown:
                _fail("Verify a delivery separately from posting.", as_json=as_json)
            posting.mark_undelivered(folder, mark_undelivered, approved_via="--mark-undelivered")
            _out(
                as_json,
                {"run": folder.id, "posted": False, "undelivered": mark_undelivered},
                "Recorded as undelivered. Preview and approve any new post separately.",
            )
            return
        composed = posting.compose(root, folder, list(finding or []), local=as_markdown)
        if composed.closed and composed.destination and not as_markdown:
            raise posting.PostError("Only open findings can be posted. Preview a new selection.")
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
    if confirm != composed.digest:
        stale = confirm is not None
        error = "Confirmation does not match the current preview. Nothing was posted."
        _out(
            as_json,
            {**described, "posted": False, **({"error": error} if stale else {})},
            (error + "\n" if stale else "")
            + posting.preview(composed)
            + f"\nUse --confirm {composed.digest} to post.",
        )
        if stale:
            raise typer.Exit(EXIT_NOT_APPROVED)
        return
    try:
        url = posting.send(root, folder, composed, approved_via="--confirm")
    except posting.PostError as exc:
        _fail(str(exc), as_json=as_json)
    _out(as_json, {**described, "posted": True, "url": url}, f"Posted to {composed.where}: {url}")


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
        except (fd.FindingError, store.StoreError) as exc:
            _fail(str(exc), as_json=as_json)
    runner.write(folder)
    _out(
        as_json,
        _one_or_many(updated, findings, from_file),
        "\n".join(
            f"Noted on {item.id}. It stays {item.status} until a check finds evidence."
            for item in updated
        ),
    )


# -- the host ------------------------------------------------------------------------


def setup(
    as_json: bool = JSON,
    check_only: bool = typer.Option(
        False, "--check", help="Check prerequisites without installing skills."
    ),
    accounts: bool = typer.Option(
        False, "--accounts", help="Also query supported account and GitHub sign-in signals."
    ),
    skip_checks: bool = typer.Option(False, "--skip-checks", hidden=True),
    preview: bool = typer.Option(False, "--preview", help="Show planned changes without writing."),
    skill_only: bool = typer.Option(False, "--skill-only", hidden=True),
    remove_rules: bool = typer.Option(
        False, "--remove-rules", help="Remove legacy Comitia rules and hooks."
    ),
    target_host: str = typer.Option(
        "all", "--host",
        help="Target claude, codex, antigravity (antigravity-cli / agy), cursor, grok, or all."
    ),
    force: bool = typer.Option(
        False, "--force", help="Replace a differing skill."
    ),
) -> None:
    """Check prerequisites and install the discuss skill, or remove legacy rules."""
    root = _root()
    if target_host in ("antigravity-cli", "agy"):
        target_host = "antigravity"
    if target_host != "all" and target_host not in host.HOSTS:
        _fail(f"Unknown host {target_host!r}. Choose from: {', '.join(host.HOSTS)}, all.",
              as_json=as_json)
    if check_only and (remove_rules or force or preview):
        _fail("Use --check without --remove-rules, --force or --preview.", as_json=as_json)
    if (check_only or accounts) and (skip_checks or remove_rules):
        _fail("Prerequisite checks are disabled for this operation.", as_json=as_json)
    diagnostics: dict[str, Any] = {}
    summary = ""
    if not remove_rules and not skip_checks:
        report, summary = host.prerequisites(root, accounts=accounts, versions=check_only)
        if check_only:
            _out(as_json, report, summary)
            if "error" in report:
                raise typer.Exit(EXIT_ERROR)
            return
        diagnostics["prerequisites"] = report
    targets = host.HOSTS if target_host == "all" else (target_host,)
    try:
        if remove_rules:
            changes = host.remove_rules(root, targets, preview=preview)
        else:
            changes = host.setup_skills(root, targets, force=force, preview=preview)
    except (host.HostError, OSError, RuntimeError) as exc:
        _fail(str(exc), as_json=as_json)
    unchanged = "No legacy rules found." if remove_rules else "Already set up; nothing changed."
    text = "\n".join(f"- {change}" for change in changes) or unchanged
    if preview:
        text = "Preview only. No files written.\n" + text
    if summary:
        text = f"{summary}\n\n{text}"
    _out(as_json, {"project": str(root), "changes": changes, "preview": preview,
                   "skill_only": not remove_rules, **diagnostics}, text)


def hook(dialect: str = typer.Argument("", help="Legacy host hook dialect.")) -> None:
    """Compatibility for old installations. Remove with comitia setup --remove-rules."""
    sys.stdin.read()
    if dialect == "cursor":
        typer.echo("{}")


def ui(
    port: int = typer.Option(0, "--port", help="The port to listen on; any free one by default."),
    no_open: bool = typer.Option(False, "--no-open", help="Do not open the browser."),
) -> None:
    """Open the page: start reviews, watch them, read reports, edit recipes."""
    from comitia import web

    interactive = sys.stdout is not None and sys.stdout.isatty() and _interactive()
    service = web.Service(_root(), can_approve=True)
    try:
        server = web.serve(service, port=port)
    except OSError as exc:
        _fail(f"Could not listen on port {port}: {exc}")
    typer.echo(f"comitia for {service.root}\n  {server.url()}\nCtrl+C stops it.")
    if interactive and not no_open:
        import webbrowser

        webbrowser.open(server.url())
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def _not_permitted(error: PermissionError) -> str:
    """What to do when comitia may not use a file, most often inside an agent's sandbox."""
    where = f"`{error.filename}`" if error.filename else "a file it needs"
    return (
        f"comitia was not allowed to use {where} ({error.strerror or error}). If an agent runs "
        "comitia inside its sandbox, have it run comitia outside the sandbox: comitia keeps "
        f"its records in {store.home()}, and the tools it starts need their own logins."
    )


def main() -> None:
    from comitia import commands

    try:
        commands.main()
    except PermissionError as error:
        message = _not_permitted(error)
        if "--json" in sys.argv[1:]:
            typer.echo(json.dumps({"error": message}, ensure_ascii=False))
        else:
            typer.echo(message, err=True)
        sys.exit(EXIT_ERROR)
