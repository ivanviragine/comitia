"""The plan a run would follow, shown to the user before anything starts.

A plan names every participant and the synthesizer with tool, model and
effort; every company on each one's route; what each can read; the most
sessions the run can use; and the material. Its ID is a hash of all of that,
so an approval holds for exactly one plan: if any part changes, the ID does.

Building a plan starts no agent. It collects every reason the run would be
refused instead of stopping at the first.
"""

from __future__ import annotations

import hashlib
import json
import tempfile
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from contextlib import ExitStack
from pathlib import Path
from typing import Any

from crossby import api
from crossby.api import AIToolID, AskRequest, CliBackend, MCPServerConfig, RestrictionChannel
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr

from comitia import capacity, contract, diffs, store, visibility
from comitia.recipe import AgentConfig, catalog_identity
from comitia.settings import Approval, SettingsError, effective_approval, load_settings

PLAN_VERSION = 2
READ_ONLY = frozenset({RestrictionChannel.FILE_EDITS, RestrictionChannel.SHELL_WRITES})
PERSONA_INSTRUCTIONS = "instructions.md"
SKILL_FILE = "SKILL.md"
MCP_FILE = ".mcp.json"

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

    @property
    def evidence_name(self) -> str:
        """Keep project paths intact without exposing external parent directories."""
        path = Path(self.path)
        return path.name if path.is_absolute() else self.path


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
    role: str  # "participant" or "synthesizer"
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

    # Crossby built-ins are separate from recipe-supplied servers and shell commands.
    inspection: dict[str, str] | None = Field(default=None, exclude_if=lambda v: v is None)

    @property
    def needs_file_list(self) -> bool:
        return bool(self.inspection and self.inspection["search"] == "inventory")


def inspection_methods(info: api.Inspection | None) -> dict[str, str] | None:
    """Session folders are temporary. Only report how the project can be inspected."""
    if info is None:
        return None
    methods: dict[str, str] = {"git": info.git, "search": info.search}
    if info.server:
        methods["server"] = info.server
    return methods


class Plan(_Model):
    origin: str | None = Field(None, pattern=r"^[A-Za-z0-9_-]{1,128}$")
    launch_key: str | None = Field(None, pattern=r"^[a-f0-9]{32}$")
    source: int | None = None
    source_digest: str | None = None
    destination: dict[str, Any] | None = None
    # Multiple pull requests have an identity each, but no single posting target.
    pr_revisions: list[dict[str, Any]] = Field(default_factory=list)
    spec: contract.Recipe | None = None
    parameters: dict[str, Any] = Field(default_factory=dict)
    inputs_sha: str | None = None
    version: int = PLAN_VERSION
    plan_id: str = ""
    root: str
    recipe: str
    recipe_file: str | None = None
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
    max_sessions: int
    refusals: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    # A consultation or panel: who leads, the most messages it may send the others,
    # and in a panel whether each sees the others' replies.
    lead: str | None = None
    max_rounds: int | None = None
    visibility: str | None = None
    # Who approves the run: the stricter of `.comitia.yml`'s policy and the recipe's.
    approval: Approval = "host"

    _capacity: capacity.PanelCapacity | None = PrivateAttr(default=None)

    @property
    def capacity(self) -> capacity.PanelCapacity | None:
        return self._capacity

    @property
    def capacity_seats(self) -> set[str]:
        if not self.spec:
            return set()
        roles = self.spec.roles
        if self.spec.synthesizer:
            roles[contract.SYNTHESIZER_ID] = self.spec.synthesizer
        return {s.id for s in self.seats if roles[s.id].capacity_candidates}

    def preview(self) -> dict[str, Any]:
        # Quota readings change independently of the approved assignment.
        data = self.dump()
        if self.capacity:
            data["capacity"] = self.capacity.model_dump(mode="json")
            data["capacity_lines"] = capacity.describe(self.capacity)
        return data

    @property
    def participants(self) -> list[PlanSeat]:
        return [seat for seat in self.seats if seat.role == "participant"]

    def seat(self, seat_id: str) -> PlanSeat:
        return next(seat for seat in self.seats if seat.id == seat_id)

    def material_evidence(self, captured: Mapping[str, str]) -> list[dict[str, str]]:
        """Current and prior captures share plan order. Names alone need not be unique."""
        return [
            {"name": item.evidence_name, "text": text}
            for item, text in zip(self.material, captured.values(), strict=True)
        ]

    def dump(self) -> dict[str, Any]:
        # Omit optional metadata that was absent in previously approved plans.
        omitted = {k for k in ("origin", "launch_key") if getattr(self, k) is None}
        if not self.pr_revisions:
            omitted.add("pr_revisions")
        if self.recipe_file is None:
            omitted.add("recipe_file")
        return self.model_dump(mode="json", exclude=omitted)


class Inputs(_Model):
    """What a run needs beyond its plan, captured when the plan was built."""

    prior_evidence: dict[str, Any] | None = None
    source_findings: dict[str, Any] | None = None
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


class _Route(_Model):
    inspection: dict[str, str] | None = None
    version: str | None = None
    family: str | None
    companies: list[str]
    route_source: str | None


class Observations(_Model):
    """Observed routes and versions. Never persist the project inputs here."""

    routes: list[_Route]
    notices: list[tuple[int, str]]

    @classmethod
    def capture(cls, plan: Plan) -> Observations:
        return cls(
            routes=[
                _Route(
                    family=s.family,
                    companies=s.companies,
                    route_source=s.route_source,
                    version=s.version,
                    inspection=s.inspection,
                )
                for s in plan.seats
            ],
            notices=[
                (i, note)
                for i, note in enumerate(plan.warnings)
                if ": its route cannot be determined" in note
            ],
        )

    def restore(self, fresh: Plan, plan_id: str) -> Plan | None:
        """Accept the original plan only when every other bound input still matches."""
        if len(self.routes) != len(fresh.seats):
            return None
        original = fresh.model_copy(deep=True)
        for seat, route in zip(original.seats, self.routes, strict=True):
            seat.inspection = route.inspection
            if "version" in route.model_fields_set:
                seat.version = route.version
            seat.family = route.family
            seat.companies = route.companies
            seat.route_source = route.route_source
        original.companies = sorted({c for s in original.seats for c in s.companies})
        original.warnings = [
            w for w in fresh.warnings if ": its route cannot be determined" not in w
        ]
        for i, notice in self.notices:
            if not 0 <= i <= len(original.warnings):
                return None
            if ": its route cannot be determined" not in notice:
                return None
            original.warnings.insert(i, notice)
        original.plan_id = plan_id
        return original if _hash(original) == plan_id else None


def matches(saved: Plan, fresh: Plan) -> bool:
    restored = Observations.capture(saved).restore(fresh, saved.plan_id)
    return restored is not None and restored.dump() == saved.dump()


def checked_plan(fresh: Plan, plan_id: str) -> Plan | None:
    if plan_id == fresh.plan_id:
        return fresh
    try:
        data = store.shown_routes(Path(fresh.root), plan_id)
        return Observations.model_validate(data).restore(fresh, plan_id)
    except (ValueError, store.StoreError):
        return None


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


def _instructions(root: Path, value: str) -> str:
    """A project-relative instruction file or literal prose."""
    text = value.strip()
    if "\n" in value or len(text.encode()) > 1024:
        return value
    candidate = Path(text)
    # Explicit paths and text file names must resolve. Never follow a link out
    # of the approved project or silently turn a missing file into a prompt.
    named = text.startswith(("./", "../", "/")) or (
        not any(c.isspace() for c in text)
        and ("/" in text or candidate.suffix.lower() in {".md", ".txt", ".markdown"})
    )
    if not named:
        try:
            if not (root / candidate).is_file():
                return value
        except (OSError, ValueError):
            # Older Python versions raise for prose longer than NAME_MAX.
            return value
    try:
        path = (root / candidate).resolve()
        if candidate.is_absolute() or not path.is_relative_to(root.resolve()):
            raise PlanError("Instructions must be relative to the project")
        result = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError, RuntimeError) as exc:
        raise PlanError(f"Cannot read instructions file {text}") from exc
    if not result.strip():
        raise PlanError(f"Empty instructions file {text}")
    return result


def _persona(root: Path, participant: AgentConfig) -> tuple[str, dict[str, str]]:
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
    root: Path, participant: AgentConfig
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


def _mcp(root: Path, participant: AgentConfig) -> tuple[dict[str, dict[str, Any]], list[McpItem]]:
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


def load_mcp(
    root: Path, plan: Plan, remaining: set[str] | None = None
) -> dict[str, dict[str, dict[str, Any]]]:
    """Each seat's MCP servers for a run, only if they are still what its plan showed."""
    wanted = {
        seat.id: seat.mcp
        for seat in plan.seats
        if seat.mcp and (remaining is None or seat.id in remaining)
    }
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
    for name, files in skills.items():
        for relative, text in files.items():
            path = folder / name / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
    return tuple(folder / name for name in skills)


def workspace_for(
    seat_id: str, tool: AIToolID, *, root: Path, own_folder: Path | None, inputs: Inputs,
    inspection_root: Path | None = None,
) -> Any:
    """The crossby workspace a seat answers from.

    ``own_folder`` is where a folder of its own is provisioned (the caller
    cleans it up); ``None`` means the seat answers from the project.
    """
    if own_folder is None:
        return api.ProjectWorkspace(path=root, instructions=inputs.instructions.get(seat_id))
    with ExitStack() as stack:
        skills: tuple[Path, ...] = ()
        if captured := inputs.skills.get(seat_id):
            # Crossby copies the skill files during provision. Discard their
            # staging tree before dispatch even when setup fails part way.
            own_folder.parent.mkdir(parents=True, exist_ok=True)
            staging = stack.enter_context(
                tempfile.TemporaryDirectory(prefix=".skills-", dir=own_folder.parent)
            )
            skills = _write_skills(Path(staging), captured)
        servers = {
            name: MCPServerConfig(**entry) for name, entry in inputs.mcp.get(seat_id, {}).items()
        }
        if inspection_root is not None:
            servers = api.inspection_servers(tool, inspection_root, servers)
        return api.provision(
            api.OwnedWorkspaceSpec(
                path=own_folder,
                tool=tool,
                instructions=inputs.instructions.get(seat_id),
                skills=skills,
                files=inputs.persona_files.get(seat_id, {}),
                mcp_servers=servers,
            )
        )


def _seat(
    seat_id: str,
    role: str,
    seat: AgentConfig,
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
    skills: list[SkillItem] | None = None,
    mcp: list[McpItem] | None = None,
    quota_stack: ExitStack | None = None,
    paths: list[Path] | None = None,
) -> PlanSeat:
    family: str | None = None
    companies: list[str] = []
    source: str | None = None
    version: str | None = None
    restrictions: dict[str, str] = {}
    # A folder of its own is where a tool finds a persona or skills, not a wall: unless
    # the recipe asks for one, the seat may still read the project.
    project = own and not isolated
    # Asked for in the recipe; it takes effect only on a tool that needs it to search.
    wanted = seat.search_commands and seat.tool is not AIToolID.ANTIGRAVITY_CLI
    inspect = root.resolve() if not isolated and role == "participant" else None
    inspection = None
    try:
        if seat.tool is AIToolID.GROK and seat.effort is not None and not seat.model:
            raise ValueError("Choose an explicit Grok Build model to set reasoning effort.")
        with ExitStack() as close:
            lifetime = quota_stack if quota_stack is not None else close
            scratch = lifetime.enter_context(tempfile.TemporaryDirectory(prefix="comitia-check-"))
            workspace = workspace_for(
                seat_id,
                seat.tool,
                root=root,
                own_folder=Path(scratch) / "seat" if own else None,
                inputs=inputs,
                inspection_root=inspect if RestrictionChannel.MCP_TOOLS not in required else None,
            )
            if own:
                lifetime.callback(api.cleanup, workspace)
            # Provider settings can depend on the launch directory. An isolated
            # seat does not inherit the project's local provider overrides.
            try:
                found = api.route(seat.tool, seat.model, project=workspace.path, env=env, home=home)
                family, companies, source = found.family, list(found.companies), found.source
            except (api.RouteError, OSError):
                warnings.append(f"{seat_id}: its route cannot be determined. Provider unknown.")

            probe = AskRequest(
                backend=CliBackend(tool=seat.tool, model=seat.model, effort=seat.effort),
                prompt="preflight",
                workspace=workspace,
                timeout_seconds=timeout,
                require_blocked=required,
                inspection_root=inspect,
                readable_dirs=(root.resolve(),) if project else (),
                allow_search_commands=wanted,
            )
            report = preflight(probe)
            if paths is not None and not report.unmet:
                paths.append(workspace.path)
        version = report.provenance.installed_version
        inspection = inspection_methods(report.inspection)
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
        reads = "only its own folder and the inputs provided for this role"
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
        inspection=inspection,
        reads=reads,
        instructions_sha=digest,
        restrictions=dict(sorted(restrictions.items())),
        skills=skills or [],
        mcp=mcp or [],
    )


def _duration(seconds: float) -> str:
    if seconds >= 60 and seconds % 60 == 0:
        return f"{int(seconds // 60)}m"
    return f"{seconds:g}s"


def seat_label(seat: PlanSeat) -> str:
    if seat.tool == "human":
        return "human response"
    model = seat.model or "the tool's default model"
    effort = f" ({seat.effort})" if seat.effort else ""
    return f"{model}{effort}"


def _preview(text: str, limit: int = 100) -> str:
    flat = " ".join(text.split())
    if len(flat) <= limit:
        return flat
    return f"{flat[:limit].rstrip()}… ({len(text):,} characters)"


_APPROVAL_MEANS: dict[str, str] = {
    "host": "legacy host setting",
    "none": "runs without asking",
    "strict": "confirm once on the terminal or page",
}


def describe_format(plan: Plan) -> str:
    """How the participants talk, in a few words: ``a panel led by claude``."""
    return plan.format + (f" led by {plan.lead}" if plan.lead else "")


def render(plan: Plan, instructions: Mapping[str, str] | None = None) -> str:
    """The plan as the user reads it before approving."""
    told = instructions or {}
    lines = [f"Plan {plan.plan_id} · {plan.recipe} · {describe_format(plan)}", ""]
    if plan.launch_key:
        lines.append(f"Origin     {plan.origin} · launch {plan.launch_key}")
    for item in plan.material:
        lines.append(f"Material   {item.path} ({item.bytes:,} bytes, sha256 {item.sha256[:12]})")
    if plan.goal:
        lines.append(f"Goal       {plan.goal}")
    if plan.prior is not None:
        lines.append(f"Against    run {plan.prior}: recheck findings using earlier material")
    if plan.spec:
        spec = plan.spec
        if plan.format == "independent" and plan.prior is not None:
            lines.append(
                "Review     commit fresh findings before showing earlier findings and notes"
            )
        lines.append(
            f"Exchange {plan.visibility}, "
            f"{plan.max_rounds} round{'s' if plan.max_rounds != 1 else ''}, "
            f"{spec.attempts} attempt{'s' if spec.attempts != 1 else ''} per call"
        )
        for d in [plan.destination] if plan.destination else plan.pr_revisions:
            lines.append(f"PR         {d['repo']}#{d['pr']} at {d['head']}")
        if spec.lead and plan.lead in {s.id for s in plan.seats}:
            lines.append(f"Lead       {plan.lead} ({spec.lead.authority})")
        if plan.format == "delphi":
            rules = spec.exchange
            lines.append(
                f"Feedback   {rules.statistic} rounded to {rules.precision} places, "
                f"minimum {rules.minimum}. Stop below minimum or at the round limit."
            )
            lines.append("Small samples may reveal individual estimates by inference.")
        if plan.format == "critique":
            lines.append(f"Reviser    {spec.exchange.reviser} receives critiques on each version.")
            if plan.visibility == "private" and plan.lead:
                lines.append(f"Lead       {plan.lead} also receives private critiques at closing.")
        if plan.format in {"debate", "discussion"}:
            phases = (
                "opening, rebuttal, closing" if plan.format == "debate" else "discussion rounds"
            )
            lines.append(f"Schedule   {phases}. Peers read prior shared rounds only.")
            for key, occupant in spec.roles.items():
                if key != plan.lead:
                    lines.append(f"Speaker    {key} · {occupant.stance or 'open position'}")
        if plan.parameters:
            lines.append(f"Parameters {json.dumps(plan.parameters)}")
        if plan.source is not None:
            lines.append(f"Source     run {plan.source} · {plan.source_digest} (saved exchange)")
        lines.append("Reusable inputs: " + (", ".join(spec.reuse_inputs) or "none"))
        if spec.synthesizer:
            lines.append("Synthesizer inputs   " + ", ".join(spec.synthesizer.inputs))
        for name, out in spec.outputs.items():
            lines.append(
                f"Output     {name} ({out.type}, {out.source})"
                + (" · primary" if name == spec.primary else "")
                + (" · grouped by synthesizer" if out.grouping else "")
            )
    lines.append("")
    for seat in plan.seats:
        version = f" · {seat.tool} {seat.version}" if seat.version else f" · {seat.tool}"
        role = "lead" if seat.id == plan.lead else seat.role
        label = role.capitalize() if seat.id == role else f"{seat.id} ({role})"
        lines.append(f"{label}{version} · {seat_label(seat)}")
        if seat.id in told:
            lines.append(f"    is told: {_preview(told[seat.id])}")
        if seat.tool == "human":
            lines.append("    waits for a human reply to a projected request")
            continue
        if seat.companies:
            names = ", ".join(api.company_name(company) for company in seat.companies)
            lines.append(f"    sends the material to: {names}  [{seat.route_source}]")
        else:
            lines.append("    sends the material to: unknown")
        lines.append(f"    can read: {seat.reads}")
        if access := seat.inspection:
            lines.append(f"    built-in inspection: Git {access['git']}, search {access['search']}")
            if seat.needs_file_list:
                lines.append("    receives a path to the full project inventory")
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
    lines.append(f"Companies the material reaches: {reached}")
    lines.append(f"Required blocks: {', '.join(plan.require_blocked)}")
    lines.append(
        f"Sessions: at most {plan.max_sessions}, each up to {_duration(plan.turn_timeout)}"
    )
    lines.append(f"Approval: {plan.approval} ({_APPROVAL_MEANS[plan.approval]})")
    if plan.capacity:
        lines += ["", "Shared quota", *capacity.describe(plan.capacity)]
    if plan.refusals:
        lines += ["", "This plan is refused, and nothing will run:"]
        lines += [f"  - {reason}" for reason in plan.refusals]
    return terminal_lines(lines)


def terminal_lines(lines: Iterable[str]) -> str:
    """Only the renderer can insert line breaks or control the approval screen."""
    return "\n".join(
        "".join(c if c.isprintable() else ascii(c)[1:-1] for c in line) for line in lines
    )


class Recheck(BaseModel):
    refusals: list[str]
    quota_warning: str | None = None
    requires_new_plan: bool = False
    versions: dict[str, str | None] = Field(default_factory=dict)


def recheck(
    plan: Plan,
    inputs: Inputs,
    *,
    preflight: Preflight = api.preflight,
    approved: Approval | None = None,
    resuming: bool = False,
    calls: dict[str, Any] | None = None,
) -> Recheck:
    """Re-resolve dispatch against the captured plan and the current project."""
    if (
        not plan.spec
        or _hash(plan) != plan.plan_id
        or store.sha256(inputs.model_dump_json().encode()) != plan.inputs_sha
    ):
        return Recheck(refusals=["Approved inputs changed"])
    fresh, _ = bind(
        Path(plan.root),
        plan.recipe,
        plan.spec,
        [Path(m.path) for m in plan.material],
        goal=plan.goal,
        origin=plan.origin,
        launch_key=plan.launch_key,
        prior=plan.prior,
        source=plan.source,
        params=plan.parameters,
        preflight=preflight,
        approved_plan=plan,
        approved_inputs=inputs,
        previous_calls=calls,
        captured_only=resuming,
    )
    errors = list(fresh.refusals)
    current = effective_approval(plan.approval, approved)
    if effective_approval(current, fresh.approval) != current:
        errors.append("Required approval changed. Check again.")
    fresh.approval = plan.approval
    versions = {
        old.id: new.version
        for old, new in zip(plan.seats, fresh.seats, strict=False)
        if new.version != old.version
    }
    changed = not matches(plan, fresh)
    # A failed probe can itself change the hash. Only diagnose input drift
    # when the new preflight otherwise succeeded.
    requires_new_plan = changed and not errors
    if changed:
        errors.append("Approved inputs changed")
    warning = None
    if fresh.capacity and plan.format != "delphi":
        if fresh.capacity.exceeded:
            warning = "Quota may be too low for the estimated usage. Trying the selected tools."
        elif fresh.capacity.unknown:
            warning = "Quota or expected usage is unknown. Trying the selected tools."
    return Recheck(
        refusals=errors, versions=versions,
        requires_new_plan=requires_new_plan, quota_warning=warning,
    )


def has_contribution(spec: contract.Recipe, turns: Iterable[str]) -> bool:
    """Use the same evidence threshold for planning, execution and exit status."""
    if spec.exchange.type == "delphi":
        # No later round is possible without publishing the first aggregate.
        return sum(k.startswith("estimate-1-") for k in turns) >= spec.exchange.minimum
    return any(k != "synthesis" for k in turns)


def attempts_left(call: dict[str, Any], allowance: int) -> int:
    """The current recovery gets its own allowance, while usage counts every attempt."""
    return allowance + int(call.get("retry_from", 0)) - int(call.get("attempts", 0))


def schedule(
    spec: contract.Recipe,
    seats: list[PlanSeat],
    source_rows: list[visibility.Row] | None,
    prior: int | None,
    calls: dict[str, Any] | None = None,
    prior_evidence: dict[str, Any] | None = None,
    *,
    repeats: dict[str, int] | None = None,
) -> dict[str, str]:
    """Possible call IDs and occupants. Count unstarted rounds once when budgeting."""
    seen = calls or {}

    def exhausted(key: str, who: str) -> bool:
        call = seen.get(key, {})
        if call.get("state") == "committed":
            return False
        if call.get("state") == "started" and spec.roles[who].human:
            return False
        return bool(call.get("skip") or attempts_left(call, spec.attempts) <= 0)

    slots: dict[str, str] = {}
    lead, rounds = spec.lead_id, spec.exchange.max_rounds
    members = [who for who in spec.roles if who != lead]
    if source_rows is None:
        if spec.exchange.type == "independent":
            if spec.needs_responses:
                slots.update({f"response-{who}": who for who in members})
        elif spec.exchange.type in {"panel", "consultation"}:
            assert lead
            for n in range(rounds + 1):
                key = f"lead-{n}"
                slots[key] = lead
                dispatch = seen.get(key, {}).get("value") or {}
                if (
                    "final" in dispatch or seen.get(key, {}).get("final_only")
                    or n == rounds or exhausted(key, lead)
                ):
                    break
                current = {f"reply-{n}-{who}": who for who in dispatch.get("to", members)}
                slots.update(current)
                if repeats is not None and key not in seen:
                    repeats.update(dict.fromkeys(current, rounds - n))
                    repeats[key] = rounds - n
                    slots[f"lead-{rounds}"] = lead
                    break
        else:
            for n in range(rounds):
                if spec.exchange.type == "critique":
                    reviser = spec.exchange.reviser
                    assert reviser
                    current = {f"critique-{n}-{who}": who for who in members if who != reviser}
                    key = f"v{n + 1}"
                    current[key] = reviser
                    slots.update(current)
                    if exhausted(key, reviser):
                        # A failed revision returns before the closing verdict.
                        lead = None
                        break
                    if (seen.get(key, {}).get("value") or {}).get("stop"):
                        break
                else:
                    prefix = "estimate" if spec.exchange.type == "delphi" else "round"
                    current = {f"{prefix}-{n + 1}-{who}": who for who in members}
                    slots.update(current)
                    if (
                        spec.exchange.type == "delphi"
                        and sum(not exhausted(k, who) for k, who in current.items())
                        < spec.exchange.minimum
                    ):
                        break
                if repeats is not None and current.keys().isdisjoint(seen):
                    repeats.update(dict.fromkeys(current, rounds - n))
                    break
            if lead:
                slots["closing-lead"] = lead
    contributors = {who for k, who in slots.items() if not exhausted(k, who)}
    for seat in seats:
        if seat.id == contract.SYNTHESIZER_ID:
            slots["synthesis"] = seat.id
        elif "findings" in spec.kinds:
            # Interactive extraction requires a turn by the participant. A lead
            # may have already closed without ever asking a member to respond.
            closing = spec.closing_turn(seat.id)
            if source_rows is not None:
                own = visibility.own_turns(visibility.project(source_rows, seat.id), seat.id)
                eligible = bool(own) and (not closing or closing in own)
            else:
                eligible = seat.id in contributors and (
                    not closing or not exhausted(closing, seat.id)
                )
            if spec.exchange.type == "independent" or eligible:
                slots[f"claims-{seat.id}"] = seat.id
            if prior is not None and (
                spec.exchange.type != "independent" or not exhausted(f"claims-{seat.id}", seat.id)
            ):
                slots[f"judge-{seat.id}"] = seat.id
    if prior_evidence:
        from comitia.findings import Outcome

        prior_findings = Outcome.model_validate(prior_evidence["outcome"]).findings
        for who in spec.roles:
            claims = seen.get(f"claims-{who}", {})
            # Only independent reviews collect fresh claims before judging.
            fresh = spec.exchange.type == "independent" and (
                claims.get("state") != "committed" or bool(claims.get("value"))
            )
            if not any(
                finding.needs_judgment(
                    who, shared=spec.exchange.visibility == "shared", fresh=fresh
                )
                for finding in prior_findings
            ):
                slots.pop(f"judge-{who}", None)
    if "synthesis" in slots and source_rows is None:
        possible = (
            key for key, who in slots.items() if key != "synthesis" and not exhausted(key, who)
        )
        if not has_contribution(spec, possible):
            del slots["synthesis"]
    return slots


def unfinished(plan: Plan, inputs: Inputs, calls: dict[str, Any]) -> set[str]:
    """A completed role may still owe a later vote or synthesis."""
    from comitia.records import Ledger

    assert plan.spec
    rows = None
    if plan.source is not None:
        parent = Ledger(store.find_run(Path(plan.root), plan.source))
        rows = parent.snapshot(plan.source_digest)["records"]
    slots = schedule(
        plan.spec, plan.seats, rows, plan.prior, calls, inputs.prior_evidence, repeats={}
    )
    return {
        who
        for key, who in slots.items()
        if (call := calls.get(key, {})).get("state") != "committed"
        and not call.get("skip")
        and attempts_left(call, plan.spec.attempts) > 0
    }


def bind(
    root: Path,
    name: str,
    spec: contract.Recipe,
    material: list[Path],
    *,
    goal: str | None = None,
    origin: str | None = None,
    launch_key: str | None = None,
    source: int | None = None,
    prior: str | int | None = None,
    params: dict[str, Any] | None = None,
    preflight: Preflight = api.preflight,
    approved_plan: Plan | None = None,
    approved_inputs: Inputs | None = None,
    previous_calls: dict[str, Any] | None = None,
    captured_only: bool = False,
    catalog: tuple[str, str | None] | None = None,
) -> tuple[Plan, Inputs]:
    """Resolve a v2 recipe without contacting a model."""
    # Preserve the exact identity in already approved plans during replay.
    if approved_plan is not None:
        recipe_file = approved_plan.recipe_file
    elif catalog is not None:
        # The browser already resolved the exact source in a guarded directory.
        # A new probe might see a link or a different file at the project root.
        name, recipe_file = catalog
    else:
        name, recipe_file = catalog_identity(root, name)
    # Rechecks and the run store use the canonical project, even through aliases.
    root = root.resolve()
    if spec.description is not None:
        spec = spec.model_copy(update={"description": None})
    goal = (goal or "").strip() or None
    parent_digest = None
    source_rows = None
    incomplete = False
    parent: Plan | None = None
    supplied: set[str] = set()
    visible: set[str] | None = None
    if material:
        supplied.add("material")
    if goal or params:
        supplied.add("goal")
    grouping = any(o.grouping for o in spec.outputs.values())
    regroup = None
    extract = source is not None and spec.kinds == {"findings"} and not spec.synthesizer
    if source is not None:
        from comitia import control
        from comitia.records import Ledger, digest, verify

        if (
            goal
            or material
            or params
            or spec.parameters
            or (
                not extract
                and (
                    not spec.synthesizer
                    or any(
                        o.source != "synthesizer" and not o.grouping for o in spec.outputs.values()
                    )
                )
            )
        ):
            raise PlanError(
                "Source reuse takes authored outputs only and no new material or parameters"
            )
        folder = store.find_run(root, source)
        parent, _ = verify(folder)
        assert parent.spec
        ledger = Ledger(folder)
        pinned_digest = approved_plan.source_digest if approved_plan else None
        archived = pinned_digest in ledger.data.get("history", {})
        if not archived and control.turn_state(folder)[0] != "owner":
            raise PlanError("Cannot reuse a source during a private turn.")
        snapshot, reviewed, incomplete = ledger.generation(pinned_digest)
        source_rows = snapshot["records"]
        if (
            snapshot["plan"] != parent.plan_id
            or snapshot["run"] != source
            or parent.source is not None
        ):
            raise PlanError("Invalid exchange source")
        if parent.format == "delphi" and (
            extract
            or not spec.synthesizer
            or set(spec.synthesizer.inputs) - {"goal", "material", "aggregate"}
        ):
            raise PlanError("Restricted Delphi projection")
        if extract and (
            spec.effective_roles != parent.spec.effective_roles
            or spec.lead != parent.spec.lead
            or spec.exchange != parent.spec.exchange
            or parent.format == "independent"
            or "findings" in parent.spec.kinds
        ):
            raise PlanError("Extraction requires the original discussion roles without findings")
        if spec.synthesizer and set(spec.synthesizer.inputs) - set(parent.spec.reuse_inputs):
            raise PlanError("The source did not authorize these inputs")
        if (
            spec.synthesizer
            and spec.synthesizer.human
            and (
                any(r.human for r in parent.spec.roles.values())
                or (parent.spec.synthesizer and parent.spec.synthesizer.human)
            )
        ):
            raise PlanError("Cannot establish a blind human reviewer")
        if approved_plan is None and not ledger.reusable:
            raise PlanError("Source has no completed contributions to reuse")
        if spec.synthesizer:
            supplied = {row["kind"] for row in snapshot["records"]}
            # A successful review can legitimately yield an empty list of claims.
            empty_review = (
                "claims" in spec.synthesizer.inputs
                and reviewed
                and (parent.format == "independent" or parent.visibility == "shared")
            )
            visible = {r["kind"] for r in visibility.synthesizer_view(spec, snapshot["records"])}
            if empty_review:
                visible.add("claims")
            if not visible:
                raise PlanError("Source has no evidence visible to the requested synthesizer")
        if grouping:
            from comitia import findings as fd

            if "findings" not in parent.spec.kinds or (
                parent.format != "independent" and parent.visibility == "private"
            ):
                raise PlanError("No shareable findings")
            # The exchange stays sealed. Later author annotations belong to new plans.
            regroup = (
                approved_inputs.source_findings
                if approved_inputs is not None
                else {"outcome": fd.load(folder).model_dump(mode="json")}
            )
            if regroup is None:
                raise PlanError("Missing approved findings")
            grouped = fd.Outcome.model_validate(regroup["outcome"])
            if not grouped.matches_exchange(folder.id, source_rows):
                raise PlanError("Findings do not match the sealed participant claims")
            if approved_inputs is None:
                grouped.bind_annotations(source_rows)
                regroup = {"outcome": grouped.model_dump(mode="json")}
        elif visible and "claims" in visible:
            # Bind only dismissal status for visible claims. New author text is
            # outside the sealed exchange and is not a synthesis input.
            if approved_inputs is not None:
                regroup = approved_inputs.source_findings
            else:
                from comitia import findings as fd

                claims = {
                    row["id"]
                    for row in visibility.synthesizer_view(spec, source_rows)
                    if row["kind"] == "claims"
                }
                if claims:
                    dismissed = [
                        f.id
                        for f in fd.load(folder).findings
                        if f.id in claims and f.status == "dismissed"
                    ]
                    sealed = {
                        row["id"]
                        for row in source_rows or []
                        if row["kind"] == "claims"
                        and (row["value"].get("dismissal") or row["value"].get("closure"))
                    }
                    reopened = [
                        f.id
                        for f in fd.load(folder).findings
                        if f.id in claims & sealed and f.status == "open"
                    ]
                    if dismissed:
                        regroup = {"dismissed": dismissed}
                    if reopened:
                        regroup = {**(regroup or {"dismissed": []}), "reopened": reopened}
        parent_digest = digest(snapshot)
    if source is None and not goal and not material:
        raise PlanError("Supply a goal or material.")
    values = params or {}
    try:
        contract.validate_fields(spec.parameters, values)
        approval = effective_approval(load_settings(root).approval, spec.approval)
    except (ValueError, SettingsError) as exc:
        raise PlanError(str(exc)) from exc
    if captured_only:
        # records.verify already checked the original material and captured inputs.
        assert approved_plan is not None and approved_inputs is not None
        items, texts = approved_plan.material, approved_inputs.material
        revisions = (
            [approved_plan.destination] if approved_plan.destination else approved_plan.pr_revisions
        )
    else:
        items, texts = _read_material(root, material) if material else ([], {})
        revisions = []
        for item in items:
            sidecar = diffs.source(root, item.path)
            if sidecar and "pr" in sidecar:
                try:
                    revisions.append(
                        diffs.captured_revision(root, item.path, sidecar, texts[item.copy_name])
                    )
                except diffs.DiffError as exc:
                    raise PlanError(str(exc)) from exc
    if (origin is not None or launch_key is not None) and (
        not origin
        or not launch_key
        or source is not None
        or len(items) != 1
        or revisions
        or (not captured_only and diffs.source(root, items[0].path) is not None)
    ):
        raise PlanError("An integration requires one local file, an origin and a launch key")
    if spec.exchange.type == "critique" and source is None and len(items) != 1:
        raise PlanError("Critique requires one initial artifact")
    inputs = Inputs(material=texts, source_findings=regroup)
    if prior is not None:
        from comitia.revisions import resolve_prior

        if source is not None:
            raise PlanError("Choose source or prior")
        folder, parent, inputs.prior_evidence = resolve_prior(
            root,
            prior,
            name,
            spec,
            items,
            revisions,
            recipe_file=recipe_file,
            origin=origin,
            captured=approved_inputs.prior_evidence if approved_inputs else None,
            captured_only=captured_only,
        )
        prior = folder.id
    required = READ_ONLY.union(spec.require_blocked)
    if parent is not None:
        from comitia.records import saved_approval

        # Use the resolved plan. The recipe alone omits inherited restrictions.
        approval = effective_approval(approval, saved_approval(folder, parent))
        required = required.union(RestrictionChannel(c) for c in parent.require_blocked)
    refusals: list[str] = []
    warnings: list[str] = []
    if spec.providers is not None and (not approved_plan or approved_plan.providers is None):
        warnings.append("Ignoring the legacy providers list. Destinations depend on each tool.")
    if incomplete:
        warnings.append("Some source contributions are missing. This run will remain partial.")
    seats: list[PlanSeat] = []
    speakers = spec.roles if source is None or extract else {}
    if spec.synthesizer:
        if warning := visibility.synthesizer_warning(spec, supplied):
            warnings.append(warning)
        if warning := visibility.exchange_warning(spec, visible):
            warnings.append(warning)
        speakers[contract.SYNTHESIZER_ID] = spec.synthesizer
    remaining = set(speakers)
    if captured_only:
        assert approved_plan and approved_inputs
        remaining = unfinished(approved_plan, approved_inputs, previous_calls or {})
        inputs.instructions = approved_inputs.instructions
        inputs.skills = approved_inputs.skills
        inputs.persona_files = approved_inputs.persona_files
        inputs.mcp = load_mcp(root, approved_plan, remaining)
    flexible = {who for who, role in speakers.items() if role.capacity_candidates}
    groups: list[list[capacity.Option]] = []
    preview = None
    with ExitStack() as stack:
        for who, role in speakers.items():
            is_synthesizer = who == contract.SYNTHESIZER_ID
            label = "synthesizer" if is_synthesizer else "participant"
            if who not in remaining:
                assert approved_plan
                groups.append([capacity.Option(approved_plan.seat(who))])
                continue
            if role.instructions and not captured_only:
                inputs.instructions[who] = _instructions(root, role.instructions)
            if role.tool is None:
                groups.append(
                    [
                        capacity.Option(
                            PlanSeat(
                                id=who,
                                role=label,
                                tool="human",
                                model=None,
                                effort=None,
                                family=None,
                                companies=[],
                                route_source=None,
                                version=None,
                                folder="none",
                                reads="projected request only",
                                instructions_sha=None,
                                restrictions={},
                            )
                        )
                    ]
                )
                continue
            participant = AgentConfig(
                id=who,
                tool=role.tool,
                model=role.model,
                effort=role.effort,
                persona=role.persona,
                skills=role.skills,
                mcp=role.mcp,
            )
            skills: list[SkillItem] = []
            servers: list[McpItem] = []
            if captured_only:
                assert approved_plan
                recorded = approved_plan.seat(who)
                skills, servers = recorded.skills, recorded.mcp
            else:
                if role.persona:
                    inputs.instructions[who], inputs.persona_files[who] = _persona(
                        root, participant
                    )
                if role.skills:
                    inputs.skills[who], skills = _skills(root, participant)
                if role.mcp:
                    inputs.mcp[who], servers = _mcp(root, participant)
            saved = approved_plan.seat(who) if approved_plan else None
            isolated = (
                RestrictionChannel.READS_OUTSIDE_WORKSPACE in required
                or spec.exchange.type == "delphi"
                or (parent is not None and parent.format == "delphi")
                # Keep previously isolated writers inside their approved folder on resume.
                or (saved is not None and saved.folder == "own" and not saved.project)
            )
            blocked = (
                required.union({RestrictionChannel.READS_OUTSIDE_WORKSPACE})
                if isolated
                else required
            )
            variants = [participant]
            if role.capacity_candidates:
                # Only explicit models can be matched to an account pool.
                choices = [
                    *([participant] if participant.model else []),
                    *(
                        participant.model_copy(
                            update={"tool": c.tool, "model": c.model, "effort": c.effort}
                        )
                        for c in role.capacity_candidates
                    ),
                ]
                variants = list(dict.fromkeys(choices))
                # Never change the approved occupant on resume, or attribute a
                # recheck or extracted finding to a different reviewer.
                fixed = approved_plan or (
                    parent if prior is None and who != contract.SYNTHESIZER_ID else None
                )
                if fixed:
                    pinned = fixed.seat(who)
                    variants = [
                        v
                        for v in variants
                        if (v.tool.value, v.model, v.effort)
                        == (pinned.tool, pinned.model, pinned.effort)
                    ]
                    if not variants:
                        raise PlanError(f"{who}: approved binding is no longer a candidate")
            group: list[capacity.Option] = []
            for agent in variants:
                errors: list[str] = []
                notes: list[str] = []
                paths: list[Path] = []
                seat = _seat(
                    who,
                    label,
                    agent,
                    root=root,
                    own=bool(isolated or role.persona or skills or servers),
                    isolated=isolated,
                    required=blocked,
                    inputs=inputs,
                    timeout=spec.turn_timeout,
                    preflight=preflight,
                    env=None,
                    home=None,
                    refusals=errors,
                    warnings=notes,
                    skills=skills,
                    mcp=servers,
                    quota_stack=stack if flexible else None,
                    paths=paths,
                )
                group.append(capacity.Option(seat, paths[0] if paths else None, errors, notes))
            groups.append(group)

        chosen = tuple(group[0] for group in groups)
        if flexible:
            calls_so_far = previous_calls or {}
            repeats: dict[str, int] = {}
            slots = schedule(
                spec,
                [item.seat for item in chosen],
                source_rows,
                prior,
                calls_so_far,
                inputs.prior_evidence,
                repeats=repeats,
            )
            # Keep the approved upper bound stable, but do not reserve quota
            # for calls the captured inputs already rule out.
            if source_rows is None and spec.synthesizer:
                possible = visibility.expected_evidence(spec)
                if items:
                    possible.add("material")
                if goal or values:
                    possible.add("goal")
                if possible.isdisjoint(spec.synthesizer.inputs):
                    slots.pop("synthesis", None)
            demand: dict[str, dict[str, int]] = {}
            for key, who in slots.items():
                call = calls_so_far.get(key, {})
                left = attempts_left(call, spec.attempts) * repeats.get(key, 1)
                if (
                    speakers[who].human
                    or call.get("state") == "committed"
                    or call.get("skip")
                    or left <= 0
                ):
                    continue
                kind = capacity.workflow(spec.exchange.type, key)
                counts = demand.setdefault(who, {})
                counts[kind] = counts.get(kind, 0) + left
            chosen, preview = capacity.allocate(groups, demand, refusals)
        for selected in chosen:
            seats.append(selected.seat)
            if not flexible:
                refusals.extend(selected.refusals)
            warnings.extend(selected.warnings)
    exchange_type = spec.exchange.type
    rounds = 1 if exchange_type == "independent" else spec.exchange.max_rounds

    by_role: Counter[str] = Counter()
    repeats = {}
    for key, who in schedule(spec, seats, source_rows, prior, repeats=repeats).items():
        by_role[who] += repeats.get(key, 1)

    def sessions(seat: PlanSeat) -> int:
        return 0 if seat.tool == "human" else by_role[seat.id]

    calls = sum(sessions(s) for s in seats)
    plan = Plan(
        origin=origin,
        launch_key=launch_key,
        version=2,
        destination=revisions[0] if len(revisions) == 1 else None,
        pr_revisions=revisions if len(revisions) > 1 else [],
        source=source,
        source_digest=parent_digest,
        spec=spec,
        parameters=values,
        root=str(root.resolve()),
        recipe=name,
        recipe_file=recipe_file,
        recipe_sha=store.sha256(spec.model_dump_json().encode()),
        format=spec.exchange.type,
        goal=goal,
        prior=prior,
        material=items,
        seats=seats,
        companies=sorted({c for s in seats for c in s.companies}),
        providers=approved_plan.providers if approved_plan else None,
        require_blocked=sorted(c.value for c in required),
        turn_timeout=spec.turn_timeout,
        lead=spec.lead_id,
        visibility=spec.exchange.visibility,
        max_rounds=rounds,
        max_sessions=calls * spec.attempts,
        refusals=refusals,
        warnings=warnings,
        approval=approval,
        inputs_sha=store.sha256(inputs.model_dump_json().encode()),
    )
    plan._capacity = preview
    plan.plan_id = _hash(plan)
    return plan, inputs
