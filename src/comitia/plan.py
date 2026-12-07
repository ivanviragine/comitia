"""The plan a run would follow, shown to the user before anything starts.

A plan names every participant and the report writer with tool, model and
effort; every company on each one's route; what each can read; the most
sessions the run can use; and the material. Its ID is a hash of all of that,
so an approval holds for exactly one plan: if any part changes, the ID does.

Building a plan starts no agent. It collects every reason the run would be
refused instead of stopping at the first.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import tempfile
from collections.abc import Callable, Mapping
from contextlib import ExitStack
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from itertools import product
from math import prod
from pathlib import Path
from typing import Any

from crossby import api
from crossby.api import AIToolID, AskRequest, CliBackend, MCPServerConfig, RestrictionChannel
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr

from comitia import capacity, store
from comitia.discussion import api as discussion
from comitia.discussion.converse import ConverseError
from comitia.recipe import MAX_ROUNDS, Limits, LoadedRecipe, Participant, Recipe, Seat
from comitia.settings import Approval, SettingsError, effective_approval, load_settings

PLAN_VERSION = 1
WRITER_ID = "writer"
# An imported `crossby converse` consultation: the plan's recipe, and its journal's copy
# in the run.
IMPORT_RECIPE = "import"
IMPORTED_FILE = "imported.jsonl"
# Every participant only discusses: these are required of each one, always.
READ_ONLY = frozenset({RestrictionChannel.FILE_EDITS, RestrictionChannel.SHELL_WRITES})
ATTEMPTS_PER_TURN = 2
MAX_CAPACITY_ALLOCATIONS = 4096
PERSONA_INSTRUCTIONS = "instructions.md"
SKILL_FILE = "SKILL.md"
MCP_FILE = ".mcp.json"

# ``preflight(request)``, or ``preflight(request, resumed=True)`` for a seat whose
# later turns resume its session, as in a consultation or panel.
Preflight = Callable[..., api.PreflightReport]


class PlanError(Exception):
    """The request cannot be turned into a plan at all."""


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class MaterialItem(_Model):
    path: str
    # The file's name in the run's own copy of the material.
    copy_name: str
    sha256: str
    bytes: int


class SkillItem(_Model):
    name: str
    path: str
    files: int
    sha256: str


class McpItem(_Model):
    name: str
    # What it runs or where it is, without any value of its environment.
    summary: str
    sha256: str


class PlanSeat(_Model):
    id: str
    role: str  # "participant" or "report writer"
    tool: str
    model: str | None
    effort: str | None
    family: str | None
    companies: list[str]
    route_source: str | None
    version: str | None
    # "project": answers from the user's workspace; "own": from a folder of its own.
    folder: str
    # Whether a seat in a folder of its own may also read the project, and is told where it is.
    project: bool = False
    # The seat may run search and read commands, and a command that writes is not blocked.
    commands: bool = False
    reads: str
    instructions_sha: str | None
    restrictions: dict[str, str]
    # Skills copied into the seat's own folder for this run.
    skills: list[SkillItem] = Field(default_factory=list)
    # MCP servers the seat gets for this run; their tools are pre-approved.
    mcp: list[McpItem] = Field(default_factory=list)


class Plan(_Model):
    version: int = PLAN_VERSION
    plan_id: str = ""
    root: str
    recipe: str
    recipe_sha: str
    format: str
    goal: str | None
    prior: int | None
    material: list[MaterialItem]
    seats: list[PlanSeat]
    companies: list[str]
    providers: list[str] | None
    require_blocked: list[str]
    turn_timeout: float
    report_instructions: str | None
    max_sessions: int
    refusals: list[str] = Field(default_factory=list)
    # What the plan cannot say but does not refuse for, such as a route it cannot read
    # when the recipe asks for no `providers`.
    warnings: list[str] = Field(default_factory=list)
    # A consultation or panel: who leads, the most messages it may send the others,
    # and in a panel whether each sees the others' replies.
    lead: str | None = None
    max_rounds: int | None = None
    visibility: str | None = None
    # An imported consultation: the journal it came from. Its discussion is not run again.
    imported: str | None = None
    # Who approves the run: the stricter of `.comitia.yml`'s preset and the recipe's.
    approval: Approval = "host"
    capacity_seats: list[str] = Field(default_factory=list)
    _capacity: capacity.PanelCapacity | None = PrivateAttr(default=None)

    @property
    def capacity(self) -> capacity.PanelCapacity | None:
        return self._capacity

    @property
    def discussion(self) -> bool:
        return self.lead is not None

    @property
    def participants(self) -> list[PlanSeat]:
        return [seat for seat in self.seats if seat.role == "participant"]

    @property
    def writer(self) -> PlanSeat:
        return next(seat for seat in self.seats if seat.id == WRITER_ID)

    def seat(self, seat_id: str) -> PlanSeat:
        return next(seat for seat in self.seats if seat.id == seat_id)

    def dump(self) -> dict[str, Any]:
        snapshot = self.model_dump(mode="json")
        if not self.capacity_seats:
            snapshot.pop("capacity_seats")
        return snapshot

    def preview(self) -> dict[str, Any]:
        snapshot = self.dump()
        if self.capacity is not None:
            snapshot["capacity"] = self.capacity.model_dump(mode="json")
            snapshot["capacity_lines"] = capacity.describe(self.capacity)
        return snapshot


class Inputs(_Model):
    """What a run needs beyond its plan, captured when the plan was built."""

    instructions: dict[str, str] = Field(default_factory=dict)
    persona_files: dict[str, dict[str, str]] = Field(default_factory=dict)
    # Seat -> skill name -> file -> text: the skills as they were when the plan was built.
    skills: dict[str, dict[str, dict[str, str]]] = Field(default_factory=dict)
    material: dict[str, str] = Field(default_factory=dict)
    # Seat -> server name -> its definition. Never written to the run: a definition can
    # hold a secret, so a run reads the project's file again and checks it is unchanged.
    mcp: dict[str, dict[str, dict[str, Any]]] = Field(default_factory=dict, exclude=True)


def _hash(plan: Plan) -> str:
    body = plan.dump()
    body.pop("plan_id")
    canonical = json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()[:12]


def _display_path(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return str(path.resolve())


def _read_material(root: Path, paths: list[Path]) -> tuple[list[MaterialItem], dict[str, str]]:
    if not paths:
        raise PlanError("A run needs material: pass --material FILE, --diff RANGE or --pr NUMBER.")
    items: list[MaterialItem] = []
    texts: dict[str, str] = {}
    for index, given in enumerate(paths, start=1):
        path = given if given.is_absolute() else root / given
        if not path.is_file():
            raise PlanError(f"Material {given} is not a file.")
        data = path.read_bytes()
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            raise PlanError(f"Material {given} is not UTF-8 text.") from None
        if not text.strip():
            raise PlanError(f"Material {given} is empty.")
        copy = f"{index}-{path.name}"
        items.append(
            MaterialItem(
                path=_display_path(path, root),
                copy_name=copy,
                sha256=store.sha256(data),
                bytes=len(data),
            )
        )
        texts[copy] = text
    return items, texts


def _instructions(root: Path, participant: Participant) -> str | None:
    """A participant's instructions: the file it names, or the text itself."""
    value = participant.instructions
    if value is None:
        return None
    try:
        is_file = "\n" not in value and (root / value).is_file()
    except OSError:
        # Too long to be a file name: a sentence of instructions, not a path.
        is_file = False
    if is_file:
        return (root / value).read_text(encoding="utf-8")
    looks_like_path = " " not in value.strip() and ("/" in value or "." in value)
    if looks_like_path:
        raise PlanError(f"{participant.id}: instructions file {value} does not exist.")
    return value


def _persona(root: Path, participant: Participant) -> tuple[str, dict[str, str]]:
    folder = root / str(participant.persona)
    main = folder / PERSONA_INSTRUCTIONS
    if not main.is_file():
        raise PlanError(
            f"{participant.id}: persona folder {participant.persona} needs {PERSONA_INSTRUCTIONS}."
        )
    files: dict[str, str] = {}
    for path in sorted(folder.rglob("*")):
        relative = path.relative_to(folder)
        if not path.is_file() or path == main or any(p.startswith(".") for p in relative.parts):
            continue
        try:
            files[relative.as_posix()] = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            raise PlanError(f"{participant.id}: persona file {relative} is not text.") from None
    return main.read_text(encoding="utf-8"), files


def _skills(
    root: Path, participant: Participant
) -> tuple[dict[str, dict[str, str]], list[SkillItem]]:
    """A participant's skills, read now so the run ships what the plan showed."""
    texts: dict[str, dict[str, str]] = {}
    items: list[SkillItem] = []
    for given in participant.skills:
        folder = (root / given).resolve()
        who = f"{participant.id}: skill {given}"
        if root.resolve() not in folder.parents:
            raise PlanError(f"{who} must be a folder inside the project.")
        if not (folder / SKILL_FILE).is_file():
            raise PlanError(f"{who} needs a {SKILL_FILE}.")
        if folder.name in texts:
            raise PlanError(f"{participant.id}: two skills are named {folder.name}.")
        files: dict[str, str] = {}
        for path in sorted(folder.rglob("*")):
            relative = path.relative_to(folder).as_posix()
            if path.is_symlink():
                raise PlanError(f"{who} contains a symbolic link: {relative}.")
            if not path.is_file():
                continue
            try:
                files[relative] = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                raise PlanError(f"{who}: {relative} is not text.") from None
        texts[folder.name] = files
        digest = store.sha256(json.dumps(files, sort_keys=True).encode())
        items.append(
            SkillItem(
                name=folder.name, path=_display_path(folder, root), files=len(files), sha256=digest
            )
        )
    return texts, items


def mcp_servers(root: Path) -> dict[str, MCPServerConfig]:
    """The MCP servers the project defines in its ``.mcp.json``, by name."""
    path = root / MCP_FILE
    if not path.is_file():
        return {}
    try:
        declared = json.loads(path.read_text(encoding="utf-8")).get("mcpServers", {})
    except (OSError, ValueError, AttributeError) as exc:
        raise PlanError(f"{MCP_FILE} cannot be read: {exc}") from None
    if not isinstance(declared, dict):
        raise PlanError(f"`mcpServers` in {MCP_FILE} is not an object.")
    found: dict[str, MCPServerConfig] = {}
    for name, entry in declared.items():
        if not isinstance(entry, dict):
            raise PlanError(f"{MCP_FILE}: server {name} is not an object.")
        try:
            if "url" in entry:
                found[name] = MCPServerConfig(
                    url=entry["url"],
                    transport=entry.get("type", "http"),
                    headers=entry.get("headers", {}),
                    env=entry.get("env", {}),
                )
            else:
                found[name] = MCPServerConfig(
                    command=entry.get("command"),
                    args=entry.get("args", []),
                    env=entry.get("env", {}),
                )
        except ValueError as exc:
            raise PlanError(f"{MCP_FILE}: server {name} is not valid: {exc}") from None
    return found


def _mcp_summary(server: MCPServerConfig) -> str:
    if server.url is not None:
        # Without its query or a user and password, which is where a token would be.
        what = str(server.url).split("?", 1)[0]
        scheme, separator, rest = what.partition("://")
        if separator and "@" in rest.split("/", 1)[0]:
            what = f"{scheme}://{rest.split('@', 1)[1]}"
        named = sorted(server.headers)
        return what + (f" · headers {', '.join(named)}" if named else "")
    what = " ".join([str(server.command), *server.args])
    named = sorted(server.env)
    return what + (f" · env {', '.join(named)}" if named else "")


def _mcp(root: Path, participant: Participant) -> tuple[dict[str, dict[str, Any]], list[McpItem]]:
    """A participant's MCP servers as the project defines them now."""
    defined = mcp_servers(root)
    chosen: dict[str, dict[str, Any]] = {}
    items: list[McpItem] = []
    for name in participant.mcp:
        if name not in defined:
            known = ", ".join(sorted(defined)) or "none"
            raise PlanError(
                f"{participant.id}: {MCP_FILE} defines no MCP server {name} (it defines: {known})."
            )
        entry = defined[name].model_dump(mode="json")
        chosen[name] = entry
        digest = store.sha256(json.dumps(entry, sort_keys=True).encode())
        items.append(McpItem(name=name, summary=_mcp_summary(defined[name]), sha256=digest))
    return chosen, items


def load_mcp(root: Path, plan: Plan) -> dict[str, dict[str, dict[str, Any]]]:
    """Each seat's MCP servers for a run, only if they are still what its plan showed."""
    wanted = {seat.id: seat.mcp for seat in plan.seats if seat.mcp}
    if not wanted:
        return {}
    defined = mcp_servers(root)
    loaded: dict[str, dict[str, dict[str, Any]]] = {}
    for seat_id, items in wanted.items():
        for item in items:
            entry = defined[item.name].model_dump(mode="json") if item.name in defined else None
            digest = store.sha256(json.dumps(entry, sort_keys=True).encode())
            if entry is None or digest != item.sha256:
                raise PlanError(
                    f"MCP server {item.name} in {MCP_FILE} changed since the plan was approved."
                )
            loaded.setdefault(seat_id, {})[item.name] = entry
    return loaded


def _write_skills(folder: Path, skills: dict[str, dict[str, str]]) -> tuple[Path, ...]:
    """The captured skills as folders crossby can copy from."""
    shutil.rmtree(folder, ignore_errors=True)
    for name, files in skills.items():
        for relative, text in files.items():
            path = folder / name / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
    return tuple(folder / name for name in skills)


def _resolve_prior(root: Path, reference: str | None, recipe: str, paths: list[str]) -> int | None:
    if reference is None:
        return None
    if reference.strip().lower() in {"last", "latest"}:
        # The newest runs of this recipe with a report, whatever their material: named in
        # the message when none matches, so the user can pick one with `--prior N`.
        recent: list[tuple[int, list[str]]] = []
        for run_id in reversed(store.run_ids(root)):
            run = store.RunFolder(root, run_id)
            if not (run.exists() and run.findings.is_file()):
                continue
            plan = store.read_json(run.plan)
            material = [item["path"] for item in plan.get("material", [])]
            # An imported consultation has no recipe of its own: any recipe can check it.
            same = plan.get("recipe") == recipe or plan.get("imported") is not None
            if same and material == paths:
                return run_id
            if plan.get("recipe") == recipe and len(recent) < 5:
                recent.append((run_id, material))
        listed = ", ".join(f"`{path}`" for path in paths)
        earlier = (
            f"Recent runs of `{recipe}`: "
            + ", ".join(
                f"{run_id} ({', '.join(f'`{path}`' for path in material)})"
                for run_id, material in recent
            )
            + "."
            if recent
            else "This recipe has no earlier run with a report."
        )
        raise PlanError(
            f"No earlier run of this recipe on this material ({listed}), and no imported "
            "consultation of it, has a report. `--prior last` matches only the same file "
            "paths: save the new version over the old file, or name a run with "
            f"`--prior <number>`. {earlier}"
        )
    try:
        run = store.find_run(root, reference)
    except store.StoreError as exc:
        raise PlanError(str(exc)) from None
    if not run.findings.is_file():
        raise PlanError(f"Run {run.id} has no report to check against.")
    return run.id


def workspace_for(
    seat_id: str, tool: AIToolID, *, root: Path, own_folder: Path | None, inputs: Inputs
) -> Any:
    """The crossby workspace a seat answers from.

    ``own_folder`` is where a folder of its own is provisioned (the caller
    cleans it up); ``None`` means the seat answers from the project.
    """
    if own_folder is None:
        return api.ProjectWorkspace(path=root, instructions=inputs.instructions.get(seat_id))
    skills = _write_skills(own_folder.parent / f".skills-{seat_id}", inputs.skills.get(seat_id, {}))
    return api.provision(
        api.OwnedWorkspaceSpec(
            path=own_folder,
            tool=tool,
            instructions=inputs.instructions.get(seat_id),
            skills=skills,
            files=inputs.persona_files.get(seat_id, {}),
            mcp_servers={
                name: MCPServerConfig(**entry)
                for name, entry in inputs.mcp.get(seat_id, {}).items()
            },
        )
    )


def _seat(
    seat_id: str,
    role: str,
    seat: Seat,
    *,
    root: Path,
    own: bool,
    isolated: bool,
    required: frozenset[RestrictionChannel],
    inputs: Inputs,
    timeout: float,
    preflight: Preflight,
    env: Mapping[str, str] | None,
    home: Path | None,
    refusals: list[str],
    warnings: list[str],
    restricted: bool,
    skills: list[SkillItem] | None = None,
    mcp: list[McpItem] | None = None,
    resumed: bool = False,
    capacity_stack: ExitStack | None = None,
    capacity_paths: list[Path] | None = None,
) -> PlanSeat:
    family: str | None = None
    companies: list[str] = []
    source: str | None = None
    try:
        found = api.route(seat.tool, seat.model, project=root, env=env, home=home)
        family, companies, source = found.family, list(found.companies), found.source
    except api.RouteError as exc:
        if restricted:
            # The recipe limits the companies: an unknown route might break that limit.
            refusals.append(f"{seat_id}: its route cannot be determined: {exc}.")
        else:
            warnings.append(
                f"{seat_id}: its route cannot be determined ({exc}), so this plan cannot say "
                "which companies it reaches."
            )

    version: str | None = None
    restrictions: dict[str, str] = {}
    # A folder of its own is where a tool finds a persona or skills, not a wall: unless
    # the recipe asks for one, the seat may still read the project.
    project = own and not isolated
    # Asked for in the recipe; it takes effect only on a tool that needs it to search.
    wanted = bool(getattr(seat, "search_commands", False))
    seat_required = required - {RestrictionChannel.SHELL_WRITES} if wanted else required
    try:
        if seat.tool is AIToolID.GROK and seat.effort is not None and not seat.model:
            raise ValueError("Choose an explicit Grok Build model to set reasoning effort.")
        with ExitStack() as close:
            lifetime = capacity_stack if capacity_stack is not None else close
            scratch = lifetime.enter_context(tempfile.TemporaryDirectory(prefix="comitia-check-"))
            workspace = workspace_for(
                seat_id,
                seat.tool,
                root=root,
                own_folder=Path(scratch) / "seat" if own else None,
                inputs=inputs,
            )
            probe = AskRequest(
                backend=CliBackend(tool=seat.tool, model=seat.model, effort=seat.effort),
                prompt="preflight",
                workspace=workspace,
                timeout_seconds=timeout,
                require_blocked=seat_required,
                readable_dirs=(root.resolve(),) if project else (),
                allow_search_commands=wanted,
            )
            if own:
                lifetime.callback(api.cleanup, workspace)
            # A discussion seat's later turns resume its session: checked as they run,
            # a build whose unattended resume is unverified is refused here.
            report = preflight(probe, resumed=True) if resumed else preflight(probe)
            if capacity_paths is not None and not report.unmet:
                capacity_paths.append(workspace.path)
        version = report.provenance.installed_version
        restrictions = {item.channel.value: item.state.value for item in report.restrictions}
        for item in report.unmet:
            what = (
                "cannot keep its reads inside its own folder"
                if item.channel is RestrictionChannel.READS_OUTSIDE_WORKSPACE
                else f"cannot run read-only (`{item.channel.value}` is not blocked)"
            )
            detail = f": {item.mechanism}" if item.mechanism else ""
            refusals.append(f"{seat_id}: {seat.tool.value} {what}{detail}.")
    except (api.AskError, api.WorkspaceError, OSError, ValueError) as exc:
        refusals.append(f"{seat_id}: {seat.tool.value} cannot run this: {exc}")

    reads_blocked = restrictions.get(RestrictionChannel.READS_OUTSIDE_WORKSPACE.value) == "enforced"
    writes_blocked = restrictions.get(RestrictionChannel.SHELL_WRITES.value) == "enforced"
    commands = wanted and bool(restrictions) and not writes_blocked
    if own and (isolated or reads_blocked):
        reads = (
            "only a folder of its own: its instructions, persona files and skills, and the material"
        )
    elif own:
        reads = (
            "a folder of its own (instructions, persona files, skills); "
            f"the workspace {root} for context, files such as .env included; "
            "and any other file the tool can open"
        )
    else:
        reads = (
            f"the workspace {root} for context, files such as .env included, "
            "and any other file the tool can open"
        )
    text = inputs.instructions.get(seat_id)
    files = inputs.persona_files.get(seat_id, {})
    digest = None
    if text is not None or files:
        digest = store.sha256(json.dumps([text, files], sort_keys=True).encode())
    return PlanSeat(
        id=seat_id,
        role=role,
        tool=seat.tool.value,
        model=seat.model,
        effort=seat.effort.value if seat.effort else None,
        family=family,
        companies=companies,
        route_source=source,
        version=version,
        folder="own" if own else "project",
        project=project and not reads_blocked,
        commands=commands,
        reads=reads,
        instructions_sha=digest,
        restrictions=dict(sorted(restrictions.items())),
        skills=skills or [],
        mcp=mcp or [],
    )


def capacity_loads(
    seat: PlanSeat,
    working_dir: Path | None,
    *,
    analysis_sessions: int,
    discussion_sessions: int,
    continuing: bool = False,
) -> list[capacity.Load]:
    """A seat can make fresh review calls and start or continue a discussion."""
    loads: list[capacity.Load] = []
    for workflow, count in (
        (capacity.REVIEW_WORKFLOW, analysis_sessions),
        (capacity.DISCUSSION_WORKFLOW, discussion_sessions),
    ):
        if not count:
            continue
        discussing = workflow == capacity.DISCUSSION_WORKFLOW
        if discussing and (seat.folder == "own" or continuing):
            loads.append(
                capacity.Load(
                    seat=seat.id,
                    sessions=count,
                    reason="Pool is unverified for this discussion workspace or continuation.",
                )
            )
        elif seat.model and working_dir:
            loads.append(
                capacity.Load(
                    seat=seat.id,
                    target=api.CapacityTarget(
                        tool=AIToolID(seat.tool),
                        model=seat.model,
                        effort=api.EffortLevel(seat.effort) if seat.effort else None,
                        working_dir=working_dir,
                        workflow=workflow,
                    ),
                    sessions=count,
                    resumed=count - 1 if discussing else 0,
                )
            )
        else:
            loads.append(
                capacity.Load(
                    seat=seat.id,
                    sessions=count,
                    reason="No explicit model or verified launch workspace.",
                )
            )
    return loads


@dataclass
class _Option:
    seats: list[PlanSeat] = dataclass_field(default_factory=list)
    loads: list[capacity.Load] = dataclass_field(default_factory=list)
    required: list[str] = dataclass_field(default_factory=list)
    refusals: list[str] = dataclass_field(default_factory=list)
    warnings: list[str] = dataclass_field(default_factory=list)

    def eligible(self, readings: dict[api.CapacityTarget, api.CapacityPreview]) -> bool:
        if self.refusals:
            return False
        for seat_id in self.required:
            if not any(
                load.seat == seat_id
                and load.target is not None
                and load.target.workflow == capacity.REVIEW_WORKFLOW
                and capacity.eligible(readings[load.target])
                for load in self.loads
            ):
                return False
        return True


def _own_seat(recipe: Recipe, seat: Seat) -> bool:
    return recipe.isolated or (
        isinstance(seat, Participant) and bool(seat.persona is not None or seat.skills or seat.mcp)
    )


def _capacity_seats(
    recipe: Recipe,
    common: dict[str, Any],
    shipped: dict[str, list[SkillItem]],
    servers: dict[str, list[McpItem]],
    *,
    prior: int | None,
    imported: str | None,
) -> tuple[list[PlanSeat], list[str], capacity.PanelCapacity]:
    """Compare complete allocations using a single batch of native quota readings."""
    refusals: list[str] = common["refusals"]
    warnings: list[str] = common["warnings"]
    lead = recipe.lead_participant
    first = lead or recipe.participants[0]
    groups: list[list[_Option]] = []

    def append(
        option: _Option, seat_id: str, authored: Seat, *, selected: bool, stack: ExitStack
    ) -> None:
        writer = seat_id == WRITER_ID
        discussion = recipe.discussion and imported is None and not writer
        paths: list[Path] = []
        concrete = _seat(
            seat_id,
            "report writer" if writer else "participant",
            authored,
            own=_own_seat(recipe, authored),
            skills=shipped.get(seat_id),
            mcp=servers.get(seat_id),
            resumed=discussion,
            capacity_stack=stack,
            capacity_paths=paths,
            **{**common, "refusals": option.refusals, "warnings": option.warnings},
        )
        option.seats.append(concrete)
        if selected:
            option.required.append(seat_id)
        allowed = recipe.providers
        if allowed is not None and set(concrete.companies).difference(allowed):
            option.refusals.append(
                f"{seat_id}: its tool/model route is outside the provider allowlist."
            )
        path = paths[0] if paths and not option.refusals else None
        if path is not None and concrete.companies:
            try:
                # The native launch and quota probe use the live context,
                # even when callers supply a context for static plan inspection.
                actual = api.route(authored.tool, authored.model, project=path)
                if (
                    set(actual.companies) != set(concrete.companies)
                    or actual.family != concrete.family
                ):
                    raise ValueError("the native launch route differs from the planned route")
            except (api.RouteError, ValueError) as exc:
                option.refusals.append(f"{seat_id}: {exc}.")
                path = None
        option.loads.extend(
            capacity_loads(
                concrete,
                path,
                analysis_sessions=ATTEMPTS_PER_TURN
                * (2 if prior is not None and not writer else 1),
                discussion_sessions=(
                    (
                        (recipe.limits.max_rounds + 1) * 2
                        if lead is not None and seat_id == lead.id
                        else recipe.limits.max_rounds
                    )
                    if discussion
                    else 0
                ),
            )
        )

    with ExitStack() as stack:

        def variants(seat_id: str, authored: Seat) -> list[_Option]:
            options: list[_Option] = []
            candidates = authored.capacity_candidates
            bindings = [(authored.tool, authored.model, authored.effort)]
            if candidates:
                bindings.extend((item.tool, item.model, item.effort) for item in candidates)
                bindings = [binding for binding in dict.fromkeys(bindings) if binding[1]]
            for tool, model, effort in bindings:
                chosen = authored.model_copy(
                    update={"tool": tool, "model": model, "effort": effort}
                )
                option = _Option()
                append(option, seat_id, chosen, selected=bool(candidates), stack=stack)
                if recipe.synthesizer is None and seat_id == first.id:
                    append(
                        option,
                        WRITER_ID,
                        Seat(tool=tool, model=model, effort=effort),
                        selected=bool(candidates),
                        stack=stack,
                    )
                options.append(option)
            return options

        groups = [variants(seat.id, seat) for seat in recipe.participants]
        if recipe.synthesizer is not None:
            groups.append(variants(WRITER_ID, recipe.synthesizer))
        readings = capacity.observations(
            [
                load
                for group in groups
                for option in group
                for load in option.loads
                if not option.refusals
            ]
        )

        # Refused options have no quota evidence. Retain their seat information so
        # a failed preview still explains which role could not be assigned.
        viable_groups: list[list[_Option]] = []
        for group in groups:
            viable = [option for option in group if option.eligible(readings)]
            if not viable:
                first_option = group[0]
                seat_id = first_option.seats[0].id
                reasons = list(
                    dict.fromkeys(reason for option in group for reason in option.refusals)
                )
                refusals.extend(reasons)
                if first_option.required:
                    refusals.append(
                        f"{seat_id}: no capacity candidate passed preflight with verified headroom."
                    )
                viable = [first_option]
            viable_groups.append(viable)

        def assess_options(combination: tuple[_Option, ...]) -> capacity.PanelCapacity:
            loads = [
                load
                if load.target is None or load.target in readings
                else load.model_copy(
                    update={"target": None, "reason": "This binding did not pass preflight."}
                )
                for option in combination
                for load in option.loads
            ]
            return capacity.assess(loads, readings)

        total = prod(len(group) for group in viable_groups)
        if total > MAX_CAPACITY_ALLOCATIONS:
            refusals.append(
                f"{total} allocations exceed the exact preview limit of "
                f"{MAX_CAPACITY_ALLOCATIONS}. Narrow the candidate lists and check again."
            )
            best = tuple(group[0] for group in viable_groups)
            searched = 0
        else:
            best = min(
                product(*viable_groups),
                key=lambda combination: capacity.rank(assess_options(combination)),
            )
            searched = total
        best_evidence = assess_options(best)
        best_evidence.total_allocations = total
        best_evidence.searched_allocations = searched

    if searched and best_evidence.exceeded:
        refusals.append(
            "No allocation within the estimated headroom was found for this recipe. "
            "Review the limiting pool, candidate list and session limits."
        )
    for option in best:
        warnings.extend(option.warnings)
    seats = [seat for option in best for seat in option.seats]
    seats.sort(key=lambda seat: seat.id == WRITER_ID)
    return seats, [seat_id for option in best for seat_id in option.required], best_evidence


def build(
    root: Path,
    loaded: LoadedRecipe,
    material: list[Path],
    *,
    goal: str | None = None,
    prior: str | None = None,
    preflight: Preflight = api.preflight,
    env: Mapping[str, str] | None = None,
    home: Path | None = None,
    imported: str | None = None,
) -> tuple[Plan, Inputs]:
    """The plan for running ``loaded`` on ``material``, and what the run will need.

    ``imported``: the journal of a consultation that already took place, which the run
    takes as its discussion instead of holding one.
    """
    recipe = loaded.recipe
    items, texts = _read_material(root, material)
    inputs = Inputs(material=texts)
    shipped: dict[str, list[SkillItem]] = {}
    servers: dict[str, list[McpItem]] = {}
    for participant in recipe.participants:
        if participant.persona is not None:
            text, files = _persona(root, participant)
            inputs.instructions[participant.id] = text
            inputs.persona_files[participant.id] = files
        else:
            text_or_none = _instructions(root, participant)
            if text_or_none is not None:
                inputs.instructions[participant.id] = text_or_none
        if participant.skills:
            inputs.skills[participant.id], shipped[participant.id] = _skills(root, participant)
        if participant.mcp:
            inputs.mcp[participant.id], servers[participant.id] = _mcp(root, participant)

    required = READ_ONLY | recipe.require_blocked
    refusals: list[str] = []
    warnings: list[str] = []
    try:
        approval = effective_approval(load_settings(root).approval, recipe.approval)
    except SettingsError as exc:
        # Nothing runs on a plan with a refusal; the strictest preset is shown meanwhile.
        refusals.append(str(exc))
        approval = "strict"
    common: dict[str, Any] = {
        "root": root,
        "isolated": recipe.isolated,
        "required": required,
        "inputs": inputs,
        "timeout": recipe.limits.turn_timeout,
        "preflight": preflight,
        "env": env,
        "home": home,
        "refusals": refusals,
        "warnings": warnings,
        "restricted": recipe.providers is not None,
    }
    prior_run = _resolve_prior(root, prior, loaded.name, [item.path for item in items])
    capacity_seats: list[str] = []
    capacity_evidence = None
    if any(seat.capacity_candidates for seat in (*recipe.participants, recipe.writer)):
        seats, capacity_seats, capacity_evidence = _capacity_seats(
            recipe, common, shipped, servers, prior=prior_run, imported=imported
        )
    else:
        seats = [
            _seat(
                participant.id,
                "participant",
                participant,
                own=(
                    recipe.isolated
                    or participant.persona is not None
                    or bool(participant.skills)
                    or bool(participant.mcp)
                ),
                skills=shipped.get(participant.id),
                mcp=servers.get(participant.id),
                resumed=recipe.discussion and imported is None,
                **common,
            )
            for participant in recipe.participants
        ]
        seats.append(
            _seat(WRITER_ID, "report writer", recipe.writer, own=recipe.isolated, **common)
        )

    companies = sorted({company for seat in seats for company in seat.companies})
    if recipe.providers is not None:
        allowed = set(recipe.providers)
        for seat in seats:
            outside = [company for company in seat.companies if company not in allowed]
            if outside:
                names = ", ".join(api.company_name(company) for company in outside)
                refusals.append(
                    f"{seat.id}: would send the material to {names}, "
                    "which the recipe's `providers` does not list."
                )

    # Per participant: a first view (in a discussion, the points it raised), and verdicts
    # on a prior run's findings; then the report writer. Each is tried at most twice.
    phases = 2 if prior_run is not None else 1
    sessions = (len(recipe.participants) * phases + 1) * ATTEMPTS_PER_TURN
    lead = recipe.lead_participant
    if lead is not None and imported is None:
        # The discussion itself, never retried: each of the lead's messages, plus its final
        # one, and at most one reply from every other participant to each message.
        rounds = recipe.limits.max_rounds
        lead_turns = (rounds + 1) * (2 if capacity_seats else 1)
        sessions += lead_turns + rounds * (len(recipe.participants) - 1)
    plan = Plan(
        root=str(root),
        recipe=loaded.name,
        recipe_sha=store.sha256(loaded.text.encode()),
        format=recipe.format,
        goal=goal.strip() if goal and goal.strip() else None,
        prior=prior_run,
        material=items,
        seats=seats,
        companies=companies,
        providers=list(recipe.providers) if recipe.providers is not None else None,
        require_blocked=sorted(channel.value for channel in required),
        turn_timeout=recipe.limits.turn_timeout,
        report_instructions=recipe.report_instructions,
        max_sessions=sessions,
        refusals=refusals,
        warnings=warnings,
        lead=lead.id if lead is not None else None,
        max_rounds=recipe.limits.max_rounds if lead is not None else None,
        visibility=recipe.visibility if recipe.format == "panel" else None,
        imported=imported,
        approval=approval,
        capacity_seats=capacity_seats,
    )
    plan._capacity = capacity_evidence
    plan.plan_id = _hash(plan)
    return plan, inputs


# What a seat must still be for an approved plan to hold, as the user read it. A tool's
# version alone may change: the resumption shows it and is approved with it.
_HELD = (
    ("companies", "companies on its route"),
    ("family", "model family"),
    ("route_source", "route"),
    ("reads", "reading"),
    ("project", "reading of the project"),
    ("commands", "commands"),
    ("restrictions", "restrictions"),
)


class Recheck(BaseModel):
    """What checking an approved plan's seats again found."""

    # Why it no longer holds: a route, reading or restriction changed, or a seat is refused.
    refusals: list[str] = Field(default_factory=list)
    # A tool updated since, the rest the same: shown before the user approves again.
    changes: list[str] = Field(default_factory=list)


def recheck(
    plan: Plan,
    inputs: Inputs,
    *,
    preflight: Preflight = api.preflight,
    env: Mapping[str, str] | None = None,
    home: Path | None = None,
) -> Recheck:
    """Each seat of ``plan`` checked again as the plan checked it, from what the run captured.

    A changed route, reading or restriction means the plan no longer holds. A tool
    that only updated itself (CLIs do, often) is a change the user sees before
    approving again: a run continues only on a plan the user approved.
    """
    root = Path(plan.root)
    required = frozenset(RestrictionChannel(name) for name in plan.require_blocked)
    try:
        inputs.mcp = load_mcp(root, plan)
    except PlanError as exc:
        return Recheck(refusals=[str(exc)])
    refusals: list[str] = []
    changes: list[str] = []
    for seat in plan.seats:
        participant = Participant(
            id=seat.id,
            tool=AIToolID(seat.tool),
            model=seat.model,
            effort=api.EffortLevel(seat.effort) if seat.effort else None,
            search_commands=seat.commands,
        )
        now = _seat(
            seat.id,
            seat.role,
            participant,
            root=root,
            own=seat.folder == "own",
            isolated=RestrictionChannel.READS_OUTSIDE_WORKSPACE in required,
            required=required,
            inputs=inputs,
            timeout=plan.turn_timeout,
            preflight=preflight,
            env=env,
            home=home,
            refusals=refusals,
            # Shown when the plan was approved; a route that changed since is a refusal below.
            warnings=[],
            restricted=plan.providers is not None,
            skills=seat.skills,
            mcp=seat.mcp,
            resumed=plan.discussion and plan.imported is None and seat.role == "participant",
        )
        for field, label in _HELD:
            before, after = getattr(seat, field), getattr(now, field)
            if before != after:
                refusals.append(
                    f"{seat.id}: its {label} changed since the plan was approved "
                    f"({before} → {after})."
                )
        if seat.version != now.version:
            changes.append(f"{seat.id}: {seat.tool} {seat.version} is now {now.version}")
    return Recheck(refusals=refusals, changes=changes)


def _duration(seconds: float) -> str:
    if seconds >= 60 and seconds % 60 == 0:
        return f"{int(seconds // 60)}m"
    return f"{seconds:g}s"


def seat_label(seat: PlanSeat) -> str:
    model = seat.model or "the tool's default model"
    effort = f" ({seat.effort})" if seat.effort else ""
    return f"{model}{effort}"


def _preview(text: str, limit: int = 100) -> str:
    flat = " ".join(text.split())
    if len(flat) <= limit:
        return flat
    return f"{flat[:limit].rstrip()}… ({len(text):,} characters)"


def build_import(
    root: Path,
    journal: Path,
    material: list[Path],
    *,
    preflight: Preflight = api.preflight,
    env: Mapping[str, str] | None = None,
    home: Path | None = None,
) -> tuple[Plan, Inputs]:
    """The plan for making a report of an earlier `crossby converse` consultation.

    Its two sides take part with the tools, models and efforts the journal names, the
    asker leading; the discussion is the journal's and is not run again. Each side
    lists the points it raised, the asker's seat writes the report, and the result
    can be checked again like any run. The journal's hash is part of the plan.
    """
    path = journal if journal.is_absolute() else root / journal
    try:
        consultation = discussion.read_conversation(path)
        # Its bytes as they are, so the plan's hash is the file's.
        text = path.read_bytes().decode("utf-8")
    except (ConverseError, OSError, UnicodeDecodeError) as exc:
        raise PlanError(f"{journal} is not a crossby converse journal: {exc}") from None
    sides = (consultation.asker, consultation.responder)
    tools = [side.tool.value for side in sides]
    ids = tools if tools[0] != tools[1] else [f"{tools[0]}-asker", f"{tools[1]}-responder"]
    recipe = Recipe(
        format="consultation",
        participants=tuple(
            Participant(id=seat_id, tool=side.tool, model=side.model, effort=side.effort)
            for seat_id, side in zip(ids, sides, strict=True)
        ),
        lead=ids[0],
        limits=Limits(max_rounds=min(max(consultation.rounds, 1), MAX_ROUNDS)),
    )
    loaded = LoadedRecipe(name=IMPORT_RECIPE, path=None, text=text, recipe=recipe)
    return build(
        root,
        loaded,
        material,
        goal=consultation.goal,
        preflight=preflight,
        env=env,
        home=home,
        imported=str(path.resolve()),
    )


_APPROVAL_MEANS: dict[str, str] = {
    "host": "the host's own permission flow decides",
    "none": "runs without asking",
    "strict": "only your own prompt counts",
}


def describe_format(plan: Plan) -> str:
    """How the participants talk, in a few words: ``a panel led by claude``."""
    if plan.imported is not None:
        return f"an imported consultation led by {plan.lead}"
    if plan.lead is None:
        return "independent answers"
    kind = "a consultation" if plan.format == "consultation" else "a panel"
    return f"{kind} led by {plan.lead}"


def _others(plan: Plan) -> str:
    ids = [seat.id for seat in plan.participants if seat.id != plan.lead]
    return ids[0] if len(ids) == 1 else ", ".join(ids[:-1]) + f" and {ids[-1]}"


def render(plan: Plan, instructions: Mapping[str, str] | None = None) -> str:
    """The plan as the user reads it before approving."""
    told = instructions or {}
    lines = [f"Plan {plan.plan_id} · {plan.recipe} · {describe_format(plan)}", ""]
    for item in plan.material:
        lines.append(f"Material   {item.path} ({item.bytes:,} bytes, sha256 {item.sha256[:12]})")
    if plan.goal:
        lines.append(f"Goal       {plan.goal}")
    if plan.prior is not None:
        lines.append(f"Against    run {plan.prior}: every earlier finding gets a verdict")
    if plan.imported is not None:
        lines.append(
            f"Talk       taken from {plan.imported}: {plan.lead} questioned {_others(plan)}; "
            "it is not run again. Each lists the points it raised"
        )
    elif plan.lead is not None:
        sees = (
            "; each also sees the others' replies"
            if plan.visibility == "shared"
            else "; each sees only what the lead sends it"
        )
        lines.append(
            f"Talk       {plan.lead} questions {_others(plan)}, sending at most "
            f"{plan.max_rounds} message{'' if plan.max_rounds == 1 else 's'}"
            f"{sees if plan.format == 'panel' else ''}; then each lists the points it raised"
        )
    lines.append("")
    for seat in plan.seats:
        version = f" · {seat.tool} {seat.version}" if seat.version else f" · {seat.tool}"
        role = "lead" if seat.id == plan.lead else seat.role
        lines.append(f"{seat.id} ({role}){version} · {seat_label(seat)}")
        if seat.companies:
            names = ", ".join(api.company_name(company) for company in seat.companies)
            lines.append(f"    sends the material to: {names}  [{seat.route_source}]")
        else:
            lines.append("    sends the material to: could not be determined")
        if seat.id in told:
            lines.append(f"    is told: {_preview(told[seat.id])}")
        lines.append(f"    can read: {seat.reads}")
        for skill in seat.skills:
            lines.append(
                f"    skill: {skill.name} from {skill.path} "
                f"({skill.files} files, sha256 {skill.sha256[:12]})"
            )
        for server in seat.mcp:
            lines.append(
                f"    mcp server: {server.name} ({server.summary}); its tools run without "
                "asking and can do whatever the server does"
            )
        if seat.commands:
            lines.append(
                "    can run: search and read commands; a command that also writes is NOT blocked"
            )
            lines.append("    cannot: edit files with its edit tools")
        else:
            lines.append("    cannot: edit files or change them through a shell")
    lines.append("")
    if plan.warnings:
        lines.append("Warnings:")
        lines += [f"  - {warning}" for warning in plan.warnings]
        lines.append("")
    reached = (
        ", ".join(api.company_name(company) for company in plan.companies) or "none determined"
    )
    asked = (
        f" (the recipe asks for: {', '.join(plan.providers)})"
        if plan.providers is not None
        else " (the recipe lists no `providers`)"
    )
    lines.append(f"Companies the material reaches: {reached}{asked}")
    lines.append(
        f"Sessions: at most {plan.max_sessions}, each up to {_duration(plan.turn_timeout)}"
    )
    lines.append(f"Approval: {plan.approval} ({_APPROVAL_MEANS[plan.approval]})")
    if plan.capacity is not None:
        lines += ["", "Panel capacity", *capacity.describe(plan.capacity)]
    if plan.refusals:
        lines += ["", "This plan is refused, and nothing will run:"]
        lines += [f"  - {reason}" for reason in plan.refusals]
    return "\n".join(lines)
