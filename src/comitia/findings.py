"""Findings: one point a participant raises, with an identity that lasts from run to run.

Findings keep their IDs and author decisions across runs. Automatic resolution
requires verified evidence. An author can also record a manual closure.
"""

from __future__ import annotations

import codecs
import json
import re
from contextlib import suppress
from difflib import SequenceMatcher
from itertools import count, zip_longest
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from comitia import locking, store

Status = Literal["open", "resolved", "dismissed"]
Severity = Literal["blocker", "advice"]
REOPENED = "reopened by the author"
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
    file: str | None = Field(default=None, exclude_if=lambda value: value is None)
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
    provisional: bool = Field(default=False, exclude_if=lambda value: not value)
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
    closure: Note | None = Field(default=None, exclude_if=lambda value: value is None)
    notes: list[Note] = Field(default_factory=list)
    # The words of the material its reviewers quoted the last time they raised it.
    quotes: list[str] = Field(default_factory=list)
    # What this run observed about it, e.g. a "fixed" claim with no evidence.
    remarks: list[str] = Field(default_factory=list)

    def reopen(self) -> None:
        self.status = "open"
        self.dismissal = None
        self.closure = None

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
                original.evidence = None
                original.closure = None
                if not any(e.status == "dismissed" for e in original.history):
                    original.history.extend(e for e in finding.history if e.status == "dismissed")
            if finding.closure and not original.closure:
                original.status, original.closure = "resolved", finding.closure
                original.evidence = None
                original.history.extend(
                    e for e in finding.history if e.note == "closed by the author"
                )
            if finding.status == "open" and (original.dismissal or original.closure):
                original.reopen()
                original.history.extend(e for e in finding.history if e.note == REOPENED)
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


_HUNK = re.compile(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@")


def _passages(text: str, *, markers: bool, base: bool = False) -> dict[str, str]:
    """Read a diff as revised files, preserving breaks where lines are missing."""
    if not re.search(r"^diff --git ", text, re.M) or not re.search(r"^@@ ", text, re.M):
        return {"": "" if base else normalise(text)}
    files: dict[str, list[str]] = {}
    lines: list[str] = []
    path = ""
    next_line = None
    for line in text.splitlines():
        if line.startswith("diff --git "):
            path = line
            next_line = None
        elif next_line is None and line.startswith(("--- ", "+++ ")):
            if line[4:] == "/dev/null":
                continue
            path = line[4:].split("\t", 1)[0]
            if path.startswith('"') and path.endswith('"'):
                with suppress(ValueError):
                    path = codecs.escape_decode(path[1:-1].encode())[0].decode()
            path = path.removeprefix("b/" if line.startswith("+++") else "a/")
        elif match := _HUNK.match(line):
            lines = files.setdefault(path, [])
            start = int(match[1 if base else 2])
            if next_line is not None and start != next_line:
                lines.append("\0")
            next_line = start
        elif next_line is not None and line[:1] in ("-" if base else "+", " "):
            lines.append(line if markers else line[1:])
            next_line += 1
    return {name: normalise("\n".join(lines)) for name, lines in files.items()}


def _changed(wanted: str, before: str, after: str) -> bool:
    """An occurrence must overlap an edit, even when another copy survives."""
    if after == before or wanted not in after:
        return False
    if after.count(wanted) > before.count(wanted):
        return True
    # Keep each contiguous occurrence as one token. A neighboring character
    # changing inside the same word does not make an unchanged quote new.
    parts = re.compile(f"({re.escape(wanted)})| ")
    old = [part for part in parts.split(before) if part]
    new = [part for part in parts.split(after) if part]
    # Trim unchanged runs before matching, especially in generated files.
    start = 0
    while start < min(len(old), len(new)) and old[start] == new[start]:
        start += 1
    while len(old) > start and len(new) > start and old[-1] == new[-1]:
        old.pop()
        new.pop()
    old, new = old[start:], new[start:]
    # Give repeated quotes stable anchors. SequenceMatcher otherwise ignores
    # a frequent token and mistakes an unchanged block for one large edit.
    def anchors(tokens: list[str]) -> list[str | int]:
        occurrences = count()
        return [next(occurrences) if token == wanted else token for token in tokens]

    matcher = SequenceMatcher(None, anchors(old), anchors(new))
    return any(
        wanted in new[start:end]
        for tag, _, _, start, end in matcher.get_opcodes()
        if tag in {"insert", "replace"}
    )


def check_evidence(
    kind: str,
    text: str,
    *,
    current: str | tuple[str, ...],
    prior: str | tuple[str, ...] | None,
    file: str | None = None,
) -> tuple[bool, str | None]:
    """Verify a contiguous addition or deletion in one file or draft."""
    if prior is None:
        return False, "the earlier run's copy of the material is gone"
    wanted = normalise(text.strip(_QUOTE_MARKS)) or normalise(text)
    if not wanted:
        return False, "missing evidence"
    if kind not in {"quote", "deletion"}:
        return False, f"`{kind}` is not a kind of evidence"
    now = (current,) if isinstance(current, str) else current
    old = (prior,) if isinstance(prior, str) else prior
    found = False
    # A single revised draft may have several cited predecessors.
    if len(now) == 1:
        now *= len(old)
    if len(old) == 1:
        old *= len(now)
    for new_text, old_text in zip_longest(now, old, fillvalue=""):
        markers = wanted.startswith("+")
        left, right = (old_text, new_text) if kind == "quote" else (new_text, old_text)
        source, target = (_passages(t, markers=markers) for t in (left, right))
        for name, passage in target.items():
            if file and file != name:
                continue
            if wanted not in passage:
                continue
            found = True
            before = source.get(name, "")
            if not _changed(wanted, before, passage):
                continue
            if name:
                # A moving diff window can hide unchanged context. Look for a
                # real edit on either side before treating that as a fix.
                base = _passages(right, markers=markers, base=True).get(name, "")
                removed = _passages(left, markers=markers, base=True).get(name, "")
                restored = removed.count(wanted) - before.count(wanted)
                remaining = base.count(wanted) - passage.count(wanted)
                if restored <= remaining and not _changed(wanted, base, passage):
                    continue
            return True, None
    if kind == "quote":
        return False, (
            "the quoted text was already in the earlier material"
            if found
            else "the quote is not in the revised material"
        )
    return False, (
        "the text cited as deleted is still in the material"
        if found
        else "the text cited as deleted was not in the earlier material"
    )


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
            finding.closure = None
            finding.evidence = None
            finding.dismissal = Dismissal(note=str(entry["text"]), at=str(entry["at"]))
            finding.history.append(
                HistoryEntry(run=run.id, status="dismissed", note="dismissed by the author")
            )
        elif entry.get("kind") == "close":
            finding.status = "resolved"
            finding.dismissal = None
            finding.evidence = None
            finding.closure = Note(text=str(entry["text"]), at=str(entry["at"]))
            finding.history.append(
                HistoryEntry(run=run.id, status="resolved", note="closed by the author")
            )
        elif entry.get("kind") == "reopen":
            if finding.dismissal is None and finding.closure is None:
                continue
            finding.reopen()
            finding.history.append(HistoryEntry(run=run.id, status="open", note=REOPENED))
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


def close(run: store.RunFolder, finding_id: str, note: str = "") -> Finding:
    """Resolve by the author's decision without manufacturing a verifier vote."""
    from comitia import records

    with records.lease(run):
        finding = load(run).get(finding_id)
        if finding.status != "open":
            raise FindingError(f"{finding.id} is already {finding.status}.")
        _append(
            run, {"kind": "close", "finding": finding.id, "text": note.strip(), "at": store.now()}
        )
        return load(run).get(finding.id)


def reopen(run: store.RunFolder, finding_id: str) -> Finding:
    """Undo the author's own decision. A verified resolution is evidence, so it stays."""
    from comitia import records

    with records.lease(run):
        finding = load(run).get(finding_id)
        if finding.dismissal is None and finding.closure is None:
            raise FindingError(
                f"{finding.id} is {finding.status}; only a closed or dismissed finding is reopened."
            )
        _append(run, {"kind": "reopen", "finding": finding.id, "text": "", "at": store.now()})
        return load(run).get(finding.id)


def dismiss(run: store.RunFolder, finding_id: str, note: str = "") -> Finding:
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
