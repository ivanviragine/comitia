"""What the page can ask for, as plain functions over a project."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import ExitStack
from dataclasses import replace
from difflib import unified_diff
from pathlib import Path
from threading import Lock
from time import monotonic, sleep
from typing import Any, TypeVar

import yaml
from crossby import api
from crossby.api import AIToolID, RestrictionChannel
from pydantic import ValidationError

from comitia import (
    __version__,
    catalog,
    contract,
    control,
    diffs,
    host,
    inspection,
    locking,
    posting,
    recipe,
    records,
    runner,
    service,
    standin,
    store,
)
from comitia import findings as fd
from comitia import plan as planning
from comitia.settings import Approval, SettingsError, effective_approval, load_settings
from comitia.web import chat, drafts
from comitia.web.exchange import discussion_preset, live_turns

APPROVED_VIA = "the comitia page"
MAX_LISTED = 400
MAX_PREVIEW = 200_000
_SKIPPED_DIRS = frozenset({"node_modules", "__pycache__", "dist", "build", "target"})
_NOT_APPROVING = "This page is read-only."


T = TypeVar("T")
BUSY_SECONDS = 10


class ApiError(Exception):
    """A request the page made cannot be done; ``status`` is the HTTP status to answer with."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


def _when_free(work: Callable[[], T]) -> T:
    """A worker says whose turn it is just before it lets go of the run. Wait for that."""
    deadline = monotonic() + BUSY_SECONDS
    while True:
        try:
            return work()
        except locking.BusyError:
            if monotonic() >= deadline:
                raise ApiError(409, "This run is busy. Try again in a moment.") from None
            sleep(0.05)


class Service:
    def __init__(
        self,
        root: Path,
        *,
        can_approve: bool,
        preflight: planning.Preflight = api.preflight,
        spawn: Callable[[store.RunFolder], None] = control.spawn_background,
        home: Path | None = None,
        env: Mapping[str, str] | None = None,
    ) -> None:
        self.root = root.resolve()
        self.can_approve = can_approve
        self._preflight = preflight
        self._spawn = spawn
        self._home = home
        self._env = env
        self._discovery = Lock()
        self._setup_check = Lock()

    # -- the project ---------------------------------------------------------------

    def workspace(self) -> dict[str, Any]:
        """Sidebar identity and permissions, without inspecting the editor or host setup."""
        return {
            "root": str(self.root),
            "name": self.root.name,
            "can_approve": self.can_approve,
        }

    def project(self, *, include_tools: bool = True) -> dict[str, Any]:
        if not include_tools:
            return self._project_info(include_catalog=False)
        # A browser timeout cannot interrupt a filesystem read. Never pile up more
        # scans of the same project when someone retries or opens another tab.
        if not self._discovery.acquire(timeout=1):
            raise ApiError(503, "Recipe discovery is still running. Try again shortly.")
        try:
            return self._project_info(include_catalog=True)
        finally:
            self._discovery.release()

    def _project_info(self, *, include_catalog: bool) -> dict[str, Any]:
        skill = self.root / ".claude" / "skills" / host.SKILL_NAME / "SKILL.md"
        try:
            installed = skill.is_file() and skill.read_bytes() == host.skill_text().encode()
        except OSError:
            installed = False
        approval = self._project_approval()
        return {
            "version": __version__,
            "root": str(self.root),
            "name": self.root.name,
            "store": str(store.project_store(self.root)),
            "can_approve": self.can_approve,
            "approval": approval,
            "tools": catalog.tools(self.root, env=self._env, home=self._home)
            if include_catalog
            else [],
            "personas": catalog.personas(self.root) if include_catalog else [],
            "skills": catalog.skills(self.root) if include_catalog else [],
            "mcp": catalog.mcp(self.root) if include_catalog else [],
            "companies": {company: api.company_name(company) for company in api.COMPANIES},
            # Read-only is required of everyone; these are the ones a recipe may add.
            "always_blocked": sorted(channel.value for channel in planning.READ_ONLY),
            "channels": sorted(
                channel.value for channel in RestrictionChannel if channel not in planning.READ_ONLY
            ),
            "host": {
                "name": "Claude Code",
                "skill_installed": installed,
                "on_path": host.on_path(),
                "install": host.INSTALL,
                "install_help": host.INSTALL_HELP,
            },
        }

    def check_setup(self) -> dict[str, Any]:
        """Inspect local tools only on request, independently of skill installation."""
        if not self._setup_check.acquire(blocking=False):
            raise ApiError(503, "A prerequisite check is already running. Try again shortly.")
        try:
            report, _ = host.prerequisites(self.root, accounts=False)
            if "error" in report:
                raise ApiError(503, report["error"])
            return report
        finally:
            self._setup_check.release()

    def setup(self, *, preview: bool = False) -> dict[str, Any]:
        try:
            changes = host.setup_skills(self.root, ["claude"], force=False, preview=preview)
        except host.HostError as exc:
            raise ApiError(400, str(exc)) from None
        return {"changes": changes, "warnings": []}

    # -- recipes ---------------------------------------------------------------------

    def _describe(self, name: str, source: str, text: str) -> dict[str, Any]:
        entry: dict[str, Any] = {"name": name, "source": source, "error": None, "participants": []}
        try:
            spec = contract.parse(text)
        except (ValueError, yaml.YAMLError) as exc:
            entry["error"] = str(exc)
            return entry
        entry["description"] = spec.description
        entry["participants"] = [
            dict(
                id=k,
                tool=r.tool.value if r.tool else "human",
                model=r.model,
                effort=r.effort,
                icon=r.icon,
            )
            for k, r in spec.roles.items()
        ]
        roles = list(spec.roles.values())
        if spec.synthesizer:
            roles.append(spec.synthesizer)
        tools = sorted({t for options in standin.choices(spec).values() for t in options})
        entry["tools"] = [t.value for t in tools]
        try:
            missing = sorted({t for options in standin.vacant(spec).values() for t in options})
            entry["missing"] = [t.value for t in missing]
            entry["missing_names"] = [standin.name(t) for t in missing]
            other = standin.suggest(spec) if missing else None
            entry["stand_in"] = other and {"tool": other.value, "name": standin.name(other)}
        except (OSError, ValueError, RuntimeError):
            entry["error"] = "Could not inspect the configured tools."
            return entry
        entry["format"] = spec.exchange.type
        entry["primary_type"] = spec.outputs[spec.primary].type
        entry["human"] = any(r.human for r in roles)
        entry["mcp"] = any(r.mcp for r in roles)
        entry["flexible"] = any(r.capacity_candidates for r in roles)
        entry["outputs"] = list(spec.outputs)
        entry["discussion"] = discussion_preset(spec)
        entry["lead"] = spec.lead_id
        entry["conversation"] = spec.conversation
        entry["chair"] = bool(
            spec.exchange.type == "panel" and spec.lead_id and spec.roles[spec.lead_id].human
        )
        return entry

    def _catalog(self) -> tuple[dict[str, Path], str | None]:
        try:
            return drafts.project_files(self.root), None
        except drafts.LinkedDirectoryError as exc:
            # Do not follow a symlink or junction, even to discover overrides.
            return {}, str(exc)
        except (OSError, recipe.RecipeError) as exc:
            raise ApiError(400, str(exc)) from None

    def recipes(self) -> dict[str, Any]:
        own, warning = self._catalog()
        rows = []
        for name, path in own.items():
            try:
                rows.append(self._describe(name, "project", drafts.read(path)))
            except (OSError, recipe.RecipeError, UnicodeError) as exc:
                rows.append(
                    {"name": name, "source": "project", "participants": [], "error": str(exc)}
                )
        rows += [
            self._describe(name, "builtin", text)
            for name, text in recipe.builtins().items()
            if name not in own
        ]
        return {"recipes": rows, "warning": warning}

    def _recipe_text(self, name: str) -> tuple[str, str, str | None]:
        own, warning = self._catalog()
        try:
            path = own.get(name)
            if path is not None:
                return "project", drafts.read(path), path.name
        except (OSError, recipe.RecipeError, UnicodeError) as exc:
            raise ApiError(400, str(exc)) from None
        shipped = recipe.builtins()
        if name in shipped:
            return "builtin", shipped[name], None
        if warning:
            raise ApiError(400, warning)
        raise ApiError(404, f"No recipe `{name}`.")

    def recipe(self, name: str) -> dict[str, Any]:
        source, text, filename = self._recipe_text(name)
        return {
            "name": name,
            "source": source,
            "revision": drafts.revision(text, filename),
            **self.validate({"text": text}),
        }

    def validate(self, payload: dict[str, Any]) -> dict[str, Any]:
        """A recipe from its YAML (``text``) or from the form (``recipe``), both ways round."""
        given = payload.get("recipe")
        text = str(payload.get("text", ""))
        location: tuple[str | int, ...] = ()
        try:
            spec = (
                contract.Recipe.model_validate(given) if given is not None else contract.parse(text)
            )
            rendered = contract.render(spec) if given is not None else text
            parsed = spec.model_dump(mode="json", exclude_defaults=True, exclude={"providers"})
            error = None
        except (ValueError, yaml.YAMLError) as exc:
            parsed = None
            if isinstance(exc, ValidationError) and exc.error_count():
                location = exc.errors()[0]["loc"]
            error = str(exc)
            rendered = yaml.safe_dump(given, sort_keys=False) if given is not None else text
        original = payload.get("original")
        diff = ""
        if isinstance(original, str):
            diff = "".join(
                unified_diff(
                    original.splitlines(True),
                    rendered.splitlines(True),
                    fromfile="Draft",
                    tofile="Normalized",
                )
            )
        return {
            "text": rendered,
            "diff": diff,
            "recipe": parsed,
            "error": error,
            "location": location,
            "flow": drafts.flow(spec) if parsed is not None else [],
        }

    def _edit_recipe(self, name: str, payload: dict[str, Any], text: str | None) -> Path:
        try:
            return drafts.edit(self.root, name, payload, text)
        except drafts.Conflict as exc:
            raise ApiError(409, str(exc)) from None
        except (recipe.RecipeError, UnicodeError) as exc:
            raise ApiError(400, str(exc)) from None
        except OSError:
            raise ApiError(
                500, "Could not update the project recipe. Check file permissions."
            ) from None

    def save_recipe(self, name: str, payload: dict[str, Any]) -> dict[str, Any]:
        checked = self.validate(payload)
        if checked["error"] or checked["text"] is None:
            raise ApiError(400, checked["error"] or "The recipe is empty.")
        path = self._edit_recipe(name, payload, checked["text"])
        return {
            "name": name,
            "path": str(path),
            "revision": drafts.revision(checked["text"], path.name),
        }

    def delete_recipe(self, name: str, payload: dict[str, Any]) -> dict[str, Any]:
        self._edit_recipe(name, payload, None)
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
        if payload.get("about") is not None:
            paths.append(self._earlier(str(payload["about"])))
        revisions = str(payload.get("diff") or "").strip()
        number = payload.get("pr")
        try:
            if revisions:
                paths.append(diffs.from_range(self.root, revisions))
            if number not in (None, ""):
                if not str(number).strip().isdigit():
                    raise ApiError(400, "A pull request is given by its number.")
                repo = None
                if payload.get("pr_run") is not None:
                    # Recover the repository from a verified run, never from a
                    # repository string supplied by a browser.
                    previous = self._run(str(payload["pr_run"]))
                    self._require_no_pending(previous)
                    earlier, _ = records.verify(previous)
                    self._require_no_pending(previous)
                    if not earlier.destination or earlier.destination["pr"] != int(number):
                        raise ApiError(400, "This PR does not match the selected run.")
                    repo = earlier.destination["repo"]
                paths.append(diffs.from_pull_request(self.root, int(number), repo))
                warning = diffs.pull_request_head(self.root, int(number), repo)
                if warning:
                    warnings.append(warning)
        except (diffs.DiffError, planning.PlanError, store.StoreError) as exc:
            raise ApiError(400, str(exc)) from None

        return paths, warnings

    def _earlier(self, reference: str) -> Path:
        """What a finished run concluded, or an earlier chat, for a new chat to read."""
        folder = self._run(reference)
        if control.is_chat(folder):
            words = chat.markdown(self._conversation(folder))
        else:
            self._finished(reference)
            data, checked = runner.report_with_plan(folder)
            if checked.format == "delphi":
                raise ApiError(400, "Private estimates cannot be discussed in a chat.")
            words = runner.render({**data, "html": None})
            self._require_no_pending(folder)
        try:
            return chat.keep(self.root, folder.id, words)
        except ValueError as exc:
            raise ApiError(400, str(exc)) from None

    def _chat_recipe(self, payload: dict[str, Any]) -> contract.Recipe:
        try:
            return chat.recipe(payload["agents"])
        except ValidationError as exc:
            problem = exc.errors()[0]["msg"].removeprefix("Value error, ")
            raise ApiError(400, f"These agents cannot chat: {problem}") from None
        except ValueError as exc:
            raise ApiError(400, str(exc)) from None

    def _build(
        self,
        payload: dict[str, Any],
        paths: list[Path] | None = None,
        warnings: list[str] | None = None,
    ) -> tuple[planning.Plan, planning.Inputs]:
        if paths is None:
            paths, _warnings = self._material(payload)
        goal = str(payload.get("goal") or "").strip() or None
        if "agents" in payload:
            spec = self._chat_recipe(payload)
            try:
                return service.check(
                    self.root, chat.NAME, spec, paths, goal=goal,
                    preflight=self._preflight, catalog=(chat.NAME, None),
                )
            except (ValueError, planning.PlanError, store.StoreError) as exc:
                raise ApiError(400, str(exc)) from exc
        name = str(payload.get("recipe") or "").strip()
        if not name:
            raise ApiError(400, "Choose a recipe.")
        try:
            try:
                origin, text, filename = self._recipe_text(name)
            except ApiError as exc:
                if "expected_revision" in payload and exc.status == 404:
                    raise ApiError(409, "Saved recipe was removed. Save another copy.") from None
                raise
            if "expected_revision" in payload and origin != "project":
                raise ApiError(409, "Saved project recipe was removed. Reload the catalog.")
            if "expected_revision" in payload and payload["expected_revision"] != drafts.revision(
                text, filename
            ):
                raise ApiError(409, "Saved recipe changed. Reload or save a copy before checking.")
            if payload.get("origin", origin) != origin:
                raise ApiError(409, "Recipe source changed. Reload the catalog and check again.")
            spec = contract.parse(text)
            if payload.get("shortcut") == "discussion" and not discussion_preset(spec):
                raise ApiError(409, "The discussion recipe changed. Check the catalog again.")
            if payload.get("shortcut") == "chair" and not (
                spec.exchange.type == "panel" and spec.lead_id and spec.roles[spec.lead_id].human
            ):
                raise ApiError(409, "This recipe no longer has a human panel lead.")
            if payload.get("stand_in"):
                spec, note = standin.apply(spec, AIToolID(payload["stand_in"]))
                if note and warnings is not None:
                    warnings.append(note)
            for role in spec.roles.values():
                for path in [*role.skills, role.persona]:
                    if path:
                        self._inside(path)
            prior = int(payload["prior"]) if payload.get("prior") else None
            source = int(payload["source"]) if payload.get("source") else None
            for previous in (source, prior):
                if previous is not None:
                    self._require_no_pending(self._run(str(previous)))
            return service.check(
                self.root,
                name,
                spec,
                paths,
                goal=goal,
                prior=prior,
                source=source,
                params=payload.get("params"),
                preflight=self._preflight,
                catalog=(name, filename),
            )
        except (
            ValueError,
            TypeError,
            yaml.YAMLError,
            planning.PlanError,
            store.StoreError,
            fd.FindingError,
        ) as exc:
            raise ApiError(400, str(exc)) from exc

    def _names(self, plan: planning.Plan) -> dict[str, str]:
        keys = {company for seat in plan.seats for company in seat.companies}
        keys |= {seat.family for seat in plan.seats if seat.family}
        keys |= set(plan.providers or [])
        return {key: api.company_name(key) for key in sorted(keys)}

    def check(self, payload: dict[str, Any]) -> dict[str, Any]:
        """The plan a run would follow. Starts no agent; remembers that it was shown."""
        paths, warnings = self._material(payload)
        plan, inputs = self._build(payload, paths, warnings)
        return self._preview(plan, inputs, warnings)

    def _preview(
        self, plan: planning.Plan, inputs: planning.Inputs, warnings: list[str]
    ) -> dict[str, Any]:
        if not plan.refusals:
            service.present(plan, inputs, lambda text: None)
        return {
            "plan": plan.preview(),
            "description": planning.render(plan, inputs.instructions),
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
        """Start in one action, or return the plan for a requested confirmation."""
        if not self.can_approve:
            raise ApiError(403, _NOT_APPROVING)
        shown = payload.get("plan_id")
        paths, warnings = self._material(payload)
        plan, inputs = self._build(payload, paths, warnings)
        if plan.refusals:
            raise ApiError(409, "This plan is refused: " + " ".join(plan.refusals))
        if shown is None and plan.approval == "strict":
            return {"confirmation": self._preview(plan, inputs, warnings)}
        checked = planning.checked_plan(plan, shown) if shown is not None else plan
        if checked is None:
            raise ApiError(
                409,
                f"The plan changed since it was shown (it is now {plan.plan_id}), so the "
                "approval no longer holds. Look at the new plan and approve it again.",
            )
        def approve(policy: Approval) -> str:
            if policy == "strict" and shown is None:
                raise ApiError(409, "Confirmation required. Review the plan and start again.")
            return self._approved_via(policy)

        try:
            folder = service.start(
                checked, inputs, checked.plan_id, approve, message=payload.get("message")
            )
        except planning.PlanError as exc:
            raise ApiError(400, str(exc)) from exc
        # Even a failed launch has a durable run. Open it so the user can resume.
        control.launch_worker(folder, self._spawn)
        return {"run": folder.id, "chat": control.led_by_one_person(checked)}

    def _approved_via(self, approval: Approval) -> str:
        if not self.can_approve:
            raise ApiError(403, _NOT_APPROVING)
        return APPROVED_VIA if approval == "strict" else "direct page action"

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
            try:
                prior = records.verify_plan(current).prior
            except (planning.PlanError, store.StoreError, ValueError, OSError):
                break
            if prior is None or prior >= current.id or prior < 1:
                break
            chain.append(prior)
            following = store.RunFolder(self.root, prior)
            current = following if following.exists() else None
        return chain

    def _side(self, folder: store.RunFolder) -> dict[str, Any]:
        """One run as the comparison shows it."""
        self._require_no_pending(folder)
        try:
            data, plan = runner.report_with_plan(folder)
        except (planning.PlanError, store.StoreError) as exc:
            raise ApiError(409, str(exc)) from exc
        anonymous = plan.format == "delphi"
        state = folder.read_state()
        side: dict[str, Any] = {
            "run": folder.id,
            "recipe": plan.recipe,
            "talk": planning.describe_format(plan),
            "material": [item.path for item in plan.material],
            "prior": plan.prior,
            "status": data["status"],
            "started": state.get("started"),
            "ended": state.get("ended"),
            "participants": []
            if anonymous
            else [
                {"id": seat.id, "model": planning.seat_label(seat), "family": seat.family}
                for seat in plan.participants
            ],
            "outputs": [
                {"type": output["type"], "status": output["status"]}
                for output in data["outputs"].values()
            ],
            "sessions": data["sessions"],
            "counts": None,
            "findings": [],
            "result": None,
        }
        primary = data["outputs"].get(data["primary"])
        if primary and primary["type"] != "findings":
            # What each run concluded, with the context the page needs to lay it out.
            side["result"] = {
                "name": data["primary"],
                "output": primary,
                "format": plan.format,
                "roster": data["roster"],
                "plan": {"lead": plan.lead, "visibility": plan.visibility},
                "precision": plan.spec.exchange.precision if plan.spec else None,
            }
        side["label"] = control.run_label(
            folder.id, side["material"], None if anonymous else plan.goal
        )
        if not anonymous and folder.findings.is_file():
            outcome = fd.load(folder)
            side.update(
                counts=control.counts(outcome, plan.prior),
                findings=[f.model_dump(mode="json") for f in outcome.findings],
            )
        self._require_no_pending(folder)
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
        # Check both audiences at one point in time. Take mutable runs in
        # numeric order, once each, after all slow reads and lineage work.
        with ExitStack() as gates:
            for folder, side in zip((older, newer), sides, strict=True):
                if folder is newer and older.id == newer.id:
                    continue
                if side["status"] != "done":
                    gates.enter_context(locking.publication(folder.path / ".handoff"))
            self._require_no_pending(older)
            self._require_no_pending(newer)
            return {"runs": sides, "related": related, "rows": rows}

    def resumption(self, reference: str, uncertain: str | None = None) -> dict[str, Any]:
        data = self.run(reference)
        folder = self._run(str(data["run"]))
        before = (data["turn_state"], (data["pending"] or {}).get("id"))
        if before[0] == "restricted":
            raise ApiError(409, "No verified request. Refresh the run.")
        private = before[0] != "owner" or data["format"] == "delphi"
        try:
            data["confirm_resume"] = effective_approval(
                self._project_approval(), records.saved_approval(folder)
            ) == "strict"
            _, data["version_changes"] = service.resume_versions(
                folder, self._preflight, hide_roles=private, uncertain=uncertain
            )
            if before[0] == "owner" and data["status"] in {
                "interrupted", "stopped", "failed", "partial"
            }:
                approved, inputs = records.verify(folder)
                work = service._resume_work(
                    folder,
                    approved,
                    records.Ledger(folder),
                    prior_evidence=inputs.prior_evidence,
                    hidden=private,
                    uncertain=uncertain,
                )
                if uncertain is not None and uncertain not in work["uncertain"]:
                    raise ApiError(409, "Recovery choices changed. Refresh the run.")
                data["resume_work"] = work
                # The approval binds the exact work above. This is how a person reads it.
                data["resume_words"] = {
                    key: [runner.describe_call(item) for item in work[key]]
                    for key in ("kept", "todo", "missing")
                }
        except service.FreshPlanRequiredError as exc:
            raise ApiError(409, str(exc)) from None
        except (
            planning.PlanError,
            store.StoreError,
            OSError,
            ValueError,
            TypeError,
            KeyError,
        ) as exc:
            if private or control.turn_state(folder) != before:
                raise ApiError(
                    409, "Resume checks failed. Ask the owner to check the run."
                ) from None
            raise ApiError(409, str(exc)) from exc
        if control.turn_state(folder) != before:
            raise ApiError(409, "The active request changed. Refresh the run.")
        return data

    def resume(self, reference: str, payload: dict[str, Any]) -> dict[str, Any]:
        folder = self._run(reference)
        before = control.turn_state(folder)
        if before[0] == "restricted":
            raise ApiError(409, "No verified request. Refresh the run.")

        if "reply" in payload and not isinstance(payload["reply"], str):
            raise ApiError(400, "A human reply must be text.")

        def confirm_work(work: dict[str, Any]) -> None:
            if control.turn_state(folder) != before:
                raise ApiError(409, "The active request changed. Refresh the run.")
            if before[0] == "owner" and work != payload.get("resume_work"):
                raise ApiError(409, "Remaining work changed. Review the run before resuming.")

        private = before[0] != "owner"
        try:
            approved = records.verify_plan(folder)
            self._approved_via(
                effective_approval(
                    self._project_approval(), records.saved_approval(folder, approved)
                )
            )
            private = private or approved.format == "delphi"
            _when_free(
                lambda: service.resume(
                    folder,
                    self._approved_via,
                    role=payload.get("role"),
                    request_id=payload.get("request_id"),
                    reply=payload.get("reply"),
                    uncertain=payload.get("uncertain"),
                    preflight=self._preflight,
                    show_work=confirm_work,
                    hide_roles=private,
                )
            )
        except service.FreshPlanRequiredError as exc:
            raise ApiError(409, str(exc)) from None
        except (
            planning.PlanError,
            store.StoreError,
            OSError,
            ValueError,
            TypeError,
            KeyError,
        ) as exc:
            if private or control.turn_state(folder) != before:
                raise ApiError(409, "Could not resume. Refresh and check the request.") from None
            raise ApiError(409, str(exc)) from exc
        # Even a failed launch has a durable run. Open it so the user can resume.
        control.launch_worker(folder, self._spawn)
        return {"run": folder.id}

    # -- chats -------------------------------------------------------------------------

    def chats(self) -> dict[str, Any]:
        """Who can be asked, and who was asked last time."""
        agents = None
        for row in reversed(control.list_runs(self.root)):
            if row["chat"] and row["recipe"] == chat.NAME:
                try:
                    checked = records.verify_plan(store.RunFolder(self.root, row["run"]))
                except (planning.PlanError, store.StoreError, ValueError, OSError):
                    continue
                agents = [
                    dict(
                        id=seat.id,
                        tool=seat.tool,
                        model=seat.model,
                        effort=seat.effort,
                        icon=checked.spec.participants[seat.id].icon,
                    )
                    for seat in checked.participants
                    if checked.spec and seat.id in checked.spec.participants
                ]
                break
        return {
            "tools": catalog.tools(self.root, env=self._env, home=self._home),
            "agents": agents,
            "can_approve": self.can_approve,
        }

    def _conversation(self, folder: store.RunFolder, *, poll: bool = False) -> dict[str, Any]:
        try:
            checked = control.poll_plan(folder) if poll else records.verify(folder)[0]
            if not control.led_by_one_person(checked):
                raise ApiError(404, f"Run {folder.id} is not a chat.")
            return chat.view(folder, checked)
        except (
            planning.PlanError, store.StoreError, ValueError, KeyError, TypeError, OSError
        ) as exc:
            raise ApiError(409, str(exc) or "This chat cannot be read.") from exc

    def chat(self, reference: str, *, poll: bool = False) -> dict[str, Any]:
        folder = self._run(reference)
        data = self._conversation(folder, poll=poll)
        data["about"] = next(filter(None, map(chat.about, data["material"])), None)
        data["can_approve"] = self.can_approve
        data["confirm"] = (
            effective_approval(self._project_approval(), records.saved_approval(folder))
            == "strict"
        )
        return data

    def say(self, reference: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Send the next message, or the closing words, and let the agents work on it."""
        folder = self._run(reference)
        now = self._conversation(folder)
        message = payload.get("message")
        if (message is None) == (payload.get("final") is None):
            raise ApiError(400, "Send a message or finish the chat.")
        if message is None:
            message = {"final": payload["final"]}
        elif not isinstance(message, dict) or "final" in message:
            raise ApiError(400, "Write a message first.")
        changes: list[str] = []
        try:
            if now["turn"] == "you" and payload.get("request_id") == now["request"]["id"]:
                if "final" not in message and now["left"] < 1:
                    raise ApiError(409, "No messages left in this chat. Continue in a new one.")
                words = service.check_message(records.verify_plan(folder), message)
                _when_free(
                    lambda: service.resume(
                        folder,
                        self._approved_via,
                        role=now["request"]["role"],
                        request_id=now["request"]["id"],
                        reply=words,
                        preflight=self._preflight,
                        show_changes=changes.extend,
                    )
                )
            elif now["turn"] == "stopped":
                changes = _when_free(
                    lambda: service.say(
                        folder, self._approved_via, message, preflight=self._preflight
                    )
                )
            else:
                raise ApiError(409, "The chat has moved on. Your message was not sent.")
        except (planning.PlanError, store.StoreError, ValueError, OSError) as exc:
            raise ApiError(409, str(exc)) from exc
        control.launch_worker(folder, self._spawn)
        return {"run": folder.id, "changes": changes}

    def resend(self, reference: str) -> dict[str, Any]:
        """Start the worker again for words that it never took up."""
        folder = self._run(reference)
        if self._conversation(folder)["turn"] != "stuck":
            raise ApiError(409, "This chat is not waiting to be started.")
        try:
            _when_free(
                lambda: service.resume(folder, self._approved_via, preflight=self._preflight)
            )
        except (planning.PlanError, store.StoreError, ValueError, OSError) as exc:
            raise ApiError(409, str(exc)) from exc
        control.launch_worker(folder, self._spawn)
        return {"run": folder.id}

    def runs(self) -> dict[str, Any]:
        return {"runs": list(reversed(control.list_runs(self.root)))}

    def _run(self, reference: str) -> store.RunFolder:
        try:
            return store.find_run(self.root, reference)
        except store.StoreError as exc:
            raise ApiError(404, str(exc)) from None

    def _repeat(self, plan: planning.Plan, run: int) -> dict[str, Any] | None:
        """Offer only inputs that can be represented and freshly checked in this form."""
        # Only the calling integration can supply its origin and a new launch key.
        if plan.origin is not None:
            return None
        try:
            own, _ = self._catalog()
        except ApiError:
            return None
        # Use the same directory snapshot as the catalog. A second path lookup
        # could cross a newly linked folder or choose a different override.
        name = plan.recipe
        if plan.recipe_file or Path(name).name != name:
            path = (
                self.root / recipe.RECIPES_DIR / plan.recipe_file
                if plan.recipe_file
                else self.root / name
            )
            selected = next((key for key, file in own.items() if file == path), None)
            if selected is None:
                return None
            name = selected
        elif name in own or name not in recipe.builtins():
            return None
        form: dict[str, Any] = {
            "recipe": name,
            "goal": plan.goal,
            "params": plan.parameters,
            "material": [],
            "exchange": plan.source,
        }
        for item in plan.material:
            origin = diffs.source(self.root, item.path)
            if origin:
                if "diff" in form or "pr" in form:
                    return None
                if "pr" in origin:
                    if not plan.destination or plan.destination["pr"] != origin["pr"]:
                        return None
                    try:
                        diffs.repository_parts(plan.destination["repo"])
                    except diffs.DiffError:
                        return None
                    form.update(pr=origin["pr"], pr_run=run, pr_repo=plan.destination["repo"])
                elif "diff" in origin:
                    form["diff"] = origin["diff"]
                else:
                    return None
            elif Path(item.path).is_absolute() or "diff" in form or "pr" in form:
                return None
            else:
                form["material"].append(item.path)
        if plan.spec and "findings" in plan.spec.kinds and plan.material and not plan.source:
            form["prior"] = run
        return form

    def run(self, reference: str, *, poll: bool = False) -> dict[str, Any]:
        folder = self._run(reference)
        before = control.turn_state(folder)
        try:
            if before[0] == "restricted" and records.Ledger(folder).data.get("pending") is not None:
                raise ApiError(409, "Run unavailable. Refresh to check its status.")
            data, p = runner.report_with_plan(folder, poll=poll)
            data["can_approve"] = self.can_approve
            data["chat"] = control.is_chat(folder)
            seats = control.progress(folder, verified=p) if before[0] == "owner" else []
        except records.HistoricalRunError as exc:
            raise ApiError(410, str(exc)) from exc
        except (
            planning.PlanError,
            store.StoreError,
            ValueError,
            AttributeError,
            KeyError,
            TypeError,
            OSError,
        ) as exc:
            if before[0] != "owner" or control.turn_state(folder) != before:
                raise ApiError(409, "Run unavailable. Refresh to check its status.") from None
            raise ApiError(409, str(exc)) from exc
        data["seats"] = seats
        state, request_id = control.turn_state(folder)
        pending = data["pending"]
        if (
            before != (state, request_id)
            or (
                pending is not None
                and (
                    not isinstance(pending, dict)
                    or not request_id
                    or pending.get("id") != request_id
                )
            )
            or (request_id and not pending)
        ):
            raise ApiError(409, "The active request changed. Refresh the run.")
        if pending and isinstance(pending.get("turn_action"), dict):
            pending["turn_action"].update(
                request_id=request_id, role=pending["role"], run=folder.id
            )
        if pending and p.format == "delphi":
            # Keep the role for request binding, off the displayed instructions.
            header = f"Role {pending['role']} · {pending['phase']}\n"
            pending["prompt"] = pending["prompt"].removeprefix(header)
        data["turn_state"] = state
        if state != "owner":
            if state == "restricted":
                data["status"] = "unavailable"
            if data["recovery"]:
                data["recovery"] = (
                    "Some calls have an unknown outcome. Retrying could duplicate work."
                )
            if state == "restricted":
                data["actions"] = []
                data["recovery"] = None
            action = pending.get("turn_action") if pending else None
            if not isinstance(action, dict):
                action = {}
            named = action.get("members") or action.get("recipients") or []
            # Allowlist the fields this page needs. No plan, post history or usage.
            return {
                **{
                    k: data[k]
                    for k in (
                        "run",
                        "status",
                        "recipe",
                        "chat",
                        "can_approve",
                        "turn_state",
                        "pending",
                        "actions",
                        "recovery",
                        "format",
                        "primary",
                    )
                },
                "reason": data["reason"]
                if state == "queued"
                and data["reason"] in (locking.HANDOFF_BLOCKED, control.LAUNCH_FAILED)
                else None,
                "goal": None,
                "outputs": {},
                "diagnostics": ["Turn record missing. Check the run in the terminal."]
                if state == "unstarted"
                else [],
                "report": {"findings": []},
                "seats": [],
                # Pictures of the people this request already names.
                "icons": {
                    who: role.icon
                    for who, role in (p.spec.participants.items() if p.spec else ())
                    if who in named
                },
                "tools": {seat.id: seat.tool for seat in p.seats if seat.id in named},
            }
        if data["status"] in {"done", "partial"}:
            data["repeat"] = self._repeat(p, folder.id)
            if p.format in ("panel", "consultation") and not p.source:
                self._published_targets(data, p, folder)
        elif p.format != "delphi":
            data["turns"] = live_turns(folder, p)
            if data["turns"]:
                # Show each turn once, preserving other available checkpoint results.
                data["outputs"] = {
                    name: out
                    for name, out in data["outputs"].items()
                    if out["type"] != "transcript"
                }
        data["sources"] = {"pr": p.destination}
        data["posts"] = posting.posts(folder)
        data["report"] = {
            "findings": next(
                (o["value"] for o in data["outputs"].values() if o["type"] == "findings"), []
            )
        }
        if p.format == "delphi" and p.spec:
            data["precision"] = p.spec.exchange.precision
        elif p.format != "delphi":
            data["plan"] = p.dump()
        self._require_no_pending(folder)
        return data

    @staticmethod
    def _published_targets(
        data: dict[str, Any], plan: planning.Plan, folder: store.RunFolder
    ) -> None:
        """Attach only checked routing to published questions, never guess from mentions."""
        try:
            calls = records.Ledger(folder).data.get("calls")
        except (OSError, ValueError, store.StoreError, AttributeError, TypeError):
            return
        if not isinstance(calls, dict) or not plan.spec:
            return
        members = set(plan.spec.roles) - {plan.lead}
        for output in data["outputs"].values():
            if output["type"] != "transcript" or not isinstance(output.get("value"), list):
                continue
            for row in output["value"]:
                if (
                    not isinstance(row, dict)
                    or row.get("kind") != "shared_turns"
                    or not isinstance(row.get("value"), str)
                    or row.get("role") != plan.lead
                    or not isinstance(row.get("id"), str)
                ):
                    continue
                call = calls.get(row["id"])
                if (
                    not isinstance(call, dict)
                    or call.get("state") != "committed"
                    or call.get("phase") != "dispatch"
                    or call.get("role") != plan.lead
                ):
                    continue
                value = call.get("value")
                if isinstance(value, dict) and value.get("question") == row.get("value"):
                    targets = value.get("to")
                    if (
                        isinstance(targets, list)
                        and targets
                        and all(isinstance(t, str) and t in members for t in targets)
                        and len(set(targets)) == len(targets)
                    ):
                        row["to"] = targets

    @staticmethod
    def _require_no_pending(folder: store.RunFolder) -> None:
        if control.turn_state(folder)[0] != "owner":
            raise ApiError(409, "Only the pending request is available during a human turn")

    def material(self, reference: str) -> dict[str, Any]:
        folder = self._run(reference)
        self._require_no_pending(folder)
        p, inputs = records.verify(folder)
        self._require_no_pending(folder)
        return {"material": inputs.material, "files": p.material_evidence(inputs.material)}

    def turn(
        self, reference: str, turn: str, source: str | None = None
    ) -> dict[str, Any]:
        folder = self._run(reference)
        self._require_no_pending(folder)
        parent = self._run(source) if source is not None else folder
        pins = inspection.generations(folder, parent.id)
        value = inspection.turns(parent, only=turn, pins=pins).get(turn)
        if not value:
            raise ApiError(404, "Turn unavailable")
        return value

    def stop(self, reference: str) -> dict[str, Any]:
        folder = self._run(reference)
        try:
            control.stop(folder)
        except control.ControlError as exc:
            raise ApiError(409, str(exc)) from None
        return {"run": folder.id, "stopping": True}

    # -- sending findings out ----------------------------------------------------------

    def _composed(
        self, reference: str, payload: dict[str, Any], *, preview: bool = False
    ) -> tuple[store.RunFolder, posting.Post]:
        folder = self._run(reference)
        self._require_no_pending(folder)
        wanted = payload.get("findings")
        if wanted is not None and not (
            isinstance(wanted, list) and all(isinstance(item, str) for item in wanted)
        ):
            raise ApiError(400, "Name the findings to post as a list.")
        try:
            try:
                post = posting.compose(self.root, folder, wanted)
                if post.closed:
                    raise ApiError(409, "The selection changed. Review the open findings again.")
                return folder, post
            except posting.StalePullRequestError as exc:
                if not preview:
                    raise
                local = posting.compose(self.root, folder, wanted, local=True)
                warning = (
                    f"{exc}. Only local Markdown is available. Review the new PR revision to post."
                )
                return folder, replace(local, warnings=(warning, *local.warnings))
        except (planning.PlanError, store.StoreError) as exc:
            raise ApiError(409, str(exc)) from None
        except posting.PostError as exc:
            raise ApiError(400, str(exc)) from None

    def post_preview(self, reference: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Exactly what posting this run would send; sends nothing."""
        _, post = self._composed(reference, payload, preview=True)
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
            "can_approve": post.destination is not None and self.can_approve,
        }

    def post(self, reference: str, payload: dict[str, Any]) -> dict[str, Any]:
        if not self.can_approve:
            raise ApiError(403, _NOT_APPROVING)
        folder, post = self._composed(reference, payload)
        if post.digest != payload.get("digest"):
            raise ApiError(409, "The post changed since it was shown. Look at it again.")
        try:
            url = posting.send(self.root, folder, post, approved_via="page confirmation")
        except locking.BusyError:
            raise ApiError(409, "Run is busy. Refresh the review before trying again.") from None
        except planning.PlanError as exc:
            raise ApiError(409, str(exc)) from None
        except posting.RefusedError as exc:
            raise ApiError(422, str(exc)) from None
        except posting.PostError as exc:
            raise ApiError(502, str(exc)) from None
        return {"run": folder.id, "to": post.where, "url": url}

    # -- the author's word on findings ---------------------------------------------------

    def _finished(self, reference: str) -> store.RunFolder:
        folder = self._run(reference)
        self._require_no_pending(folder)
        if folder.read_state().get("status") not in ("done", "partial"):
            raise ApiError(409, "Wait until the run finishes to annotate findings.")
        return folder

    def dismiss(
        self, reference: str, finding: str, payload: dict[str, Any], *, close: bool = False
    ) -> dict[str, Any]:
        if not self.can_approve:
            raise ApiError(403, _NOT_APPROVING)
        folder = self._finished(reference)
        try:
            decide = fd.close if close else fd.dismiss
            updated = decide(folder, finding, str(payload.get("note") or ""))
        except store.StoreError as exc:
            raise ApiError(409, str(exc)) from None
        except fd.FindingError as exc:
            raise ApiError(400, str(exc)) from None
        runner.write(folder)
        return {"finding": updated.model_dump(mode="json")}

    def reopen(self, reference: str, finding: str) -> dict[str, Any]:
        if not self.can_approve:
            raise ApiError(403, _NOT_APPROVING)
        folder = self._finished(reference)
        try:
            updated = fd.reopen(folder, finding)
        except store.StoreError as exc:
            raise ApiError(409, str(exc)) from None
        except fd.FindingError as exc:
            raise ApiError(400, str(exc)) from None
        runner.write(folder)
        return {"finding": updated.model_dump(mode="json")}

    def note(self, reference: str, finding: str, payload: dict[str, Any]) -> dict[str, Any]:
        folder = self._finished(reference)
        try:
            records.verify(folder)
            updated = fd.note(folder, finding, str(payload.get("text") or ""))
        except fd.FindingError as exc:
            raise ApiError(400, str(exc)) from None
        runner.write(folder)
        return {"finding": updated.model_dump(mode="json")}
