"""The comitia command line: the contract an agent's skill, or a person, drives.

Every command supports ``--json``. Exit codes: 0 success or partial work,
1 an error, failed run or partial run with no committed call, 2 the plan is refused,
3 the run was not approved.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any, NoReturn

import typer

from comitia import control, diffs, host, posting, recipe, records, runner, store
from comitia import findings as fd
from comitia.settings import Approval, SettingsError, effective_approval, load_settings

recipe_app = typer.Typer(no_args_is_help=True, help="Recipes: who discusses and how.")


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
    return host.interactive_terminal()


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


def _approval_policy(root: Path, *, as_json: bool) -> Approval:
    """The project's approval policy, for a command with no plan of its own."""
    try:
        return load_settings(root).approval
    except SettingsError as exc:
        _fail(str(exc), as_json=as_json)


def _approve(
    root: Path,
    command: str,
    question: str,
    *,
    as_json: bool,
    approval: Approval,
    preview: Callable[[], str] | None = None,
) -> str:
    """Get approval as the policy says, or refuse; returns how it was given.

    ``none``: nobody is asked. ``host``: the user's terminal asks; under a coding agent,
    the host's own permission flow already decided, in whatever mode the user set.
    ``strict``: only the user's own prompt counts, this terminal or a host's explicit
    ``ask`` rule, and everything that could get around that rule is refused.
    """
    if approval == "none":
        return "approval: none (.comitia.yml)"
    if reason := host.grok_approval_refusal(command):
        _fail(reason, code=EXIT_NOT_APPROVED, as_json=as_json)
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
    if approval == "host":
        if host.under_agent():
            # An unreadable parent also makes under_agent() return True.
            agent = host.agent_name()
            if agent is None:
                _fail(
                    "Cannot verify host approval. "
                    "Use a terminal with readable process information or a recognized host.",
                    code=EXIT_NOT_APPROVED,
                    as_json=as_json,
                )
            return f"the host's own permission flow ({agent})"
        _fail(
            f"Nobody here can approve `comitia {command}`: no terminal and no coding agent. "
            "Set `approval: none` in .comitia.yml to run unattended.",
            code=EXIT_NOT_APPROVED,
            as_json=as_json,
        )
    # The command as given, so a host's rules judge exactly what is about to run.
    reason = host.refusal(root, command, invocation=[host.COMMAND, *sys.argv[1:]])
    if reason is None:
        return host.approved_via()
    _fail(reason, code=EXIT_NOT_APPROVED, as_json=as_json)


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
            keys = ("name", "source", "format", "primary_type", "tools", "missing",
                    "human", "flexible", "mcp")
            summary.append({key: row[key] for key in keys})
            tools = ", ".join(row["tools"]) or "human"
            description = f"{row['name']} · {row['primary_type']} · {tools}"
            if row["missing"]:
                description += " · missing " + ", ".join(row["missing"])
            lines.append(description)
        result["details"] = summary
        result["invalid"] = invalid
    if warning:
        lines.append(warning)
        result["warning"] = warning
    _out(as_json, result, "\n".join(lines))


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
        f"{row['status']:<9} {row['started'] or ''}"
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
    if empty:
        _fail(f"{', '.join(empty)}: give a text for each; nothing was changed.", as_json=as_json)
    return found


FINDINGS = typer.Argument(None, metavar="FINDING...", help="One or more finding IDs, e.g. F3.")
FROM_FILE = typer.Option(
    None, "--from-file", help="A file of `ID: text` lines, one per finding, instead."
)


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
        approval=effective_approval(
            _approval_policy(root, as_json=as_json), records.saved_approval(folder)
        ),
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
    """Post a run's findings on the pull request it reviewed, with the user's approval."""
    root = _root()
    try:
        folder = store.find_run(root, run_ref)
        records.verify(folder)
        if mark_undelivered is not None:
            if confirm or finding or as_markdown:
                _fail("Verify a delivery separately from posting.", as_json=as_json)
            via = _approve(
                root,
                "post",
                f"Verified attempt {mark_undelivered} absent on the PR?",
                as_json=as_json,
                approval=effective_approval(
                    _approval_policy(root, as_json=as_json), records.saved_approval(folder)
                ),
            )
            posting.mark_undelivered(folder, mark_undelivered, approved_via=via)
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
    policy = effective_approval(
        _approval_policy(root, as_json=as_json), records.saved_approval(folder)
    )
    if not as_json and (policy == "none" or not _interactive()):
        typer.echo(posting.preview(composed) + "\n")
    via = _approve(
        root,
        "post",
        f"Post this review of {len(composed.findings)} findings to {composed.where}?",
        as_json=as_json,
        approval=policy,
        preview=lambda: posting.preview(composed),
    )
    try:
        url = posting.send(root, folder, composed, approved_via=via)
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
    preview: bool = typer.Option(False, "--preview", help="Show planned changes without writing."),
    skill_only: bool = typer.Option(False, "--skill-only", help="Write only the discussion skill."),
    target_host: str = typer.Option(
        "all", "--host",
        help="Target claude, codex, antigravity (antigravity-cli / agy), cursor, grok, or all."
    ),
    force: bool = typer.Option(
        False, "--force", help="Replace a differing skill with --skill-only."
    ),
) -> None:
    """Install the discuss skill and optionally configure host approvals."""
    root = _root()
    if target_host == "antigravity-cli":
        target_host = "antigravity"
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
            changes = host.setup_skills(root, targets, force=force, preview=preview)
        except host.HostError as exc:
            _fail(str(exc), as_json=as_json)
        text = "\n".join(f"- {change}" for change in changes) or "Already set up; nothing changed."
        info = {"project": str(root), "changes": changes, "skill_only": True}
        if preview:
            info["preview"] = True
            text = "Preview only. No files written.\n" + text
        _out(as_json, info, text)
        return
    if force:
        _fail("--force requires --skill-only.", as_json=as_json)

    approval = _approval_policy(root, as_json=as_json)
    strict = approval == "strict"
    try:
        changes = [
            change for target in targets
            for change in installers[target](root, strict=strict, preview=preview)
        ]
    except PermissionError as exc:
        _fail(_not_permitted(exc), as_json=as_json)
    except (host.HostError, OSError, RuntimeError) as exc:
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
    data: dict[str, Any] = {
        "project": str(root),
        "changes": changes,
        "warnings": [warning] if warning else [],
        "approval": approval,
        "note": note,
    }
    if preview:
        data["preview"] = True
        text = "Preview only. No files written.\n" + text
    _out(as_json, data, text)


def _setup_note(approval: Approval) -> str:
    """What `setup` says when it installs no approval rules or hooks."""
    if approval == "none":
        return (
            "approval is `none`. Comitia permits unattended runs unless a recipe or saved "
            "input requires approval. Existing host rules still apply."
        )
    return (
        f"approval is `{approval}`: comitia follows your host's own permission settings. "
        "For a prompt before every run, add a rule in your host, or set `approval: strict` "
        "in .comitia.yml and run `comitia setup` again."
    )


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


def ui(
    port: int = typer.Option(0, "--port", help="The port to listen on; any free one by default."),
    no_open: bool = typer.Option(False, "--no-open", help="Do not open the browser."),
) -> None:
    """Open the page: start reviews, watch them, read reports, edit recipes."""
    from comitia import web

    # The UI prints its approval-capable URL to stdout. Keep requiring that
    # stream to be a terminal even when CLI prompts can go to stderr.
    interactive = sys.stdout is not None and sys.stdout.isatty() and _interactive()
    root = _root()
    # Under `host` and `none` the host let `comitia ui` start, as it lets any command.
    policy = _approval_policy(root, as_json=False)
    can_approve = (
        interactive
        or policy == "none"
        or (
            policy == "host"
            and host.agent_name() is not None
            and not host.grok_approval_refusal("ui")
        )
    )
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
