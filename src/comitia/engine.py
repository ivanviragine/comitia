"""Running an approved plan: first views, verdicts on earlier findings, a report.

In `answers` every session is a ``crossby.api.ask``: fresh, unattended and
read-only. In a consultation or panel the participants first discuss the
material in a panel on comitia's own engine (``comitia.discussion``), every
seat read-only, the lead included; then each, in a fresh ask given the
discussion, lists the points it raised, citing its own turns. That list is its
first view.

A run on revised material has each reviewer form its first view in fresh
sessions given no earlier findings; only in a later session does it see them,
with their IDs and the author's notes, and give each a verdict.

The product, not a model, decides what is resolved (evidence checked against
this run's copy of the material) and guarantees that every finding a
participant stated is in the outcome, alone or merged.
"""

from __future__ import annotations

import contextlib
import json
import os
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeVar
from uuid import uuid4

from crossby import api
from crossby.api import (
    AIToolID,
    AskRequest,
    AskResult,
    AskStatus,
    CliBackend,
    EffortLevel,
    RestrictionChannel,
)

from comitia import capacity, prompts, store, usage
from comitia import findings as fd
from comitia.discussion import api as discussion
from comitia.discussion.converse import Role, StopReason
from comitia.discussion.journal import ConversationEvent, EventType, read_journal
from comitia.discussion.panel import Lead, Member, PanelSpec
from comitia.plan import (
    ATTEMPTS_PER_TURN,
    IMPORTED_FILE,
    WRITER_ID,
    Inputs,
    Plan,
    PlanSeat,
    capacity_loads,
    load_mcp,
    workspace_for,
)
from comitia.prompts import AnswerError, RawFinding, Said, SecondLook

T = TypeVar("T")
Panel = Callable[..., Any]

# The discussion's own journal, kept in the run so a stopped run can continue it.
DISCUSSION_FILE = "discussion.jsonl"
# The panel engine names the lead's seat in its events this way.
_LEAD = "lead"
# A discussion that ended this way is over: a resumed run keeps it as it is.
_DISCUSSION_OVER = frozenset({StopReason.ANSWERED, StopReason.ROUND_LIMIT, StopReason.TIMEOUT})

# A tool that cannot list folders or search when unattended (unless the seat may run
# search commands) is told the project's files, at most this many. It then opens real
# paths instead of guessing names, which otherwise can take a turn's whole time.
FILE_LIST_LIMIT = 300
# Seconds before a session refused with a retryable error is started again.
RETRY_PAUSE_SECONDS = 5.0

# Tools given each answer's JSON form, to hold their model to it. Gemini 4 Neon, asked
# in the prompt alone, answered twice in prose with no JSON, and lost its findings.
# Claude Code and Codex answer in the form the prompt asks for.
_HELD_TO_FORM = frozenset({AIToolID.ANTIGRAVITY_CLI.value})


class _StoppedError(Exception):
    """The run was told to stop."""


@dataclass
class _Seat:
    plan: PlanSeat
    workspace: Any
    owned: bool


@dataclass
class _Views:
    """What one participant produced."""

    first_turn: str | None = None
    raw: list[RawFinding] = field(default_factory=list)
    second_turn: str | None = None
    second: SecondLook | None = None
    failures: list[fd.Failure] = field(default_factory=list)


def prepare(root: Path, plan: Plan, inputs: Inputs) -> store.RunFolder:
    """Create the run's folder with the approved plan and a copy of the material."""
    run = store.create_run(root)
    run.material.mkdir()
    for name, text in inputs.material.items():
        (run.material / name).write_text(text, encoding="utf-8")
    store.write_json(run.plan, plan.dump())
    store.write_json(run.inputs, inputs.model_dump(mode="json"))
    run.update_state(status="starting", started=store.now(), recipe=plan.recipe, pid=None)
    return run


@dataclass
class _Discussion:
    """What a consultation or panel left: its messages, and how it ended."""

    said: list[Said]
    failures: list[fd.Failure]
    # Why the run cannot go on, when the discussion itself failed.
    failed: str | None = None


class _Execution:
    def __init__(
        self,
        run: store.RunFolder,
        ask: Callable[..., AskResult],
        cancel: threading.Event,
        panel: Panel,
        continue_panel: Panel | None = None,
        resuming: bool = False,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.run = run
        # The pause before a session is started again after a retryable refusal.
        self._sleep = sleep
        # What the run says at the top of its report besides failures.
        self.notes: list[str] = []
        self.resuming = resuming
        self.continue_panel = continue_panel or discussion.continue_panel
        self.plan = Plan.model_validate(store.read_json(run.plan))
        self.inputs = Inputs.model_validate(store.read_json(run.inputs))
        self.ask = ask
        self.panel = panel
        self.cancel = cancel
        self.log = store.EventLog(run.events, run_id=str(run.id))
        self.root = Path(self.plan.root)
        self.material = [
            (item.path, (run.material / item.copy_name).read_text(encoding="utf-8"))
            for item in self.plan.material
        ]
        self.current_text = run.material_text()
        self._turns = 0
        self._lock = threading.Lock()
        self.seats: dict[str, _Seat] = {}
        self._baselines: dict[int, str | None] = {}
        self._files: tuple[list[str], int] | None = None
        # A discussion's panel turn numbers, as this run's turn ids, and each seat's tool
        # version as the panel's preflight found it.
        self._panel_turns: dict[int, str] = {}
        self._versions: dict[str, Any] = {}
        # Folders of their own provisioned for a discussion's members, cleaned up at the end.
        self._discussion_folders: list[Any] = []
        self.required = frozenset(RestrictionChannel(name) for name in self.plan.require_blocked)
        # A resumed run's committed answers, by seat and phase: kept, not asked again.
        self._kept: dict[tuple[str, str], tuple[str, str]] = {}
        if resuming:
            self._restore()

    def _restore(self) -> None:
        """Take up a stopped run: its turn numbers, its discussion's, and what it committed."""
        for event in store.read_events(self.run.events):
            data = event.data
            turn = str(data.get("turn") or "")
            if turn.startswith("t") and turn[1:].isdigit():
                self._turns = max(self._turns, int(turn[1:]))
            number = data.get("panel_turn")
            if isinstance(number, int):
                self._panel_turns[number] = turn
            if event.type is EventType.MESSAGE_COMMITTED and data.get("phase") != "discussion":
                key = (str(data.get("participant")), str(data.get("phase")))
                self._kept[key] = (turn, str(data.get("text") or ""))

    # -- sessions ---------------------------------------------------------------

    def _open_seats(self) -> None:
        # Read again, never stored: refused if a server is not what the plan showed.
        self.inputs.mcp = load_mcp(self.root, self.plan)
        for seat in self.plan.seats:
            own = seat.folder == "own"
            workspace = workspace_for(
                seat.id,
                AIToolID(seat.tool),
                root=self.root,
                own_folder=self.run.participants / seat.id if own else None,
                inputs=self.inputs,
            )
            self.seats[seat.id] = _Seat(plan=seat, workspace=workspace, owned=own)

    def _refresh_capacity(self) -> None:
        approved = self.plan
        if not approved.capacity_seats:
            return
        left = remaining(self.run) if self.resuming else None
        loads: list[capacity.Load] = []
        for seat_id, seat in self.seats.items():
            writer = seat_id == WRITER_ID
            rounds = int(approved.max_rounds or 0) if not writer and not approved.imported else 0
            if seat.plan.companies:
                route = api.route(
                    AIToolID(seat.plan.tool), seat.plan.model, project=seat.workspace.path
                )
                if (
                    set(route.companies) != set(seat.plan.companies)
                    or route.family != seat.plan.family
                ):
                    raise store.StoreError(f"{seat_id}: the approved provider route changed.")

            discussion_sessions = (
                (rounds + 1) * 2 if rounds and seat_id == approved.lead else rounds
            )
            analysis_sessions = ATTEMPTS_PER_TURN * (
                2 if approved.prior is not None and not writer else 1
            )
            loads.extend(
                capacity_loads(
                    seat.plan,
                    seat.workspace.path,
                    analysis_sessions=left.analysis_sessions.get(seat_id, 0)
                    if left
                    else analysis_sessions,
                    discussion_sessions=left.discussion_sessions.get(seat_id, 0)
                    if left
                    else discussion_sessions,
                    continuing=bool(left and left.continuing_discussion),
                )
            )
        readings = capacity.observations(loads)
        evidence = capacity.assess(loads, readings)
        for load in loads:
            if (
                load.seat in approved.capacity_seats
                and load.target is not None
                and not capacity.eligible(readings[load.target])
            ):
                raise store.StoreError(f"{load.seat}: the approved seat lost verified headroom.")
        if evidence.exceeded:
            names = ", ".join(dict.fromkeys(pool.name for pool in evidence.exceeded))
            raise store.StoreError(f"The approved plan exceeds current quota in {names}.")

    def _close_seats(self) -> None:
        owned = [seat.workspace for seat in self.seats.values() if seat.owned]
        for workspace in [*owned, *self._discussion_folders]:
            # If a participant wrote into its own folder, it stays, inside the run.
            with contextlib.suppress(api.WorkspaceError):
                api.cleanup(workspace)

    def _next_turn(self) -> str:
        with self._lock:
            self._turns += 1
            return f"t{self._turns}"

    def turn(
        self,
        seat_id: str,
        phase: str,
        prompt: str,
        parse: Callable[[str | None], T],
        form: dict[str, Any] | None = None,
    ) -> tuple[str | None, T | None, str | None]:
        """One turn, retried once; ``(turn id, parsed answer, why it failed)``.

        ``form``: the answer's JSON form, which a tool in :data:`_HELD_TO_FORM` is given
        to check the answer against itself.
        """
        seat = self.seats[seat_id]
        plan = seat.plan
        cause = "no attempt was made"
        sent = prompt
        schema = form if plan.tool in _HELD_TO_FORM else None
        for attempt in range(1, ATTEMPTS_PER_TURN + 1):
            if self.cancel.is_set():
                raise _StoppedError
            turn_id = self._next_turn()
            attempt_id = f"comitia:{uuid4().hex}"
            before = None
            if plan.id in self.plan.capacity_seats and plan.model is not None:
                load = capacity_loads(
                    plan, seat.workspace.path, analysis_sessions=1, discussion_sessions=0
                )[0]
                if load.target is not None:
                    before = capacity.observations([load], estimate_runs=False)[load.target]
                if not capacity.eligible(before):
                    return None, None, "The approved seat no longer has verified quota headroom."
            started = self.log.emit(
                EventType.TURN_STARTED,
                turn=turn_id,
                participant=seat_id,
                phase=phase,
                attempt=attempt,
                attempt_id=attempt_id,
            )
            request = AskRequest(
                backend=CliBackend(
                    tool=AIToolID(plan.tool),
                    model=plan.model,
                    effort=EffortLevel(plan.effort) if plan.effort else None,
                ),
                prompt=sent,
                workspace=seat.workspace,
                timeout_seconds=self.plan.turn_timeout,
                response_schema=schema,
                require_blocked=(
                    self.required - {RestrictionChannel.SHELL_WRITES}
                    if plan.commands
                    else self.required
                ),
                readable_dirs=(self.root.resolve(),) if plan.project else (),
                allow_search_commands=plan.commands,
            )
            try:
                result = self.ask(request, cancel=self.cancel)
            except api.AskError as exc:
                # Refused before the agent started. Trying again changes nothing, unless
                # crossby says the refusal may pass (a version probe that timed out, say).
                self.log.emit(
                    EventType.TURN_FINISHED,
                    turn=turn_id,
                    participant=seat_id,
                    phase=phase,
                    status="refused",
                    attempt_id=attempt_id,
                    error=str(exc),
                )
                if getattr(exc, "retryable", False) and attempt < ATTEMPTS_PER_TURN:
                    who = "the report writer" if seat_id == WRITER_ID else seat_id
                    with self._lock:
                        self.notes.append(
                            f"{who}'s session was refused before it started ({exc}); "
                            "it was started again"
                        )
                    self._sleep(RETRY_PAUSE_SECONDS)
                    continue
                return None, None, f"refused before it started: {exc}"
            metrics = result.usage.model_dump(mode="json") if result.usage is not None else None
            finished = self.log.emit(
                EventType.TURN_FINISHED,
                turn=turn_id,
                participant=seat_id,
                phase=phase,
                attempt_id=attempt_id,
                status=result.status.value,
                error=result.error,
                failure_reason=result.failure_reason.value if result.failure_reason else None,
                duration_seconds=result.duration_seconds,
                usage=metrics,
                provenance=result.provenance.model_dump(mode="json"),
                restrictions=[item.model_dump(mode="json") for item in result.restrictions],
                denials=list(result.denials),
            )
            try:
                if result.status is AskStatus.CANCELLED or (
                    not result.succeeded and self.cancel.is_set()
                ):
                    raise _StoppedError
                if not result.succeeded:
                    cause = result.error or f"the session ended {result.status.value}"
                    if result.status is AskStatus.TIMED_OUT:
                        # The same turn would most likely run out of time again, doubling the wait.
                        return None, None, f"{cause}; not tried again, as it used all its time"
                    continue
                text = result.text
                if text is None and isinstance(result.output, api.JsonOutput):
                    # A tool that checked the answer's form gives the object itself.
                    text = json.dumps(result.output.value, ensure_ascii=False)
                self.log.emit(
                    EventType.MESSAGE_COMMITTED,
                    turn=turn_id,
                    participant=seat_id,
                    phase=phase,
                    text=text or "",
                    tool=plan.tool,
                    version=result.provenance.installed_version,
                    model=result.provenance.observed_model or plan.model,
                    effort=plan.effort,
                    family=plan.family,
                )
                try:
                    return turn_id, parse(text), None
                except AnswerError as exc:
                    cause = f"its answer could not be read: {exc}"
                    sent = prompt + prompts.repair(str(exc))
            finally:
                usage.record(
                    attempt_id=attempt_id,
                    project=self.root,
                    working_dir=seat.workspace.path,
                    tool=result.provenance.tool,
                    model=result.provenance.observed_model
                    or result.provenance.requested_model
                    or plan.model,
                    effort=plan.effort,
                    workflow=capacity.REVIEW_WORKFLOW,
                    started_at=started.ts,
                    finished_at=finished.ts,
                    outcome=result.status.value,
                    metrics=metrics,
                    source="crossby.ask",
                    before=before,
                )
        return None, None, cause

    def _files_for(self, seat_id: str) -> tuple[list[str], int] | None:
        """The project's files, for a seat that cannot list folders or search."""
        plan = self.plan.seat(seat_id)
        isolated = RestrictionChannel.READS_OUTSIDE_WORKSPACE in self.required
        if api.has_search_tool(AIToolID(plan.tool), search_commands=plan.commands) or isolated:
            return None
        if self._files is None:
            self._files = api.project_files(self.root, FILE_LIST_LIMIT)
        return self._files

    # -- the discussion of a consultation or panel ----------------------------------

    def _backend(self, seat: PlanSeat) -> CliBackend:
        return CliBackend(
            tool=AIToolID(seat.tool),
            model=seat.model,
            effort=EffortLevel(seat.effort) if seat.effort else None,
        )

    def _member_workspace(self, seat: PlanSeat, lead: str, *, provision: bool) -> Any:
        """Where a participant the lead questions answers from, told its part.

        One with a folder of its own reads its instructions from that folder's files,
        so the discussion gets a folder of its own beside it: the persona, skills and
        servers, plus what the discussion tells it. ``provision=False`` only names the
        seat, for reading the discussion's journal.
        """
        own = seat.folder == "own"
        text = prompts.member_instructions(
            self.material,
            lead=lead,
            instructions=self.inputs.instructions.get(seat.id),
            files=self._files_for(seat.id),
            own=own,
            project=str(self.root) if seat.project else None,
        )
        if not own or not provision:
            return api.ProjectWorkspace(path=self.root, instructions=text)
        told = self.inputs.model_copy(
            update={"instructions": {**self.inputs.instructions, seat.id: text}}
        )
        told.mcp = self.inputs.mcp
        workspace = workspace_for(
            seat.id,
            AIToolID(seat.tool),
            root=self.root,
            own_folder=self.run.participants / f"{seat.id}.discussion",
            inputs=told,
        )
        self._discussion_folders.append(workspace)
        return workspace

    def _panel_spec(self, *, provision: bool = True) -> PanelSpec:
        plan = self.plan
        lead = plan.seat(str(plan.lead))
        others = [seat for seat in plan.participants if seat.id != lead.id]
        members = tuple(
            Member(
                id=seat.id,
                backend=self._backend(seat),
                workspace=self._member_workspace(seat, lead.id, provision=provision),
                readable_dirs=(self.root.resolve(),) if seat.project else (),
            )
            for seat in others
        )
        rounds = int(plan.max_rounds or 1)
        return PanelSpec(
            goal=prompts.lead_goal(
                self.material,
                plan.goal,
                others=[seat.id for seat in others],
                instructions=self.inputs.instructions.get(lead.id),
                files=self._files_for(lead.id),
            ),
            lead=Lead(backend=self._backend(lead), folder=self.root, read_only=True),
            members=members,
            visibility="shared" if plan.visibility == "shared" else "private",
            max_rounds=rounds,
            # Room for every turn the plan counts, one after another.
            timeout_seconds=plan.turn_timeout * (rounds + 1 + rounds * len(others)),
            turn_timeout_seconds=plan.turn_timeout,
            require_blocked=self.required,
            capacity_seats=frozenset(
                _LEAD if seat_id == plan.lead else seat_id
                for seat_id in plan.capacity_seats
                if seat_id != WRITER_ID
            ),
        )

    def _seat_of(self, participant: Any) -> str:
        return str(self.plan.lead) if participant == _LEAD else str(participant)

    def _mirror(self, event: ConversationEvent) -> None:
        """Copy a panel event into the run's own events, under this run's turn ids."""
        try:
            data = event.data
            seat_id = self._seat_of(data.get("participant"))
            if event.type is EventType.PARTICIPANT_READY:
                self._versions[seat_id] = data.get("version")
                return
            number = data.get("turn")
            if not isinstance(number, int):
                return
            turn_id = self._turn_for(number)
            common = {
                "turn": turn_id,
                "participant": seat_id,
                "phase": "discussion",
                "panel_turn": number,
            }
            if isinstance(data.get("attempt_id"), str):
                common["attempt_id"] = data["attempt_id"]
            if event.type is EventType.TURN_STARTED:
                self.log.emit(EventType.TURN_STARTED, **common, attempt=1)
            elif event.type is EventType.TURN_FINISHED:
                seat = self.plan.seat(seat_id)
                self.log.emit(
                    EventType.TURN_FINISHED,
                    **common,
                    status=data.get("status"),
                    launched=data.get("launched"),
                    error=data.get("error"),
                    failure_reason=data.get("failure_reason"),
                    duration_seconds=data.get("duration_seconds"),
                    usage=data.get("usage"),
                    denials=data.get("denials") or [],
                    provenance={
                        "tool": seat.tool,
                        "observed_model": data.get("observed_model"),
                        "installed_version": self._versions.get(seat_id),
                    },
                )
            elif event.type is EventType.MESSAGE_COMMITTED:
                seat = self.plan.seat(seat_id)
                self.log.emit(
                    EventType.MESSAGE_COMMITTED,
                    **common,
                    text=data.get("text") or "",
                    recipients=[self._seat_of(item) for item in data.get("recipients") or []],
                    final=bool(data.get("done")),
                    tool=seat.tool,
                    version=self._versions.get(seat_id),
                    model=seat.model,
                    effort=seat.effort,
                    family=seat.family,
                )
        except Exception:  # pragma: no cover - a sink that raises is dropped by the journal
            return

    def _turn_for(self, number: int) -> str:
        """This run's turn id for a panel turn number, given once."""
        with self._lock:
            if number not in self._panel_turns:
                self._turns += 1
                self._panel_turns[number] = f"t{self._turns}"
            return self._panel_turns[number]

    def _discussion(self) -> Any:
        """The consultation or panel: run, or for a resumed run kept or continued."""
        spec = self._panel_spec()
        path = self.run.path / DISCUSSION_FILE
        if self.resuming and path.is_file():
            earlier = discussion.read_panel(spec, path)
            if earlier.stop_reason in _DISCUSSION_OVER:
                return earlier
            # On from where it stopped, within the messages the plan allowed the lead.
            return self.continue_panel(
                spec,
                path,
                on_event=self._mirror,
                cancel=self.cancel,
                added_rounds=max(int(self.plan.max_rounds or 0) - earlier.dispatches, 0),
            )
        return self.panel(spec, on_event=self._mirror, events_path=path, cancel=self.cancel)

    def _discuss(self) -> _Discussion:
        """Run the consultation or panel; what it said, and whether the run can go on."""
        plan = self.plan
        result = self._discussion()
        said = [
            Said(
                turn=self._turn_for(turn.number),
                sender=self._seat_of(turn.sender),
                recipients=tuple(self._seat_of(item) for item in turn.recipients),
                text=turn.text,
                final=turn.done,
            )
            for turn in result.turns
        ]
        failures = [
            fd.Failure(
                who=self._seat_of(member),
                phase="discussion",
                cause=f"gave no answer to message {dispatch}: {reason}",
            )
            for dispatch, member, reason in result.member_failures
        ]
        reason = result.stop_reason
        if reason is StopReason.INTERRUPTED and self.cancel.is_set():
            raise _StoppedError
        if reason in {StopReason.FAILED, StopReason.INTERRUPTED}:
            return _Discussion(said, failures, failed=f"the discussion failed: {result.error}")
        if reason is StopReason.ROUND_LIMIT:
            failures.append(
                fd.Failure(
                    who=str(plan.lead),
                    phase="discussion",
                    cause=f"used all {plan.max_rounds} messages without a final answer",
                )
            )
        elif reason is StopReason.TIMEOUT:
            failures.append(
                fd.Failure(
                    who="the discussion",
                    phase="discussion",
                    cause=f"stopped on its time limit: {result.error}",
                )
            )
        if not any(item.sender == plan.lead for item in said):
            return _Discussion(said, failures, failed="the lead sent no message")
        return _Discussion(said, failures)

    def _imported(self) -> list[Said]:
        """An imported consultation's messages, logged as this run's discussion turns.

        A resumed run keeps the ones it logged, by the journal's own turn number,
        and logs any it had not reached.
        """
        logged = {
            int(event.data["imported"]): event.data
            for event in store.read_events(self.run.events)
            if event.type is EventType.MESSAGE_COMMITTED
            and event.data.get("phase") == "discussion"
            and isinstance(event.data.get("imported"), int)
        }
        consultation = discussion.read_conversation(self.run.path / IMPORTED_FILE)
        lead = str(self.plan.lead)
        other = next(seat.id for seat in self.plan.participants if seat.id != lead)
        usage.record_imported(
            self.root,
            read_journal(self.run.path / IMPORTED_FILE),
            {
                role.value: (seat.tool, seat.model, seat.effort)
                for role, seat in (
                    (Role.ASKER, self.plan.seat(lead)),
                    (Role.RESPONDER, self.plan.seat(other)),
                )
            },
        )
        said: list[Said] = []
        for turn in consultation.turns:
            if turn.number in logged:
                data = logged[turn.number]
                said.append(
                    Said(
                        turn=str(data["turn"]),
                        sender=str(data["participant"]),
                        recipients=tuple(data.get("recipients") or ()),
                        text=str(data.get("text") or ""),
                        final=bool(data.get("final")),
                    )
                )
                continue
            sender = lead if turn.role is Role.ASKER else other
            final = turn.is_final_answer
            recipients = () if final else ((other,) if sender == lead else (lead,))
            seat = self.plan.seat(sender)
            turn_id = self._next_turn()
            self.log.emit(
                EventType.MESSAGE_COMMITTED,
                turn=turn_id,
                participant=sender,
                phase="discussion",
                text=turn.text,
                recipients=list(recipients),
                final=final,
                tool=seat.tool,
                model=seat.model,
                effort=seat.effort,
                family=seat.family,
                imported=turn.number,
            )
            said.append(Said(turn_id, sender, recipients, turn.text, final))
        return said

    # -- phases -----------------------------------------------------------------

    def _first(
        self, seat_id: str, said: list[Said] | None
    ) -> tuple[str, str, Callable[..., Any], dict[str, Any]]:
        """A seat's first-view turn: its phase, prompt, how its answer is read, and its form."""
        if said is not None:
            own = [item.turn for item in said if item.sender == seat_id]
            return (
                "points raised",
                prompts.points_raised(
                    self.material, said, participant=seat_id, lead=str(self.plan.lead)
                ),
                lambda text: prompts.parse_points(text, seat_id, own),
                prompts.POINTS_FORM,
            )
        isolated = RestrictionChannel.READS_OUTSIDE_WORKSPACE in self.required
        return (
            "first view",
            prompts.first_view(
                self.material,
                self.plan.goal,
                isolated=isolated,
                own=self.seats[seat_id].owned,
                project=str(self.root) if self.seats[seat_id].plan.project else None,
                commands=self.seats[seat_id].plan.commands,
                files=self._files_for(seat_id),
            ),
            lambda text: prompts.parse_first_view(text, seat_id),
            prompts.FIRST_VIEW_FORM,
        )

    def _review(
        self,
        seat_id: str,
        earlier: list[fd.Finding],
        prior_text: str | None,
        said: list[Said] | None = None,
    ) -> _Views:
        views = _Views()
        phase, prompt, parse, form = self._first(seat_id, said)
        kept = self._reuse(seat_id, phase, parse)
        turn_id: str | None
        cause: str | None
        if kept is not None:
            turn_id, raw, cause = kept[0], kept[1], None
        else:
            turn_id, raw, cause = self.turn(seat_id, phase, prompt, parse, form)
        if raw is None or turn_id is None:
            views.failures.append(fd.Failure(who=seat_id, phase=phase, cause=str(cause)))
            return views
        views.first_turn, views.raw = turn_id, raw
        if self.plan.prior is None:
            return views
        # Verdicts are kept only beside the first view they answered.
        kept_verdicts = (
            self._reuse(seat_id, "verdicts", prompts.parse_second_look) if kept else None
        )
        second: SecondLook | None
        if kept_verdicts is not None:
            turn_id, second, cause = kept_verdicts[0], kept_verdicts[1], None
        else:
            turn_id, second, cause = self.turn(
                seat_id,
                "verdicts",
                prompts.second_look(
                    self.material,
                    own=raw,
                    earlier=earlier,
                    prior_material=prior_text,
                    current_material=self.current_text,
                    prior_run=self.plan.prior,
                    commands=self.seats[seat_id].plan.commands,
                ),
                prompts.parse_second_look,
                prompts.SECOND_LOOK_FORM,
            )
        if second is None or turn_id is None:
            views.failures.append(fd.Failure(who=seat_id, phase="verdicts", cause=str(cause)))
            return views
        views.second_turn, views.second = turn_id, second
        return views

    def _reuse(
        self, seat_id: str, phase: str, parse: Callable[[str | None], T]
    ) -> tuple[str, T] | None:
        """A resumed run's committed answer for this seat and phase, if it reads."""
        kept = self._kept.get((seat_id, phase))
        if kept is None:
            return None
        try:
            return kept[0], parse(kept[1])
        except AnswerError:
            return None

    def _ref(self, seat_id: str, turn: str) -> fd.TurnRef:
        return fd.TurnRef(run=self.run.id, turn=turn, participant=seat_id)

    def _credit(self, finding: fd.Finding, seat_id: str, turn: str) -> None:
        if seat_id not in finding.raised_by:
            finding.raised_by.append(seat_id)
        family = self.plan.seat(seat_id).family
        if family and family not in finding.families:
            finding.families.append(family)
        ref = self._ref(seat_id, turn)
        if ref not in finding.turns:
            finding.turns.append(ref)

    def _baseline(self, finding: fd.Finding, prior_text: str | None) -> str | None:
        """The material as it was when ``finding`` was raised: what evidence must differ from.

        Comparing with the run that raised it, not merely the last run, lets a finding
        that a run wrongly left open be resolved by a later one.
        """
        if finding.first_run not in self._baselines:
            try:
                text: str | None = store.RunFolder(self.root, finding.first_run).material_text()
            except (OSError, store.StoreError, KeyError):
                text = prior_text
            self._baselines[finding.first_run] = text
        return self._baselines[finding.first_run]

    def _judge_earlier(
        self,
        earlier: list[fd.Finding],
        views: dict[str, _Views],
        prior_text: str | None,
        outcome: fd.Outcome,
    ) -> set[str]:
        """Give every earlier finding its verdict; return the fresh findings it absorbed."""
        by_id = {finding.id: finding for finding in earlier}
        consumed: set[str] = set()
        raised_again: dict[str, list[str]] = {}
        for seat_id, view in views.items():
            if view.second is None or view.first_turn is None:
                continue
            own = {item.ref: item for item in view.raw}
            # A reviewer that itself calls a finding resolved is not raising it again:
            # what it linked there is a related, new point, and stays one.
            called_resolved = {vote.finding for vote in view.second.votes if vote.resolved}
            for ref, target in view.second.same_as.items():
                finding = by_id.get(target)
                if ref not in own or finding is None or target in called_resolved:
                    continue
                if finding.status == "open":
                    consumed.add(ref)
                    raised_again.setdefault(finding.id, []).append(seat_id)
                    self._credit(finding, seat_id, view.first_turn)
                elif finding.status == "dismissed":
                    # A reviewer can object, citing a turn, but cannot reopen it.
                    consumed.add(ref)
                    finding.objections.append(
                        fd.Objection(
                            run=self.run.id,
                            participant=seat_id,
                            text=f"raised it again: {own[ref].title}",
                            turn=self._ref(seat_id, view.first_turn),
                        )
                    )
            if view.second_turn is None:
                continue
            for target, text in view.second.objections.items():
                finding = by_id.get(target)
                if finding is not None and finding.status == "dismissed":
                    finding.objections.append(
                        fd.Objection(
                            run=self.run.id,
                            participant=seat_id,
                            text=text,
                            turn=self._ref(seat_id, view.second_turn),
                        )
                    )

        for finding in earlier:
            if finding.status != "open":
                continue
            verified: list[tuple[str, str, str, str]] = []
            still_open: list[tuple[str, str]] = []
            for seat_id, view in views.items():
                if view.second is None or view.second_turn is None:
                    continue
                for vote in view.second.votes:
                    if vote.finding != finding.id:
                        continue
                    if not vote.resolved:
                        still_open.append((seat_id, view.second_turn))
                        self._credit(finding, seat_id, view.second_turn)
                        if vote.comment:
                            finding.remarks.append(f"still open, says {seat_id}: {vote.comment}")
                        continue
                    if not (vote.evidence_kind and vote.evidence_text):
                        finding.remarks.append(
                            f"{seat_id} called it resolved without evidence, which does not count"
                        )
                        continue
                    ok, why = fd.check_evidence(
                        vote.evidence_kind,
                        vote.evidence_text,
                        current=self.current_text,
                        prior=self._baseline(finding, prior_text),
                    )
                    if ok:
                        verified.append(
                            (seat_id, view.second_turn, vote.evidence_kind, vote.evidence_text)
                        )
                    else:
                        finding.remarks.append(
                            f"{seat_id} called it resolved, but its evidence did not check: {why}"
                        )
            again = raised_again.get(finding.id, [])
            if verified and not still_open and not again:
                seat_id, turn, kind, text = verified[0]
                finding.status = "resolved"
                finding.evidence = fd.Evidence(
                    kind=kind,
                    text=text,
                    turn=self._ref(seat_id, turn),
                    run=self.run.id,
                )
                for other, other_turn, _kind, _text in verified:
                    cited = self._ref(other, other_turn)
                    if cited not in finding.turns:
                        finding.turns.append(cited)
                finding.history.append(fd.HistoryEntry(run=self.run.id, status="resolved"))
                continue
            note = None
            if verified:
                note = "reviewers disagree on whether it is resolved"
                positions = [
                    fd.Position(
                        participant=seat_id,
                        position=f"resolved, citing {kind} “{text}”",
                        turns=[self._ref(seat_id, turn)],
                    )
                    for seat_id, turn, kind, text in verified
                ]
                positions += [
                    fd.Position(
                        participant=seat_id,
                        position="still open",
                        turns=[self._ref(seat_id, turn)],
                    )
                    for seat_id, turn in still_open
                ]
                positions += [
                    fd.Position(participant=seat_id, position="raised it again, unprompted")
                    for seat_id in again
                    if seat_id not in {name for name, _turn in still_open}
                ]
                outcome.disagreements.append(
                    fd.Disagreement(topic=f"Whether {finding.id} is resolved", positions=positions)
                )
            elif not still_open and not again and not finding.remarks:  # nobody said anything
                note = "no participant gave a verdict"
                finding.remarks.append("no participant gave a verdict, so it stays open")
            finding.history.append(fd.HistoryEntry(run=self.run.id, status="open", note=note))
        return consumed

    def _merge_new(
        self,
        raw: list[RawFinding],
        views: dict[str, _Views],
        next_number: int,
        outcome: fd.Outcome,
        earlier: list[fd.Finding] | None = None,
    ) -> list[fd.Finding]:
        """New findings from what the participants stated; none is ever left out.

        A merged finding the writer says is the same concern as an earlier open one
        credits its sources there; as a dismissed one, it is their objection there. Neither
        gets a new ID. Each statement ends up in exactly one place.
        """
        if not raw:
            return []
        by_ref = {item.ref: item for item in raw}
        by_id = {finding.id: finding for finding in earlier or ()}
        first_turn = {seat_id: view.first_turn for seat_id, view in views.items()}
        _turn, answer, cause = self.turn(
            WRITER_ID,
            "report",
            prompts.writer(
                raw,
                report_instructions=self.plan.report_instructions,
                labels={seat.id: seat.id for seat in self.plan.participants},
                discussion=self.plan.discussion,
                earlier=earlier or (),
            ),
            prompts.parse_writer,
            prompts.WRITER_FORM,
        )
        if answer is None:
            outcome.failures.append(
                fd.Failure(
                    who="the report writer",
                    phase="report",
                    cause=f"{cause}; findings are listed unmerged, as each participant stated them",
                )
            )
        used: set[str] = set()
        new: list[fd.Finding] = []

        def add(title: str, detail: str, severity: str, sources: list[RawFinding]) -> fd.Finding:
            finding = fd.Finding(
                id=f"F{next_number + len(new)}",
                title=title,
                detail=detail,
                severity="blocker" if severity == "blocker" else "advice",
                first_run=self.run.id,
                history=[fd.HistoryEntry(run=self.run.id, status="open", note="raised")],
                quotes=list(dict.fromkeys(s.quote for s in sources if s.quote.strip())),
            )
            for source in sources:
                # In a discussion: where it raised the point, then where it listed it.
                for turn in (*source.turns, first_turn.get(source.participant)):
                    if turn is not None:
                        self._credit(finding, source.participant, turn)
            new.append(finding)
            return finding

        for merged in answer.findings if answer is not None else ():
            sources = []
            for ref in merged.sources:
                if ref in by_ref and ref not in used:
                    used.add(ref)
                    sources.append(by_ref[ref])
            if not sources:
                continue  # A finding with no source is the writer's own; it has no turn.
            target = by_id.get(merged.same_as)
            if target is not None and target.status == "open":
                for point in sources:
                    for turn in (*point.turns, first_turn.get(point.participant)):
                        if turn is not None:
                            self._credit(target, point.participant, turn)
                continue
            if target is not None and target.status == "dismissed":
                # As in _judge_earlier: an objection on it, never a second finding.
                for seat_id in dict.fromkeys(item.participant for item in sources):
                    turn = first_turn.get(seat_id)
                    objected = any(
                        item.run == self.run.id and item.participant == seat_id
                        for item in target.objections
                    )
                    if turn is not None and not objected:
                        target.objections.append(
                            fd.Objection(
                                run=self.run.id,
                                participant=seat_id,
                                text=f"raised it again: {merged.title}",
                                turn=self._ref(seat_id, turn),
                            )
                        )
                continue
            stated = "blocker" if any(item.severity == "blocker" for item in sources) else "advice"
            detail = merged.summary or " ".join(item.detail for item in sources)
            # The writer may raise a merged finding to a blocker, never lower one a
            # reviewer called a blocker.
            severity = "blocker" if stated == "blocker" else merged.severity or stated
            finding = add(merged.title, detail, severity, sources)
            if target is not None:  # resolved earlier: raised again, so it is new
                finding.remarks.append(f"the same concern as {target.id}, resolved earlier")
        for item in raw:
            if item.ref not in used:
                add(item.title, item.detail, item.severity, [item])

        for topic, stances in answer.disagreements if answer is not None else ():
            positions = []
            for stance in stances:
                # Where each source was said (in a discussion, its own turns there first,
                # then where it was listed), each turn once.
                refs: list[fd.TurnRef] = []
                for ref in stance.sources:
                    source = by_ref.get(ref)
                    if source is None:
                        continue
                    for turn in (*source.turns, first_turn.get(source.participant)):
                        cited = self._ref(source.participant, turn) if turn else None
                        if cited is not None and cited not in refs:
                            refs.append(cited)
                positions.append(
                    fd.Position(
                        participant=stance.participant, position=stance.position, turns=refs
                    )
                )
            outcome.disagreements.append(fd.Disagreement(topic=topic, positions=positions))
        return new

    # -- the run ----------------------------------------------------------------

    def execute(self) -> dict[str, Any]:
        plan = self.plan
        self.run.update_state(status="running", pid=os.getpid())
        if self.resuming:
            self.log.emit(EventType.CONVERSATION_CONTINUED, run=self.run.id, plan_id=plan.plan_id)
        else:
            self._started()
        try:
            return self._finish(**self._body())
        except _StoppedError:
            return self._finish(status="stopped", reason="the run was stopped before it ended")
        except Exception as exc:
            return self._finish(status="failed", reason=f"the run could not go on: {exc}")
        finally:
            self._close_seats()

    def _started(self) -> None:
        plan = self.plan
        self.log.emit(
            EventType.CONVERSATION_STARTED,
            run=self.run.id,
            plan_id=plan.plan_id,
            recipe=plan.recipe,
            format=plan.format,
            prior=plan.prior,
            material=[item.model_dump(mode="json") for item in plan.material],
            participants=[seat.model_dump(mode="json") for seat in plan.seats],
        )

    def _body(self) -> dict[str, Any]:
        plan = self.plan
        outcome = fd.Outcome(run=self.run.id, prior=plan.prior)
        earlier: list[fd.Finding] = []
        prior_text: str | None = None
        if plan.prior is not None:
            prior_run = store.RunFolder(self.root, plan.prior)
            earlier = fd.load(prior_run).findings
            for finding in earlier:
                finding.new = False
                finding.remarks = []
            try:
                prior_text = prior_run.material_text()
            except (OSError, store.StoreError, KeyError):
                prior_text = None

        self._open_seats()
        self._refresh_capacity()
        said: list[Said] | None = None
        if plan.imported is not None:
            said = self._imported()
        elif plan.discussion:
            discussion = self._discuss()
            outcome.failures.extend(discussion.failures)
            if discussion.failed is not None:
                return {"status": "failed", "reason": discussion.failed}
            said = discussion.said
        ids = [seat.id for seat in plan.participants]
        with ThreadPoolExecutor(max_workers=len(ids)) as pool:
            results = list(
                pool.map(lambda seat_id: self._review(seat_id, earlier, prior_text, said), ids)
            )
        if self.cancel.is_set():
            raise _StoppedError
        views = dict(zip(ids, results, strict=True))
        for view in views.values():
            outcome.failures.extend(view.failures)
        answered = [seat_id for seat_id, view in views.items() if view.first_turn is not None]
        if not answered:
            causes = "; ".join(f"{item.who}: {item.cause}" for item in outcome.failures)
            return {"status": "failed", "reason": f"no participant gave a first view ({causes})"}

        consumed = self._judge_earlier(earlier, views, prior_text, outcome)
        raw = [item for view in views.values() for item in view.raw if item.ref not in consumed]
        next_number = max((finding.number for finding in earlier), default=0) + 1
        new = self._merge_new(raw, views, next_number, outcome, earlier)
        if self.cancel.is_set():
            raise _StoppedError
        outcome.findings = [*earlier, *new]
        outcome.notes = list(self.notes)
        store.write_json(self.run.findings, outcome.model_dump(mode="json"))

        from comitia import report

        report.write(self.run)
        if outcome.failures:
            names = ", ".join(dict.fromkeys(item.who for item in outcome.failures))
            return {"status": "partial", "reason": f"finished with failures: {names}"}
        return {"status": "done", "reason": None}

    def _finish(self, *, status: str, reason: str | None) -> dict[str, Any]:
        self.log.emit(EventType.CONVERSATION_FINISHED, status=status, reason=reason)
        return self.run.update_state(status=status, reason=reason, ended=store.now(), pid=None)


def execute(
    run: store.RunFolder,
    *,
    ask: Callable[..., AskResult] = api.ask,
    panel: Panel = discussion.panel,
    continue_panel: Panel | None = None,
    cancel: threading.Event | None = None,
    resume: bool = False,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Run the plan in ``run``'s folder to its end; returns the run's final state.

    With ``resume`` the run takes up from where it stopped: what it committed is
    kept, a discussion that had not ended carries on in its own sessions, and only
    what is missing runs, then the report.
    """
    execution = _Execution(
        run, ask, cancel or threading.Event(), panel, continue_panel, resuming=resume, sleep=sleep
    )
    return execution.execute()


# A run that ended without its report: it can take up from where it stopped.
RESUMABLE = frozenset({"stopped", "failed", "interrupted"})


@dataclass
class Remaining:
    """What resuming a run keeps, what it still runs, and the most sessions it can use."""

    kept: list[str]
    todo: list[str]
    max_sessions: int
    analysis_sessions: dict[str, int] = field(default_factory=dict)
    discussion_sessions: dict[str, int] = field(default_factory=dict)
    continuing_discussion: bool = False


class ResumeError(Exception):
    """The run cannot be resumed now: another resumption got there first, or it ended."""


@contextlib.contextmanager
def _claimed(run: store.RunFolder) -> Iterator[None]:
    """Hold the run's claim: one process at a time decides whether it resumes."""
    import fcntl

    with (run.path / ".claim").open("a+") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def claim_resume(run: store.RunFolder, approved_via: str, changes: list[str] | None = None) -> None:
    """Mark an approved resumption of ``run``, if it can still resume; else :class:`ResumeError`.

    The check and the change are made under the run's claim, so two resumptions
    approved at once (two pages, or a page and the terminal) start it only once.
    """
    with _claimed(run):
        why = resumable(run)
        if why is not None:
            raise ResumeError(why)
        mark_resumed(run, approved_via, changes)


def mark_resumed(run: store.RunFolder, approved_via: str, changes: list[str] | None = None) -> None:
    """Make an approved resumption of ``run`` ready to execute, recording the approval.

    ``changes``: tools updated since the plan, which the user saw when approving.
    """
    state = run.read_state()
    resumed = {"at": store.now(), "approved_via": approved_via, "changes": list(changes or [])}
    run.update_state(
        status="starting",
        reason=None,
        ended=None,
        resuming=True,
        resumed_at=store.now(),
        resumes=[*state.get("resumes", []), resumed],
    )


def resumable(run: store.RunFolder) -> str | None:
    """Why ``run`` cannot be resumed, or ``None`` when it can."""
    from comitia import control

    status = control.current_status(run.read_state())
    if status in RESUMABLE:
        return None
    if status in control.ACTIVE:
        return f"Run {run.id} is still {status}."
    if status in {"done", "partial"}:
        return f"Run {run.id} ended with its report ({status}); to review again, run the recipe."
    return f"Run {run.id} cannot be resumed (status: {status})."


def remaining(run: store.RunFolder) -> Remaining:
    """What resuming ``run`` would keep and run, and the most sessions that can take."""
    execution = _Execution(run, api.ask, threading.Event(), discussion.panel, resuming=True)
    plan = execution.plan
    kept: list[str] = []
    todo: list[str] = []
    analysis_sessions: dict[str, int] = {}
    discussion_sessions: dict[str, int] = {}
    continuing_discussion = False
    lead_limit = 2 if plan.capacity_seats else 1
    if plan.discussion and plan.imported is None:
        rounds = int(plan.max_rounds or 0)
        path = run.path / DISCUSSION_FILE
        spec = execution._panel_spec(provision=False)
        earlier = discussion.read_panel(spec, path) if path.is_file() else None
        if earlier is not None and earlier.stop_reason in _DISCUSSION_OVER:
            kept.append(f"the discussion ({len(earlier.turns)} messages)")
        elif earlier is not None:
            if earlier.turns:
                kept.append(f"the discussion so far ({len(earlier.turns)} messages)")
            added = max(rounds - earlier.dispatches, 0)
            more = (
                f"{added} more message{'' if added == 1 else 's'}" if added else "no more messages"
            )
            todo.append(f"the discussion, from where it stopped (the lead may send {more})")
            # The lead's turns, and each other participant's reply to the message it owed
            # and to every message added.
            continuing_discussion = True
            discussion_sessions = {
                seat.id: (added + 1) * lead_limit if seat.id == plan.lead else added + 1
                for seat in plan.participants
            }
        else:
            todo.append("the discussion")
            discussion_sessions = {
                seat.id: (rounds + 1) * lead_limit if seat.id == plan.lead else rounds
                for seat in plan.participants
            }
    first = "points raised" if plan.discussion else "first view"
    for seat in plan.participants:

        def reads(text: str | None, who: str = seat.id) -> list[RawFinding]:
            return prompts.parse_first_view(text, who)

        readable = execution._reuse(seat.id, first, reads)
        phases = [(first, readable is not None)]
        if plan.prior is not None:
            verdicts = readable is not None and (
                execution._reuse(seat.id, "verdicts", prompts.parse_second_look) is not None
            )
            phases.append(("verdicts", verdicts))
        for phase, have in phases:
            if have:
                kept.append(f"{seat.id}'s {phase}")
            else:
                todo.append(f"{seat.id}'s {phase}")
                analysis_sessions[seat.id] = analysis_sessions.get(seat.id, 0) + ATTEMPTS_PER_TURN
    todo.append("the report")
    analysis_sessions[WRITER_ID] = ATTEMPTS_PER_TURN
    return Remaining(
        kept=kept,
        todo=todo,
        max_sessions=sum(analysis_sessions.values()) + sum(discussion_sessions.values()),
        analysis_sessions=analysis_sessions,
        discussion_sessions=discussion_sessions,
        continuing_discussion=continuing_discussion,
    )
