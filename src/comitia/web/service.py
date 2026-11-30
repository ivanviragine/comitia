"""What the page can ask for, as plain functions over a project.

The same rules as the command line apply. A run starts only from a plan this
service showed, unchanged since, and only when the page can speak for the
user. Under ``approval: strict`` that is when a person started ``comitia ui``
from their own terminal (``from_terminal``), so the access token reached only
them. Under ``host`` and ``none`` the host's own permission flow already let
``comitia ui`` start, as it lets any command, so the page approves too
(``can_approve``), except a plan whose recipe tightens to ``strict``.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import yaml
from crossby import api
from crossby.api import RestrictionChannel

from comitia import (
    __version__,
    catalog,
    control,
    diffs,
    engine,
    host,
    posting,
    recipe,
    report,
    store,
)
from comitia import findings as fd
from comitia import plan as planning
from comitia.discussion.journal import EventType
from comitia.settings import Approval, SettingsError, effective_approval, load_settings

APPROVED_VIA = "the comitia page"
MAX_LISTED = 400
MAX_PREVIEW = 200_000
_SKIPPED_DIRS = frozenset({"node_modules", "__pycache__", "dist", "build", "target"})
# The companies the page offers for a recipe's `providers`; crossby names each one.
_COMPANIES = (
    "anthropic", "openai", "google", "xai", "github",
    "cursor", "opencode", "amazon", "microsoft", "openrouter",
)  # fmt: skip
_NOT_APPROVING = (
    "This page cannot approve anything: it was not started from a terminal, so it cannot "
    "tell that the request comes from you. Run `comitia ui` in your own terminal."
)


class ApiError(Exception):
    """A request the page made cannot be done; ``status`` is the HTTP status to answer with."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


def _clean(value: Any) -> Any:
    """A form's data without the blanks a form leaves behind."""
    if isinstance(value, dict):
        cleaned = {key: _clean(item) for key, item in value.items()}
        return {key: item for key, item in cleaned.items() if item not in (None, "", [], {})}
    if isinstance(value, list):
        return [_clean(item) for item in value]
    return value.strip() if isinstance(value, str) else value


class Service:
    def __init__(
        self,
        root: Path,
        *,
        can_approve: bool,
        from_terminal: bool | None = None,
        preflight: planning.Preflight = api.preflight,
        spawn: Callable[[store.RunFolder], None] = control.spawn_background,
        home: Path | None = None,
        env: Mapping[str, str] | None = None,
    ) -> None:
        self.root = root.resolve()
        self.can_approve = can_approve
        # Whether a person started the page from their own terminal: by default, whether it
        # can approve at all. Under `strict`, only then does its approval count.
        self.from_terminal = can_approve if from_terminal is None else from_terminal
        self._preflight = preflight
        self._spawn = spawn
        self._home = home
        self._env = env

    # -- the project ---------------------------------------------------------------

    def project(self) -> dict[str, Any]:
        skill = self.root / ".claude" / "skills" / host.SKILL_NAME / "SKILL.md"
        asks = host.project_asks(self.root, "run", env=self._env, home=self._home)
        return {
            "version": __version__,
            "root": str(self.root),
            "name": self.root.name,
            "store": str(store.project_store(self.root)),
            "can_approve": self.can_approve,
            "tools": catalog.tools(),
            "personas": catalog.personas(self.root),
            "skills": catalog.skills(self.root),
            "mcp": catalog.mcp(self.root),
            "companies": {company: api.company_name(company) for company in _COMPANIES},
            # Read-only is required of everyone; these are the ones a recipe may add.
            "channels": sorted(
                channel.value for channel in RestrictionChannel if channel not in planning.READ_ONLY
            ),
            "host": {
                "name": "Claude Code",
                "skill_installed": skill.is_file(),
                "asks_before_runs": asks,
                "on_path": host.on_path(),
                "install": host.INSTALL,
            },
        }

    def setup(self) -> dict[str, Any]:
        try:
            strict = load_settings(self.root).approval == "strict"
            changes = host.setup_claude(self.root, strict=strict)
        except (host.HostError, SettingsError) as exc:
            raise ApiError(400, str(exc)) from None
        warning = host.path_warning() if strict else None
        return {"changes": changes, "warnings": [warning] if warning else []}

    # -- recipes ---------------------------------------------------------------------

    def _describe(self, name: str, source: str, text: str) -> dict[str, Any]:
        entry: dict[str, Any] = {"name": name, "source": source, "error": None, "participants": []}
        try:
            parsed = recipe.parse(text, name=name)
        except recipe.RecipeError as exc:
            entry["error"] = str(exc)
            return entry
        entry["participants"] = [
            {
                "id": item.id,
                "tool": item.tool.value,
                "model": item.model,
                "effort": item.effort.value if item.effort else None,
            }
            for item in parsed.participants
        ]
        entry["isolated"] = parsed.isolated
        return entry

    def recipes(self) -> dict[str, Any]:
        own = recipe.own(self.root)
        rows = [
            self._describe(name, "project", path.read_text(encoding="utf-8"))
            for name, path in own.items()
        ]
        rows += [
            self._describe(name, "starter", text)
            for name, text in recipe.starters().items()
            if name not in own
        ]
        return {"recipes": rows}

    def _recipe_text(self, name: str) -> tuple[str, str]:
        path = recipe.own(self.root).get(name)
        if path is not None:
            return "project", path.read_text(encoding="utf-8")
        shipped = recipe.starters()
        if name in shipped:
            return "starter", shipped[name]
        raise ApiError(404, f"No recipe `{name}`.")

    def recipe(self, name: str) -> dict[str, Any]:
        source, text = self._recipe_text(name)
        return {"name": name, "source": source, **self.validate({"text": text})}

    def validate(self, payload: dict[str, Any]) -> dict[str, Any]:
        """A recipe from its YAML (``text``) or from the form (``recipe``), both ways round."""
        if isinstance(payload.get("recipe"), dict):
            text = yaml.safe_dump(_clean(payload["recipe"]), sort_keys=False, allow_unicode=True)
            from_form = True
        else:
            text = str(payload.get("text", ""))
            from_form = False
        try:
            parsed = recipe.parse(text, name="the recipe")
        except recipe.RecipeError as exc:
            return {"text": None if from_form else text, "recipe": None, "error": str(exc)}
        data = parsed.model_dump(mode="json")
        data["limits"]["turn_timeout"] = recipe.duration(parsed.limits.turn_timeout)
        data["require_blocked"] = sorted(data["require_blocked"])
        return {
            "text": recipe.render(parsed) if from_form else text,
            "recipe": data,
            "error": None,
        }

    def save_recipe(self, name: str, payload: dict[str, Any]) -> dict[str, Any]:
        checked = self.validate(payload)
        if checked["error"] or checked["text"] is None:
            raise ApiError(400, checked["error"] or "The recipe is empty.")
        if payload.get("new") and name in recipe.own(self.root):
            raise ApiError(409, f"A recipe named `{name}` already exists.")
        try:
            path = recipe.save(self.root, name, checked["text"])
        except recipe.RecipeError as exc:
            raise ApiError(400, str(exc)) from None
        return {"name": name, "path": str(path)}

    def delete_recipe(self, name: str) -> dict[str, Any]:
        try:
            recipe.delete(self.root, name)
        except recipe.RecipeError as exc:
            raise ApiError(404, str(exc)) from None
        return {"deleted": name}

    # -- the project's files, to choose material from -------------------------------------

    def _inside(self, relative: str) -> Path:
        candidate = (self.root / relative).resolve()
        if candidate != self.root and self.root not in candidate.parents:
            raise ApiError(400, "That path is outside the project.")
        return candidate

    def files(self, relative: str | None) -> dict[str, Any]:
        folder = self._inside(relative or "")
        if not folder.is_dir():
            raise ApiError(404, "No such folder in the project.")
        entries: list[dict[str, Any]] = []
        for path in sorted(folder.iterdir(), key=lambda item: (item.is_file(), item.name.lower())):
            if path.name.startswith(".") or path.name in _SKIPPED_DIRS:
                continue
            shown = path.relative_to(self.root).as_posix()
            if path.is_dir():
                entries.append({"name": path.name, "path": shown, "kind": "folder"})
            elif path.is_file():
                entries.append(
                    {"name": path.name, "path": shown, "kind": "file", "bytes": path.stat().st_size}
                )
            if len(entries) >= MAX_LISTED:
                break
        here = folder.relative_to(self.root).as_posix()
        here = "" if here == "." else here
        parent = None if not here else folder.parent.relative_to(self.root).as_posix()
        return {"path": here, "parent": "" if parent == "." else parent, "entries": entries}

    # -- the plan, and starting a run ------------------------------------------------------

    def _material(self, payload: dict[str, Any]) -> tuple[list[Path], list[str]]:
        """The files to review, and anything the user should know about them.

        Files must be inside the project. A pull request or a Git range is
        fetched now and saved as a diff in the store; starting a run fetches
        it again, and a diff that changed is a changed plan.
        """
        material = payload.get("material") or []
        if not isinstance(material, list):
            raise ApiError(400, "Material is a list of files.")
        paths = [self._inside(str(item)).relative_to(self.root) for item in material]
        warnings: list[str] = []
        revisions = str(payload.get("diff") or "").strip()
        number = payload.get("pr")
        try:
            if revisions:
                paths.append(diffs.from_range(self.root, revisions))
            if number not in (None, ""):
                if not str(number).strip().isdigit():
                    raise ApiError(400, "A pull request is given by its number.")
                paths.append(diffs.from_pull_request(self.root, int(number)))
                warning = diffs.pull_request_head(self.root, int(number))
                if warning:
                    warnings.append(warning)
        except diffs.DiffError as exc:
            raise ApiError(400, str(exc)) from None
        if not paths:
            raise ApiError(400, "Choose what to review: files, a pull request or a Git range.")
        return paths, warnings

    def _build(
        self, payload: dict[str, Any], paths: list[Path] | None = None
    ) -> tuple[planning.Plan, planning.Inputs]:
        name = str(payload.get("recipe") or "").strip()
        if not name:
            raise ApiError(400, "Choose a recipe.")
        if paths is None:
            paths, _warnings = self._material(payload)
        goal = str(payload.get("goal") or "").strip() or None
        prior = str(payload.get("prior") or "").strip() or None
        try:
            loaded = recipe.load(self.root, name)
            return planning.build(
                self.root,
                loaded,
                paths,
                goal=goal,
                prior=prior,
                preflight=self._preflight,
                env=self._env,
                home=self._home,
            )
        except (recipe.RecipeError, planning.PlanError, store.StoreError, fd.FindingError) as exc:
            raise ApiError(400, str(exc)) from None

    def _names(self, plan: planning.Plan) -> dict[str, str]:
        keys = {company for seat in plan.seats for company in seat.companies}
        keys |= {seat.family for seat in plan.seats if seat.family}
        keys |= set(plan.providers or [])
        return {key: api.company_name(key) for key in sorted(keys)}

    def check(self, payload: dict[str, Any]) -> dict[str, Any]:
        """The plan a run would follow. Starts no agent; remembers that it was shown."""
        paths, warnings = self._material(payload)
        plan, inputs = self._build(payload, paths)
        if not plan.refusals:
            store.record_shown(self.root, plan.plan_id)
        return {
            "plan": plan.dump(),
            "warnings": warnings,
            # A fetched diff is not a file the user can open, so the plan shows it.
            "previews": {
                item.path: inputs.material[item.copy_name][:MAX_PREVIEW]
                for item in plan.material
                if diffs.source(self.root, item.path)
            },
            "instructions": inputs.instructions,
            "names": self._names(plan),
            "can_approve": self.can_approve,
        }

    def start(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Run exactly the plan the page showed, on the user's approval."""
        if not self.can_approve:
            raise ApiError(403, _NOT_APPROVING)
        shown = str(payload.get("plan_id") or "")
        plan, inputs = self._build(payload)
        if plan.refusals:
            raise ApiError(409, "This plan is refused: " + " ".join(plan.refusals))
        if shown != plan.plan_id:
            raise ApiError(
                409,
                f"The plan changed since it was shown (it is now {plan.plan_id}), so the "
                "approval no longer holds. Look at the new plan and approve it again.",
            )
        if not store.was_shown(self.root, shown):
            raise ApiError(409, f"Plan {shown} was never shown in this project.")
        via = self._approved_via(plan.approval)
        folder = engine.prepare(self.root, plan, inputs)
        folder.update_state(approved_via=via, approval=plan.approval)
        self._spawn(folder)
        return {"run": folder.id}

    def _approved_via(self, approval: Approval) -> str:
        """How the page approves under ``approval``; an error when it cannot.

        Under ``strict`` only a page a person started from their own terminal approves.
        """
        if not self.can_approve or (approval == "strict" and not self.from_terminal):
            raise ApiError(403, _NOT_APPROVING)
        return APPROVED_VIA if approval == "strict" else f"the page (approval: {approval})"

    def _project_approval(self) -> Approval:
        try:
            return load_settings(self.root).approval
        except SettingsError as exc:
            raise ApiError(400, str(exc)) from None

    def _lineage(self, folder: store.RunFolder) -> list[int]:
        """The runs ``folder`` checked against, nearest first: its prior, that one's, ..."""
        chain: list[int] = []
        current: store.RunFolder | None = folder
        while current is not None:
            prior = store.read_json(current.plan).get("prior")
            if not isinstance(prior, int) or prior in chain:
                break
            chain.append(prior)
            following = store.RunFolder(self.root, prior)
            current = following if following.exists() else None
        return chain

    def _side(self, folder: store.RunFolder) -> dict[str, Any]:
        """One run as the comparison shows it."""
        plan = planning.Plan.model_validate(store.read_json(folder.plan))
        state = folder.read_state()
        side: dict[str, Any] = {
            "run": folder.id,
            "recipe": plan.recipe,
            "talk": planning.describe_format(plan),
            "material": [item.path for item in plan.material],
            "prior": plan.prior,
            "status": control.current_status(state),
            "started": state.get("started"),
            "ended": state.get("ended"),
            "participants": [
                {"id": seat.id, "model": planning.seat_label(seat), "family": seat.family}
                for seat in plan.participants
            ],
            "sessions": None,
            "counts": None,
            "findings": [],
        }
        if folder.findings.is_file():
            try:
                built = report.build(folder)
            except (fd.FindingError, store.StoreError):
                return side
            side.update(
                participants=[
                    {
                        "id": seat["id"],
                        "model": seat["model"] or f"{seat['tool']} default",
                        "family": seat["family"],
                    }
                    for seat in built["participants"]
                ],
                sessions=built["sessions"],
                counts=built["counts"],
                findings=[
                    {
                        "id": item["id"],
                        "title": item["title"],
                        "severity": item["severity"],
                        "status": item["status"],
                        "new": item["new"],
                    }
                    for item in built["findings"]
                ],
            )
        return side

    def compare(self, first: str, second: str) -> dict[str, Any]:
        """Two runs side by side, and each finding's status in both when one checks the other.

        A finding keeps its ID only along a line of check-agains, so findings are matched
        by ID only when one run is in the other's line; otherwise they are listed apart.
        """
        older, newer = sorted((self._run(first), self._run(second)), key=lambda run: run.id)
        sides = [self._side(older), self._side(newer)]
        related = older.id in self._lineage(newer)
        rows: list[dict[str, Any]] = []
        if related:
            before = {item["id"]: item for item in sides[0]["findings"]}
            after = {item["id"]: item for item in sides[1]["findings"]}

            def where(item: dict[str, Any] | None) -> str:
                if item is None:
                    return "absent"
                return "new" if item["new"] and item["status"] == "open" else str(item["status"])

            def number(finding_id: str) -> int:
                digits = finding_id[1:]
                return int(digits) if digits.isdigit() else 0

            for finding_id in sorted(before.keys() | after.keys(), key=number):
                item = after.get(finding_id) or before[finding_id]
                rows.append(
                    {
                        "id": finding_id,
                        "title": item["title"],
                        "severity": item["severity"],
                        "first": where(before.get(finding_id)),
                        "second": where(after.get(finding_id)),
                    }
                )
        return {"runs": sides, "related": related, "rows": rows}

    def _resumption(self, folder: store.RunFolder) -> tuple[engine.Remaining, planning.Recheck]:
        why = engine.resumable(folder)
        if why is not None:
            raise ApiError(409, why)
        plan = planning.Plan.model_validate(store.read_json(folder.plan))
        inputs = planning.Inputs.model_validate(store.read_json(folder.inputs))
        try:
            checked = planning.recheck(
                plan, inputs, preflight=self._preflight, env=self._env, home=self._home
            )
            return engine.remaining(folder), checked
        except (planning.PlanError, store.StoreError, ValueError) as exc:
            raise ApiError(409, f"Run {folder.id} cannot be resumed: {exc}") from None

    def resumption(self, reference: str) -> dict[str, Any]:
        """What resuming a stopped run would keep and run. Starts no agent."""
        left, checked = self._resumption(self._run(reference))
        return {
            "kept": left.kept,
            "todo": left.todo,
            "max_sessions": left.max_sessions,
            "refusals": checked.refusals,
            "changes": checked.changes,
            "can_approve": self.can_approve,
        }

    def resume(self, reference: str) -> dict[str, Any]:
        """Resume a stopped run on the user's approval, if its plan still holds."""
        if not self.can_approve:
            raise ApiError(403, _NOT_APPROVING)
        folder = self._run(reference)
        _left, checked = self._resumption(folder)
        if checked.refusals:
            raise ApiError(409, "The plan no longer holds: " + " ".join(checked.refusals))
        # As on the command line: the stricter of the run's plan and the project now.
        planned = planning.Plan.model_validate(store.read_json(folder.plan)).approval
        via = self._approved_via(effective_approval(self._project_approval(), planned))
        try:
            engine.claim_resume(folder, via, checked.changes)
        except engine.ResumeError as exc:
            raise ApiError(409, str(exc)) from None
        self._spawn(folder)
        return {"run": folder.id}

    # -- runs ----------------------------------------------------------------------------

    def runs(self) -> dict[str, Any]:
        return {"runs": list(reversed(control.list_runs(self.root)))}

    def _run(self, reference: str) -> store.RunFolder:
        try:
            return store.find_run(self.root, reference)
        except store.StoreError as exc:
            raise ApiError(404, str(exc)) from None

    @staticmethod
    def _instructions(folder: store.RunFolder) -> dict[str, str]:
        """What each participant of a run was told, as captured when its plan was built."""
        try:
            return planning.Inputs.model_validate(store.read_json(folder.inputs)).instructions
        except (OSError, ValueError):
            return {}

    def run(self, reference: str) -> dict[str, Any]:
        folder = self._run(reference)
        plan = planning.Plan.model_validate(store.read_json(folder.plan))
        state = folder.read_state()
        data: dict[str, Any] = control.status(folder)
        data.update(
            started=state.get("started"),
            ended=state.get("ended"),
            approved_via=state.get("approved_via"),
            plan=plan.dump(),
            sources={
                item.path: origin
                for item in plan.material
                if (origin := diffs.source(self.root, item.path))
            },
            instructions=self._instructions(folder),
            names=self._names(plan),
            activity=self._activity(folder),
            posts=posting.posts(folder),
            report=None,
            can_approve=self.can_approve,
        )
        if folder.findings.is_file():
            try:
                data["report"] = report.build(folder)
            except (fd.FindingError, store.StoreError) as exc:
                data["reason"] = data["reason"] or str(exc)
        return data

    def _activity(self, folder: store.RunFolder) -> list[dict[str, Any]]:
        rows = []
        for event in store.read_events(folder.events):
            if event.type is EventType.TURN_STARTED:
                what = "started"
            elif event.type is EventType.TURN_FINISHED:
                what = str(event.data.get("status"))
            else:
                continue
            rows.append(
                {
                    "at": event.ts.isoformat(timespec="seconds"),
                    "what": what,
                    "participant": event.data.get("participant"),
                    "phase": event.data.get("phase"),
                    "turn": event.data.get("turn"),
                    "seconds": round(event.data.get("duration_seconds") or 0),
                    "error": event.data.get("error"),
                }
            )
        return rows

    def turn(self, reference: str, turn_id: str) -> dict[str, Any]:
        found = store.turns(self._run(reference)).get(turn_id)
        if found is None:
            raise ApiError(404, "This turn's text is not available.")
        return {
            key: found.get(key)
            for key in ("turn", "participant", "phase", "tool", "model", "effort", "text")
        }

    def material(self, reference: str) -> dict[str, Any]:
        """The run's own copy of what it reviewed."""
        folder = self._run(reference)
        plan = store.read_json(folder.plan)
        return {
            "files": [
                {
                    "path": item["path"],
                    "text": (folder.material / item["copy_name"]).read_text(encoding="utf-8"),
                }
                for item in plan["material"]
            ]
        }

    def stop(self, reference: str) -> dict[str, Any]:
        folder = self._run(reference)
        try:
            control.stop(folder)
        except control.ControlError as exc:
            raise ApiError(409, str(exc)) from None
        return {"run": folder.id, "stopping": True}

    # -- sending findings out ----------------------------------------------------------

    def _composed(
        self, reference: str, payload: dict[str, Any]
    ) -> tuple[store.RunFolder, posting.Post]:
        folder = self._run(reference)
        wanted = payload.get("findings")
        if wanted is not None and not (
            isinstance(wanted, list) and all(isinstance(item, str) for item in wanted)
        ):
            raise ApiError(400, "Name the findings to post as a list.")
        try:
            return folder, posting.compose(self.root, folder, wanted)
        except posting.PostError as exc:
            raise ApiError(400, str(exc)) from None

    def post_preview(self, reference: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Exactly what posting this run would send; sends nothing."""
        _folder, post = self._composed(reference, payload)
        return {
            "run": post.run,
            "to": post.where,
            "pr": post.destination["pr"] if post.destination else None,
            "digest": post.digest,
            "findings": list(post.findings),
            "body": post.body,
            "comments": [vars(item) for item in post.comments],
            "warnings": list(post.warnings),
            "markdown": posting.markdown(post),
            "can_approve": self.can_approve,
        }

    def post(self, reference: str, payload: dict[str, Any]) -> dict[str, Any]:
        if not self.can_approve:
            raise ApiError(403, _NOT_APPROVING)
        folder, post = self._composed(reference, payload)
        if post.digest != payload.get("digest"):
            raise ApiError(409, "The post changed since it was shown. Look at it again.")
        via = self._approved_via(self._project_approval())
        try:
            url = posting.send(self.root, folder, post, approved_via=via)
        except posting.PostError as exc:
            raise ApiError(502, str(exc)) from None
        return {"run": folder.id, "to": post.where, "url": url}

    # -- the author's word on findings ---------------------------------------------------

    def dismiss(self, reference: str, finding: str, payload: dict[str, Any]) -> dict[str, Any]:
        if not self.can_approve:
            raise ApiError(403, _NOT_APPROVING)
        self._approved_via(self._project_approval())
        folder = self._run(reference)
        try:
            updated = fd.dismiss(folder, finding, str(payload.get("note") or ""))
        except fd.FindingError as exc:
            raise ApiError(400, str(exc)) from None
        report.write(folder)
        return {"finding": updated.model_dump(mode="json")}

    def note(self, reference: str, finding: str, payload: dict[str, Any]) -> dict[str, Any]:
        folder = self._run(reference)
        try:
            updated = fd.note(folder, finding, str(payload.get("text") or ""))
        except fd.FindingError as exc:
            raise ApiError(400, str(exc)) from None
        report.write(folder)
        return {"finding": updated.model_dump(mode="json")}
