"""Findings: one point a participant raises, with an identity that lasts from run to run.

A finding keeps its ID, its verdicts and any dismissal across runs. It becomes
resolved only with evidence this module checks against the run's own copy of
the material; a participant (or the author's agent) saying "fixed" never counts.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from comitia import locking, store

Status = Literal["open", "resolved", "dismissed"]
Severity = Literal["blocker", "advice"]
# Shorter quotes match too easily to be evidence of anything.
MIN_EVIDENCE_CHARS = 12
_QUOTE_MARKS = " \t\n\"'`“”‘’…."


class FindingError(Exception):
    """A finding cannot be found, or cannot be changed as asked."""


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TurnRef(_Model):
    run: int
    turn: str
    participant: str


class Evidence(_Model):
    """Why a finding is resolved: text the product found (or found gone) in the material."""

    kind: Literal["quote", "deletion"]
    text: str
    # The turn that said this evidence addresses the finding.
    turn: TurnRef
    run: int


class HistoryEntry(_Model):
    run: int
    status: Status
    note: str | None = None


class Objection(_Model):
    run: int
    participant: str
    text: str
    turn: TurnRef


class Dismissal(_Model):
    note: str
    at: str


class Note(_Model):
    text: str
    at: str


class Finding(_Model):
    id: str
    title: str
    detail: str = ""
    severity: Severity = "advice"
    status: Status = "open"
    first_run: int
    # A citation on its own does not prove the wording or quotes were replaced.
    refreshed_in: int | None = Field(default=None, exclude_if=lambda value: value is None)
    # True when this run raised it for the first time.
    new: bool = True
    raised_by: list[str] = Field(default_factory=list)
    families: list[str] = Field(default_factory=list)
    turns: list[TurnRef] = Field(default_factory=list)
    evidence: Evidence | None = None
    history: list[HistoryEntry] = Field(default_factory=list)
    objections: list[Objection] = Field(default_factory=list)
    dismissal: Dismissal | None = None
    notes: list[Note] = Field(default_factory=list)
    # The words of the material its reviewers quoted the last time they raised it.
    quotes: list[str] = Field(default_factory=list)
    # What this run observed about it, e.g. a "fixed" claim with no evidence.
    remarks: list[str] = Field(default_factory=list)

    def needs_judgment(self, who: str, *, shared: bool, fresh: bool) -> bool:
        """The author can also link a fresh claim to a closed finding."""
        mine = who in self.raised_by
        return (self.status == "open" and (shared or mine)) or (fresh and mine)

    def matches_claim(self, original: dict[str, Any] | None) -> bool:
        """Authenticate participant content independently of the author's annotations."""
        return original is not None and all(
            original.get(key) == getattr(self, key)
            for key in ("title", "detail", "severity", "quotes", "raised_by")
        )

    @property
    def number(self) -> int:
        return int(self.id[1:])


class Position(_Model):
    participant: str
    position: str
    turns: list[TurnRef] = Field(default_factory=list)


class Disagreement(_Model):
    topic: str
    positions: list[Position] = Field(default_factory=list)


class Failure(_Model):
    who: str
    phase: str
    cause: str


class Outcome(_Model):
    """What a run concluded: ``findings.json``."""

    run: int
    prior: int | None = None
    findings: list[Finding] = Field(default_factory=list)
    disagreements: list[Disagreement] = Field(default_factory=list)
    failures: list[Failure] = Field(default_factory=list)
    # What else the run says at the top of its report, such as a session started again.
    notes: list[str] = Field(default_factory=list)

    def matches_exchange(self, run: int, rows: list[dict[str, Any]]) -> bool:
        """Each sealed claim has exactly one entry in the annotated review."""
        claims = [row for row in rows if row["kind"] == "claims"]
        originals = {row["id"]: row["value"] for row in claims}
        if (
            self.run != run
            or len(claims) != len(originals)
            or len(claims) != len(self.findings)
            or originals.keys() != {f.id for f in self.findings}
        ):
            return False
        for finding in self.findings:
            raw = originals[finding.id]
            if not finding.matches_claim(raw):
                return False
            original = Finding.model_validate(raw)
            if (
                original.id != finding.id
                or original.first_run != finding.first_run
                or original.refreshed_in != finding.refreshed_in
                or original.turns != finding.turns
            ):
                return False
        return True

    def bind_annotations(self, rows: list[dict[str, Any]]) -> None:
        """Freeze sealed content and author annotations before showing the plan."""
        claims = {row["id"]: row["value"] for row in rows if row["kind"] == "claims"}
        for index, finding in enumerate(self.findings):
            original = Finding.model_validate(claims[finding.id])
            original.notes = finding.notes
            if finding.status == "dismissed" and finding.dismissal:
                original.status, original.dismissal = finding.status, finding.dismissal
                if not any(e.status == "dismissed" for e in original.history):
                    original.history.extend(e for e in finding.history if e.status == "dismissed")
            self.findings[index] = original

    def get(self, finding_id: str) -> Finding:
        wanted = finding_id.strip().upper()
        for finding in self.findings:
            if finding.id == wanted:
                return finding
        raise FindingError(f"No finding {finding_id} in run {self.run}.")


# -- evidence ------------------------------------------------------------------


def normalise(text: str) -> str:
    """Text as compared for evidence: runs of whitespace are one space."""
    return " ".join(text.split())


_DIFF_FILE = re.compile(r"^diff --git ", re.MULTILINE)
_DIFF_HUNK = re.compile(r"^@@ ", re.MULTILINE)


def _readings(text: str) -> tuple[str, ...]:
    """The normalised texts a quote or a deletion is looked for in.

    Plain material has one reading. A unified diff is read as the text it
    leaves: once as written, with its markers and headers but without its
    removed lines, so a quote copied from the diff with its "+" still matches;
    and once per hunk without line markers, so a quote may wrap across lines
    of one hunk. Hunk headers keep hunks and files apart in the first reading,
    so no reading joins them, and text only on removed lines is in neither.
    """
    if not (_DIFF_FILE.search(text) and _DIFF_HUNK.search(text)):
        return (normalise(text),)
    lines = text.splitlines()
    readings = [normalise("\n".join(line for line in lines if not line.startswith("-")))]
    hunks: list[list[str]] = [[]]
    for line in lines:
        if line.startswith(("diff --git ", "@@ ")):
            hunks.append([])
        elif line[:1] in ("+", " ") and not line.startswith("+++"):
            hunks[-1].append(line[1:])
    readings.extend(normalise("\n".join(hunk)) for hunk in hunks if hunk)
    return tuple(readings)


def check_evidence(
    kind: str, text: str, *, current: str | tuple[str, ...], prior: str | tuple[str, ...] | None
) -> tuple[bool, str | None]:
    """Whether ``text`` is real evidence of a change; ``(ok, why not)``.

    ``prior`` is the material as it was when the finding was raised. A quote
    must be text of the revised material that the earlier material did not
    have. A deletion must be text the earlier material had and the revised
    material does not. Unchanged material therefore never yields evidence.
    """
    if prior is None:
        return False, "the earlier run's copy of the material is gone"
    wanted = normalise(text.strip(_QUOTE_MARKS))
    if len(wanted) < MIN_EVIDENCE_CHARS:
        return False, f"the evidence is shorter than {MIN_EVIDENCE_CHARS} characters"

    # A phrase must appear in a single file or draft. Joining captures can
    # manufacture a quote across the boundary between unrelated versions.
    def readings(sources: str | tuple[str, ...]) -> tuple[str, ...]:
        if isinstance(sources, str):
            return _readings(sources)
        return tuple(item for source in sources for item in _readings(source))

    now, before = readings(current), readings(prior)
    if now == before:
        return False, "the material did not change"
    if kind == "quote":
        if not any(wanted in reading for reading in now):
            return False, "the quote is not in the revised material"
        if any(wanted in reading for reading in before):
            return False, "the quoted text was already in the earlier material"
        return True, None
    if kind == "deletion":
        if not any(wanted in reading for reading in before):
            return False, "the text cited as deleted was not in the earlier material"
        if any(wanted in reading for reading in now):
            return False, "the text cited as deleted is still in the material"
        return True, None
    return False, f"`{kind}` is not a kind of evidence"


# -- the author's log --------------------------------------------------------


def load(run: store.RunFolder) -> Outcome:
    """A run's findings as the run left them, plus what the author did since."""
    if not run.findings.is_file():
        state = run.read_state()
        reason = state.get("reason") or f"its status is {state.get('status', 'unknown')}"
        raise FindingError(f"Run {run.id} has no findings: {reason}.")
    outcome = Outcome.model_validate(store.read_json(run.findings))
    return apply_annotations(run, outcome)


def apply_annotations(run: store.RunFolder, outcome: Outcome) -> Outcome:
    """Apply local notes and dismissals to the supplied findings."""
    for entry in _author_entries(run.author):
        try:
            finding = outcome.get(str(entry.get("finding", "")))
        except FindingError:
            continue
        if entry.get("kind") == "dismiss":
            finding.status = "dismissed"
            finding.dismissal = Dismissal(note=str(entry["text"]), at=str(entry["at"]))
            finding.history.append(
                HistoryEntry(run=run.id, status="dismissed", note="dismissed by the author")
            )
        elif entry.get("kind") == "note":
            finding.notes.append(Note(text=str(entry["text"]), at=str(entry["at"])))
    return outcome


def _author_entries(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    entries = []
    # Split bytes first so a torn UTF-8 sequence cannot invalidate earlier lines.
    for line in path.read_bytes().splitlines():
        # A line cut short by a crash is skipped, not a reason to lose the report.
        try:
            entry = json.loads(line.decode("utf-8")) if line.strip() else None
        except ValueError:
            continue
        if not isinstance(entry, dict):
            continue
        if entry.get("kind") == "dismiss_many":
            batch = entry.get("entries")
            if isinstance(batch, list) and all(
                isinstance(item, dict)
                and item.get("kind") == "dismiss"
                and all(k in item for k in ("finding", "text", "at"))
                for item in batch
            ):
                entries.extend(batch)
        elif "text" in entry and "at" in entry:
            entries.append(entry)
    return entries


def _append(run: store.RunFolder, entry: dict[str, Any]) -> None:
    line = json.dumps(entry, ensure_ascii=False).encode("utf-8") + b"\n"
    with locking.exclusive(run.path / ".export"), run.author.open("a+b") as handle:
        if handle.tell():
            handle.seek(-1, 2)
            if handle.read(1) != b"\n":
                line = b"\n" + line
        handle.write(line)


def dismiss(run: store.RunFolder, finding_id: str, note: str) -> Finding:
    """Record the author's dismissal; later runs keep the finding dismissed and show it."""
    return dismiss_many(run, [(finding_id, note)])[0]


def dismiss_many(run: store.RunFolder, pairs: list[tuple[str, str]]) -> list[Finding]:
    """Revalidate the whole approval and exclude posts until every dismissal is saved."""
    from comitia import records

    with records.lease(run):
        current = load(run)
        if not pairs or len({key.strip().upper() for key, _ in pairs}) != len(pairs):
            raise FindingError("Choose one or more distinct findings.")
        entries = []
        for finding_id, note in pairs:
            if not note.strip():
                raise FindingError("A dismissal needs a note saying why.")
            finding = current.get(finding_id)
            if finding.status != "open":
                raise FindingError(
                    f"{finding.id} is {finding.status}; only an open finding is dismissed."
                )
            entries.append(
                {"kind": "dismiss", "finding": finding.id, "text": note.strip(), "at": store.now()}
            )
        # One JSON line per approval. A torn append cannot apply a prefix of a batch.
        _append(
            run, entries[0] if len(entries) == 1 else {"kind": "dismiss_many", "entries": entries}
        )
        updated = load(run)
        return [updated.get(finding_id) for finding_id, _ in pairs]


def note(run: store.RunFolder, finding_id: str, text: str) -> Finding:
    """Record what was done about a finding. A note is a claim, never evidence."""
    if not text.strip():
        raise FindingError("A note needs some text.")
    finding = load(run).get(finding_id)
    _append(run, {"kind": "note", "finding": finding.id, "text": text.strip(), "at": store.now()})
    return load(run).get(finding.id)
