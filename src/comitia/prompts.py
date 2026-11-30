"""What each session is asked, and how its answer is read.

Participants answer in text. Each answer carries one JSON object so the
product can count findings instead of trusting a summary: every finding a
participant states has a reference, and the report must account for each one.
"""

from __future__ import annotations

import difflib
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from comitia.findings import Finding

_FENCE = re.compile(r"```(?:json)?\s*\n(.*?)```", re.DOTALL)
MAX_DIFF_LINES = 400


class AnswerError(Exception):
    """An answer is not in the form that was asked for."""


@dataclass(frozen=True)
class RawFinding:
    """One finding as one participant stated it in its first view."""

    ref: str
    participant: str
    title: str
    detail: str
    severity: str
    quote: str
    # In a consultation or panel: the participant's own turns of the discussion where it
    # raised this point, as it cited them and the product checked.
    turns: tuple[str, ...] = ()


@dataclass(frozen=True)
class Said:
    """One committed message of a consultation or panel."""

    turn: str
    sender: str
    # Who it was sent to; empty for the lead's final answer.
    recipients: tuple[str, ...]
    text: str
    final: bool = False


def _material_block(material: Sequence[tuple[str, str]]) -> str:
    parts = []
    for name, text in material:
        parts.append(f'<material name="{name}">\n{text}\n</material>')
    return "\n\n".join(parts)


# Shell commands are never forbidden outright: Codex reads files only through them, and
# told not to run any it could not open its skills. Antigravity is the opposite: a refused
# command ends its turn, hence the preference for file tools.
_DISCUSS_ONLY = (
    "You only discuss: read, think and answer in text. Reading and searching files is "
    "fine; do not create, edit or delete anything, and do not run commands that change "
    "anything. Prefer your built-in file reading and search tools to shell commands: a "
    "shell command can be refused here, and a refused one can end your turn."
)


_SEARCH_COMMANDS = (
    "You only discuss: read, think and answer in text. To find and read files you may run "
    "search and read commands (rg, grep, ls, find, cat, head, git grep); run nothing else, "
    "and nothing that creates, edits or deletes anything. Another command can be refused, "
    "and a refused one can end your turn."
)


def _discuss_only(commands: bool) -> str:
    return _SEARCH_COMMANDS if commands else _DISCUSS_ONLY


_READ_PROJECT = (
    "Open the files you need to judge the material properly, and follow your instructions "
    "on what to read. Your findings are about the material."
)


def _file_list(files: Sequence[str], total: int, project: str | None) -> str:
    where = f"relative to {project}" if project else "relative to the workspace"
    more = f"\n- ... and {total - len(files)} more" if total > len(files) else ""
    listed = "\n".join(f"- {path}" for path in files)
    return (
        "You cannot list folders or search here, so open a file only by one of these "
        f"paths, the project's files ({where}), and do not guess other names:\n"
        f"{listed}{more}"
    )


def first_view(
    material: Sequence[tuple[str, str]],
    goal: str | None,
    *,
    isolated: bool,
    own: bool = False,
    project: str | None = None,
    commands: bool = False,
    files: tuple[Sequence[str], int] | None = None,
) -> str:
    """The first turn.

    ``own``: the seat answers from a folder of its own, not the project;
    ``project``: where the project is, when such a seat may read it;
    ``files``: the project's files and how many there are, for a seat that cannot list
    folders, so it opens files that exist instead of guessing their names.
    """
    context = _where(isolated=isolated, own=own, project=project, files=files)
    ask = (
        goal.strip()
        if goal
        else "Review the material and say what should change before it is used."
    )
    return _first_view_text(ask, context, material, commands)


def _where(
    *,
    isolated: bool,
    own: bool,
    project: str | None,
    files: tuple[Sequence[str], int] | None,
) -> str:
    """Where a seat answers from and what it may read, as it is told."""
    if isolated:
        context = "Judge the material on its own; do not look at other files."
    elif project is not None:
        context = (
            "You answer from a folder of your own, which holds your reference files and "
            f"skills. The project the material belongs to is at {project}, and you may read "
            f"it. {_READ_PROJECT}"
        )
    elif own:
        context = (
            "You answer from a folder of your own, which holds your reference files and "
            "skills and not the project. Use them, and judge the material as it is given here."
        )
    else:
        context = f"The workspace holds the project the material belongs to. {_READ_PROJECT}"
    if files is not None and not isolated and (project is not None or not own):
        context += "\n\n" + _file_list(files[0], files[1], project)
    return context


def _first_view_text(
    ask: str, context: str, material: Sequence[tuple[str, str]], commands: bool
) -> str:
    return f"""\
You are one of several independent reviewers; you will not see the others' answers.
{_discuss_only(commands)}

{ask}

{context}

{_material_block(material)}

State every finding you have, each one a single distinct point. Answer with one JSON
object and nothing else:

{{"findings": [
  {{"title": "the point in one line",
    "detail": "what is wrong or missing, why it matters, and what would fix it",
    "severity": "blocker" or "advice",
    "quote": "the exact words of the material this is about, or an empty string"}}
]}}

`blocker` means the material should not be used until this is addressed; anything else
is `advice`. If you have no findings, answer {{"findings": []}}.
"""


def _names(ids: Sequence[str]) -> str:
    named = [f"@{item}" for item in ids]
    return named[0] if len(named) == 1 else ", ".join(named[:-1]) + f" and {named[-1]}"


def _project_context(files: tuple[Sequence[str], int] | None) -> str:
    context = f"The workspace holds the project the material belongs to. {_READ_PROJECT}"
    if files is not None:
        context += "\n\n" + _file_list(files[0], files[1], None)
    return context


def _told(instructions: str | None) -> str:
    return f"{instructions.strip()}\n\n" if instructions and instructions.strip() else ""


def lead_goal(
    material: Sequence[tuple[str, str]],
    goal: str | None,
    *,
    others: Sequence[str],
    instructions: str | None = None,
    files: tuple[Sequence[str], int] | None = None,
) -> str:
    """What the lead of a consultation or panel holds: the material and what to get from it."""
    ask = (
        goal.strip()
        if goal
        else "Review the material and say what should change before it is used."
    )
    names = _names(others)
    return f"""\
{_told(instructions)}You lead a review of the material below with {names}. {_DISCUSS_ONLY}

{ask}

{_project_context(files)}

{_material_block(material)}

{names} {"has" if len(others) == 1 else "have"} the material too. Question them to get the \
most out of this review: ask what they would change, push back on what you doubt, and follow \
up until you are confident. When you have what you need, give your final answer: the points \
that matter most, with their reasons, and where you and the others still disagree."""


def member_instructions(
    material: Sequence[tuple[str, str]],
    *,
    lead: str,
    instructions: str | None = None,
    files: tuple[Sequence[str], int] | None = None,
    own: bool = False,
    project: str | None = None,
) -> str:
    """What a participant the lead questions is told: with its first message, or in its
    own folder's instruction files when it has one (``own``; ``project`` when it may
    also read the project)."""
    return f"""\
{_told(instructions)}You take part in a review of the material below, led by @{lead}, who \
will question you. {_DISCUSS_ONLY}

{_where(isolated=False, own=own, project=project, files=files)}

{_material_block(material)}

Answer what you are asked: say plainly what is wrong or missing, why it matters and what \
would fix it, quoting the material where it helps. Say so when you disagree."""


def transcript(said: Sequence[Said]) -> str:
    """A discussion as text, each message under its turn."""
    parts = []
    for item in said:
        to = "final answer" if item.final else _names(item.recipients) if item.recipients else ""
        parts.append(f"[{item.turn}] @{item.sender} → {to}:\n{item.text}")
    return "\n\n".join(parts)


def points_raised(
    material: Sequence[tuple[str, str]],
    said: Sequence[Said],
    *,
    participant: str,
    lead: str,
) -> str:
    """After a consultation or panel: the points one participant raised in it.

    Not a new review: everything it needs is in the prompt. Told it may read files, a
    seat once spent eight minutes reviewing the project again, in prose.
    """
    role = " (you led it)" if participant == lead else ""
    return f"""\
You took part in a discussion of the material below as @{participant}{role}.
This turn is not a new review: you only list what you already said in it. Everything
you need is below, so do not open any file, and do not change anything.

{_material_block(material)}

The discussion, each message under its turn:

<discussion>
{transcript(said)}
</discussion>

List every distinct point you raised in your own messages, each one once. A point another
participant raised that you only agreed with is theirs: leave it out. Answer with one JSON
object and nothing else:

{{"findings": [
  {{"title": "the point in one line",
    "detail": "what is wrong or missing, why it matters, and what would fix it",
    "severity": "blocker" or "advice",
    "quote": "the exact words of the material this is about, or an empty string",
    "turns": ["the turns of yours where you raised it, such as t2"]}}
]}}

`blocker` means the material should not be used until this is addressed; anything else
is `advice`. If you raised none, answer {{"findings": []}}.
"""


def parse_points(text: str | None, participant: str, own: Sequence[str]) -> list[RawFinding]:
    """The points a participant says it raised; only turns that are its own are kept."""
    found = parse_first_view(text, participant)
    data = parse_object(text)
    items = [
        item
        for item in data.get("findings") or []
        if isinstance(item, dict) and _title(item, "detail", "quote")
    ]
    mine = set(own)
    checked = []
    for finding, item in zip(found, items, strict=True):
        value = item.get("turns")
        cited: list[Any] = value if isinstance(value, list) else []
        turns = tuple(
            dict.fromkeys(
                str(turn).strip().strip("[]").lower()
                for turn in cited
                if str(turn).strip().strip("[]").lower() in mine
            )
        )
        checked.append(
            RawFinding(
                ref=finding.ref,
                participant=finding.participant,
                title=finding.title,
                detail=finding.detail,
                severity=finding.severity,
                quote=finding.quote,
                turns=turns,
            )
        )
    return checked


def _diff(prior: str, current: str) -> str:
    lines = list(
        difflib.unified_diff(
            prior.splitlines(), current.splitlines(), "earlier", "revised", lineterm="", n=2
        )
    )
    if not lines:
        return "(the material is unchanged)"
    if len(lines) > MAX_DIFF_LINES:
        lines = [*lines[:MAX_DIFF_LINES], f"... ({len(lines) - MAX_DIFF_LINES} more lines)"]
    return "\n".join(lines)


def second_look(
    material: Sequence[tuple[str, str]],
    *,
    own: Sequence[RawFinding],
    earlier: Sequence[Finding],
    prior_material: str | None,
    current_material: str,
    prior_run: int,
    commands: bool = False,
) -> str:
    """The turn after the fresh first view: verdicts on every earlier finding."""
    open_items, dismissed_items = [], []
    for finding in earlier:
        notes = "".join(f"\n    author's note: {note.text}" for note in finding.notes)
        if finding.status == "open":
            open_items.append(f"- {finding.id}: {finding.title}\n    {finding.detail}{notes}")
        elif finding.status == "dismissed" and finding.dismissal is not None:
            dismissed_items.append(
                f"- {finding.id}: {finding.title}\n    {finding.detail}\n"
                f"    dismissed by the author: {finding.dismissal.note}"
            )
    mine = "\n".join(f"- {item.ref}: {item.title}" for item in own) or "(you raised none)"
    changes = (
        _diff(prior_material, current_material)
        if prior_material is not None
        else "(the earlier copy of the material is not available)"
    )
    dismissed = "\n".join(dismissed_items) or "(none)"
    return f"""\
You reviewed a revised document a moment ago. Now compare it with the review of its
earlier version (run {prior_run}).
{_discuss_only(commands)}

The revised material:

{_material_block(material)}

What changed since run {prior_run} (a finding may also have been addressed in a revision
before that; judge the material as it stands now, not only this diff):

```diff
{changes}
```

Your own findings on the revised material:
{mine}

Findings still open from the earlier review:
{chr(10).join(open_items) or "(none)"}

Findings the author dismissed, which stay dismissed:
{dismissed}

Author's notes are claims about what was done, not proof. Give every open finding a
verdict, judging each one as it was stated: if the point it made is addressed, it is
resolved, even when the same passage now has a different shortcoming. That shortcoming is
a separate finding, not a reason to keep this one open.

`resolved` needs evidence that will be checked against the material word for word:
either a `quote` of new text in the revised material that addresses the finding,
or a `deletion`, the exact earlier text that is now gone. Without such evidence the
verdict is `still_open`. Answer with one JSON object and nothing else:

{{"verdicts": [
  {{"id": "F1", "verdict": "resolved" or "still_open",
    "evidence": {{"kind": "quote" or "deletion", "text": "exact words"}},
    "comment": "why, in a sentence"}}
 ],
 "same_as": [{{"finding": "one of your own references above", "earlier": "F1"}}],
 "objections": [{{"id": "a dismissed finding", "text": "why the dismissal is wrong"}}]
}}

Leave `evidence` out for `still_open`. In `same_as`, list each of your own findings that
is the same point as an earlier one; leave the rest out. `objections` is optional: you can
object to a dismissal, but it stays dismissed.
"""


def writer(
    raw: Sequence[RawFinding],
    *,
    report_instructions: str | None,
    labels: dict[str, str],
    discussion: bool = False,
    earlier: Sequence[Finding] = (),
) -> str:
    listing = []
    for item in raw:
        listing.append(
            f"[{item.ref}] by {labels.get(item.participant, item.participant)} "
            f"({item.severity})\n  {item.title}\n  {item.detail}"
        )
    focus = (
        f"\nThe author asked the report to focus on this: {report_instructions.strip()}\n"
        if report_instructions
        else ""
    )
    who = (
        "The participants discussed the material, then each listed the points it had raised."
        if discussion
        else "Several reviewers each stated findings without seeing the others'."
    )
    kind = "a review" if discussion else "an independent review"
    # An earlier run's findings: a concern stated again joins its earlier finding.
    known = (
        "\nThe findings of the earlier run this one checks again:\n\n"
        + "\n".join(f"{finding.id} ({finding.status}): {finding.title}" for finding in earlier)
        + "\n\nIf a finding you write is the same concern as one of these, set `same_as` to that "
        "ID instead of writing it as new; otherwise leave `same_as` empty.\n"
        if earlier
        else ""
    )
    return f"""\
You write the report of {kind}. {who} {_DISCUSS_ONLY}

The findings, each with its reference:

{chr(10).join(listing)}
{known}{focus}
Merge findings that make the same point, keep distinct points apart, and order them most
important first. Every reference above must appear in exactly one finding's `sources`;
never drop one, and add no finding of your own. Then list where reviewers disagree: one
says something another contradicts. Answer with one JSON object and nothing else:

{{"findings": [
  {{"title": "the point in one line", "summary": "the point, faithful to its sources",
    "severity": "blocker" or "advice", "sources": ["reference", "reference"],
    "same_as": ""}}
 ],
 "disagreements": [
  {{"topic": "what they disagree on",
    "positions": [{{"participant": "id", "position": "what it holds",
                    "sources": ["reference"]}}]}}
 ]
}}
"""


def repair(problem: str) -> str:
    return (
        f"\n\nYour previous answer could not be read: {problem}. "
        "Answer again with exactly one JSON object in the form asked for, and nothing else."
    )


# -- the form each answer takes, for a tool that can hold its model to it --------------
#
# The same forms the prompts above describe. A tool given one checks the answer itself,
# so a model that would answer in prose cannot. The readers below still read what they
# are given as if nothing had checked it.


def _object(properties: dict[str, Any], required: Sequence[str] | None = None) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties if required is None else required),
    }


def _list(item: dict[str, Any]) -> dict[str, Any]:
    return {"type": "array", "items": item}


_STRING: dict[str, Any] = {"type": "string"}
_SEVERITY: dict[str, Any] = {"type": "string", "enum": ["blocker", "advice"]}
_FINDING: dict[str, Any] = {
    "title": _STRING,
    "detail": _STRING,
    "severity": _SEVERITY,
    "quote": _STRING,
}

FIRST_VIEW_FORM = _object({"findings": _list(_object(_FINDING))})
POINTS_FORM = _object({"findings": _list(_object({**_FINDING, "turns": _list(_STRING)}))})
SECOND_LOOK_FORM = _object(
    {
        "verdicts": _list(
            _object(
                {
                    "id": _STRING,
                    "verdict": {"type": "string", "enum": ["resolved", "still_open"]},
                    "evidence": _object(
                        {"kind": {"type": "string", "enum": ["quote", "deletion"]}, "text": _STRING}
                    ),
                    "comment": _STRING,
                },
                required=["id", "verdict"],
            )
        ),
        "same_as": _list(_object({"finding": _STRING, "earlier": _STRING})),
        "objections": _list(_object({"id": _STRING, "text": _STRING})),
    },
    required=["verdicts"],
)
WRITER_FORM = _object(
    {
        "findings": _list(
            _object(
                {
                    "title": _STRING,
                    "summary": _STRING,
                    "severity": _SEVERITY,
                    "sources": _list(_STRING),
                    # An earlier finding's ID, or empty for a new one.
                    "same_as": _STRING,
                }
            )
        ),
        "disagreements": _list(
            _object(
                {
                    "topic": _STRING,
                    "positions": _list(
                        _object(
                            {"participant": _STRING, "position": _STRING, "sources": _list(_STRING)}
                        )
                    ),
                }
            )
        ),
    }
)


# -- reading answers -----------------------------------------------------------


def parse_object(text: str | None) -> dict[str, Any]:
    """The JSON object an answer carries: the whole text, a fenced block, or its braces."""
    if not text or not text.strip():
        raise AnswerError("the answer is empty")
    candidates = [text.strip()]
    candidates.extend(match.strip() for match in _FENCE.findall(text))
    start, end = text.find("{"), text.rfind("}")
    if 0 <= start < end:
        candidates.append(text[start : end + 1])
    for candidate in candidates:
        try:
            value = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(value, dict):
            return value
    raise AnswerError("it holds no JSON object")


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _title(item: dict[str, Any], *fallbacks: str) -> str:
    """An item's title; without one, the start of what it says, so it is not dropped."""
    title = _text(item.get("title"))
    if title:
        return title
    for key in fallbacks:
        said = " ".join(_text(item.get(key)).split())
        if said:
            return said if len(said) <= 100 else said[:97].rstrip() + "..."
    return ""


def parse_first_view(text: str | None, participant: str) -> list[RawFinding]:
    data = parse_object(text)
    items = data.get("findings")
    if not isinstance(items, list):
        raise AnswerError("it has no `findings` list")
    found: list[RawFinding] = []
    for item in items:
        if not isinstance(item, dict) or not _title(item, "detail", "quote"):
            continue
        severity = _text(item.get("severity")).lower()
        found.append(
            RawFinding(
                ref=f"{participant}-{len(found) + 1}",
                participant=participant,
                title=_title(item, "detail", "quote"),
                detail=_text(item.get("detail")),
                severity=severity if severity in {"blocker", "advice"} else "advice",
                quote=_text(item.get("quote")),
            )
        )
    return found


@dataclass(frozen=True)
class Vote:
    finding: str
    resolved: bool
    evidence_kind: str | None
    evidence_text: str | None
    comment: str


@dataclass(frozen=True)
class SecondLook:
    votes: tuple[Vote, ...]
    same_as: dict[str, str]
    objections: dict[str, str]


def parse_second_look(text: str | None) -> SecondLook:
    data = parse_object(text)
    verdicts = data.get("verdicts")
    if not isinstance(verdicts, list):
        raise AnswerError("it has no `verdicts` list")
    votes = []
    for item in verdicts:
        if not isinstance(item, dict) or not _text(item.get("id")):
            continue
        given = item.get("evidence")
        evidence: dict[str, Any] = given if isinstance(given, dict) else {}
        votes.append(
            Vote(
                finding=_text(item.get("id")).upper(),
                resolved=_text(item.get("verdict")).lower() == "resolved",
                evidence_kind=_text(evidence.get("kind")).lower() or None,
                evidence_text=_text(evidence.get("text")) or None,
                comment=_text(item.get("comment")),
            )
        )
    same_as: dict[str, str] = {}
    for item in data.get("same_as") or []:
        if isinstance(item, dict) and _text(item.get("finding")) and _text(item.get("earlier")):
            same_as[_text(item.get("finding"))] = _text(item.get("earlier")).upper()
    objections: dict[str, str] = {}
    for item in data.get("objections") or []:
        if isinstance(item, dict) and _text(item.get("id")) and _text(item.get("text")):
            objections[_text(item.get("id")).upper()] = _text(item.get("text"))
    return SecondLook(votes=tuple(votes), same_as=same_as, objections=objections)


@dataclass(frozen=True)
class Merged:
    title: str
    summary: str
    severity: str
    sources: tuple[str, ...]
    # The earlier finding it is the same concern as; empty for a new one.
    same_as: str = ""


@dataclass(frozen=True)
class Stance:
    participant: str
    position: str
    sources: tuple[str, ...]


@dataclass(frozen=True)
class WriterAnswer:
    findings: tuple[Merged, ...]
    disagreements: tuple[tuple[str, tuple[Stance, ...]], ...]


def _refs(value: Any) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(item.strip().strip("[]") for item in value if isinstance(item, str))


def parse_writer(text: str | None) -> WriterAnswer:
    data = parse_object(text)
    items = data.get("findings")
    if not isinstance(items, list):
        raise AnswerError("it has no `findings` list")
    merged = []
    for item in items:
        if not isinstance(item, dict) or not _title(item, "summary"):
            continue
        severity = _text(item.get("severity")).lower()
        merged.append(
            Merged(
                title=_title(item, "summary"),
                summary=_text(item.get("summary")),
                severity=severity if severity in {"blocker", "advice"} else "",
                sources=_refs(item.get("sources")),
                same_as=_text(item.get("same_as")).strip("[]").upper(),
            )
        )
    disagreements = []
    for item in data.get("disagreements") or []:
        if not isinstance(item, dict) or not _text(item.get("topic")):
            continue
        stances = []
        for position in item.get("positions") or []:
            if isinstance(position, dict) and _text(position.get("position")):
                stances.append(
                    Stance(
                        participant=_text(position.get("participant")),
                        position=_text(position.get("position")),
                        sources=_refs(position.get("sources")),
                    )
                )
        if len(stances) >= 2:
            disagreements.append((_text(item.get("topic")), tuple(stances)))
    return WriterAnswer(findings=tuple(merged), disagreements=tuple(disagreements))
