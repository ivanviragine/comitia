"""The report: one fixed format in every recipe.

A header naming the recipe, the material, the participants with their model
families and the report writer's family; failures at the top; findings with
their IDs, who raised each and across which families, linked to their turns;
open disagreements; and, when the run checked a revision, every earlier
finding's verdict with the new findings apart.

It is rendered from the run's findings plus what the author did since
(dismissals, notes), so it is always current.
"""

from __future__ import annotations

import html
from pathlib import Path
from typing import Any

from crossby.api import company_name

from comitia import control, diffs, prompts, store
from comitia import findings as fd
from comitia.discussion.journal import EventType
from comitia.plan import Inputs, Plan, PlanSeat, describe_format

_MARK = {"resolved": "✓ Resolved ", "open": "○ Open     ", "dismissed": "– Dismissed"}
_TOKEN_LABELS = {
    "input_tokens": "input",
    "output_tokens": "output",
    "cached_tokens": "cached",
    "total_tokens": "total",
}


def _families(seats: list[PlanSeat]) -> list[str]:
    return list(dict.fromkeys(seat.family for seat in seats if seat.family))


def build(run: store.RunFolder) -> dict[str, Any]:
    """The report as data: what ``report --json`` prints and ``report.json`` holds."""
    plan = Plan.model_validate(store.read_json(run.plan))
    outcome = fd.load(run)
    state = run.read_state()
    writer = plan.writer
    participant_families = _families(plan.participants)
    counts = control.counts(outcome, plan.prior)
    observed, sessions = _observed(run)
    stated = _stated(run)
    looked = _tool_steps(run)

    def model_of(seat: PlanSeat) -> str | None:
        seen = observed.get(seat.id, set())
        return seat.model or (next(iter(seen)) if len(seen) == 1 else None)

    return {
        "run": run.id,
        "recipe": plan.recipe,
        "format": plan.format,
        # How the participants talked: "independent answers", "a panel led by claude".
        "talk": describe_format(plan),
        # A consultation's or panel's messages, in order, each a turn of this run.
        "discussion": _discussion(run),
        "material": [item.path for item in plan.material],
        "goal": plan.goal,
        "prior": plan.prior,
        "status": state.get("status"),
        "reason": state.get("reason"),
        # The approval preset the run was approved under, and who approved it.
        "approval": state.get("approval"),
        "approved_via": state.get("approved_via"),
        "participants": [
            {
                "id": seat.id,
                "tool": seat.tool,
                "model": model_of(seat),
                "effort": seat.effort,
                "family": seat.family,
                # How many findings its first view stated; ``None`` if it gave none to read.
                "stated": stated.get(seat.id),
                # How many times it used its tools before its first view; ``None`` if
                # its tool does not say.
                "tool_steps": looked.get(seat.id),
            }
            for seat in plan.participants
        ],
        "families": participant_families,
        "written_by": {
            "tool": writer.tool,
            "model": model_of(writer),
            "effort": writer.effort,
            "family": writer.family,
            "family_also_participates": writer.family in participant_families,
            # False when the run had nothing new to merge, so no writer session ran.
            "ran": any(
                e.data.get("participant") == writer.id for e in store.read_events(run.events)
            ),
        },
        "counts": counts,
        "sessions": sessions,
        "failures": [item.model_dump(mode="json") for item in outcome.failures],
        "notes": list(outcome.notes),
        "findings": [item.model_dump(mode="json") for item in outcome.findings],
        "disagreements": [item.model_dump(mode="json") for item in outcome.disagreements],
        # What each participant was told, as captured when the plan was built.
        "instructions": _instructions(run),
        "html": str(run.report_html),
    }


def _instructions(run: store.RunFolder) -> dict[str, str]:
    try:
        return Inputs.model_validate(store.read_json(run.inputs)).instructions
    except (OSError, ValueError):
        return {}


def _discussion(run: store.RunFolder) -> list[dict[str, Any]]:
    """A consultation's or panel's committed messages, in order."""
    return [
        {
            "run": run.id,
            "turn": str(event.data.get("turn")),
            "participant": str(event.data.get("participant")),
            "recipients": list(event.data.get("recipients") or []),
            "final": bool(event.data.get("final")),
        }
        for event in store.read_events(run.events)
        if event.type is EventType.MESSAGE_COMMITTED and event.data.get("phase") == "discussion"
    ]


# The turn where a participant states its findings: its first view, or in a consultation
# or panel, the points it lists having raised.
_FIRST_VIEWS = frozenset({"first view", "points raised"})


def _stated(run: store.RunFolder) -> dict[str, int]:
    """How many findings each participant's first view stated in this run."""
    counts: dict[str, int] = {}
    for event in store.read_events(run.events):
        if (
            event.type is not EventType.MESSAGE_COMMITTED
            or event.data.get("phase") not in _FIRST_VIEWS
        ):
            continue
        who = str(event.data.get("participant"))
        try:
            counts[who] = len(prompts.parse_first_view(event.data.get("text"), who))
        except prompts.AnswerError:
            continue
    return counts


def _stated_line(participants: list[dict[str, Any]]) -> str | None:
    """Who said how much, so a reviewer that found nothing is not mistaken for a missing one."""
    parts = []
    for seat in participants:
        count = seat.get("stated")
        if count is None:
            continue
        parts.append(f"{seat['id']} {'nothing' if count == 0 else count}")
    return "Stated in this run: " + " · ".join(parts) if parts else None


def _tool_steps(run: store.RunFolder) -> dict[str, int]:
    """How many times each participant used its tools for the first view it gave."""
    steps: dict[str, int] = {}
    for event in store.read_events(run.events):
        if event.type is not EventType.TURN_FINISHED or event.data.get("phase") != "first view":
            continue
        if event.data.get("status") != "succeeded":
            continue
        count = (event.data.get("usage") or {}).get("tool_steps")
        if isinstance(count, int):
            steps[str(event.data.get("participant"))] = count
    return steps


def _looked_line(participants: list[dict[str, Any]]) -> str | None:
    """Who opened anything before answering, so an answer given unread shows."""
    parts = []
    for seat in participants:
        count = seat.get("tool_steps")
        if count is None:
            continue
        parts.append(f"{seat['id']} {'not at all' if count == 0 else count}")
    return "Used tools before answering: " + " · ".join(parts) if parts else None


def _observed(run: store.RunFolder) -> tuple[dict[str, set[str]], dict[str, Any]]:
    """The models that actually answered, by seat, and what the sessions used."""
    models: dict[str, set[str]] = {}
    count, seconds, cost, cost_from = 0, 0.0, 0.0, set()
    tokens: dict[str, dict[str, Any]] = {}
    for event in store.read_events(run.events):
        if event.type is not EventType.TURN_FINISHED or event.data.get("status") == "refused":
            continue
        count += 1
        seconds += float(event.data.get("duration_seconds") or 0)
        provenance = event.data.get("provenance") or {}
        tool = provenance.get("tool") or "unknown"
        group = tokens.setdefault(tool, {"turns": 0, "reported_turns": {}})
        group["turns"] += 1
        usage = event.data.get("usage") or {}
        for field in _TOKEN_LABELS:
            value = usage.get(field)
            group.setdefault(field, None)
            if value is not None:
                group[field] = (group[field] or 0) + value
                group["reported_turns"][field] = group["reported_turns"].get(field, 0) + 1
        if provenance.get("observed_model"):
            models.setdefault(str(event.data["participant"]), set()).add(
                str(provenance["observed_model"])
            )
        reported = (event.data.get("usage") or {}).get("reported_cost_usd")
        if reported is not None:
            cost += float(reported)
            cost_from.add(str(provenance.get("tool")))
    state = run.read_state()
    return models, {
        "count": count,
        "session_seconds": round(seconds),
        "started": state.get("started"),
        "ended": state.get("ended"),
        # Only what a tool itself reported; comitia keeps no prices.
        "reported_cost_usd": round(cost, 4) if cost_from else None,
        "cost_reported_by": sorted(cost_from),
        "tokens_by_tool": tokens,
    }


def _refs(turns: list[dict[str, Any]], run_id: int) -> str:
    """This run's turns by name; earlier runs' as a count, since the HTML has them all."""
    parts = [f"{ref['participant']} {ref['turn']}" for ref in turns if ref["run"] == run_id]
    earlier = sorted({ref["run"] for ref in turns if ref["run"] != run_id})
    if earlier:
        runs = "run " + ", ".join(str(number) for number in earlier)
        parts.append(f"and {runs}" if parts else runs)
    return ", ".join(parts)


def _short(text: str, limit: int = 200) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[: limit - 3].rstrip() + "..."


def _family_names(families: list[str]) -> str:
    return ", ".join(company_name(family) for family in families)


def _source(finding: dict[str, Any], run_id: int) -> str:
    """The bracket after a finding: who, across which families, and where."""
    if finding["status"] == "dismissed" and finding.get("dismissal"):
        return f"author's note: {finding['dismissal']['note']}"
    if finding["status"] == "resolved" and finding.get("evidence"):
        evidence = finding["evidence"]
        kind = "quotes" if evidence["kind"] == "quote" else "cites the deletion of"
        short = _short(evidence["text"], 70)
        where = _refs([evidence["turn"]], run_id)
        return f"{evidence['turn']['participant']} {kind} “{short}” · {where}"
    who = ", ".join(finding["raised_by"]) or "no participant"
    families = _family_names(finding["families"])
    turns = _refs(finding["turns"], run_id)
    return " · ".join(part for part in (who, families, turns) if part)


def _header(data: dict[str, Any]) -> list[str]:
    writer = data["written_by"]
    family = company_name(writer["family"]) if writer["family"] else "family unknown"
    flag = ", also a participant's family" if writer["family_also_participates"] else ""
    model = writer["model"] or f"{writer['tool']}'s default model"
    title = [data["recipe"], ", ".join(diffs.label(path) for path in data["material"])]
    if data.get("format") not in (None, "answers"):
        title.insert(1, str(data.get("talk")))
    if data["prior"] is not None:
        title.append(f"against run {data['prior']}")
    if any(f["who"] == "the report writer" and f["phase"] == "report" for f in data["failures"]):
        title.append("report writer failed; findings are listed unmerged")
    elif writer.get("ran", True):
        title.append(f"written by {model} ({family}{flag})")
    else:
        title.append("no new findings to merge, so no report writer ran")
    seats = " · ".join(
        f"{seat['id']}: {seat['model'] or seat['tool'] + ' default'}"
        f"{' (' + seat['effort'] + ')' if seat['effort'] else ''}"
        f", {company_name(seat['family']) if seat['family'] else 'family unknown'}"
        for seat in data["participants"]
    )
    counts = ", ".join(f"{number} {name}" for name, number in data["counts"].items())
    used = data["sessions"]
    usage = f"{used['count']} sessions, {_minutes(used['session_seconds'])} of model time"
    if used["reported_cost_usd"] is not None:
        usage += f", ${used['reported_cost_usd']:.2f} as reported by " + ", ".join(
            used["cost_reported_by"]
        )
    stated = _stated_line(data["participants"])
    looked = _looked_line(data["participants"])
    approval = (
        f"Approval: {data['approval']}, approved via {data['approved_via']}"
        if data.get("approval") and data.get("approved_via")
        else None
    )
    token_lines = []
    for tool, group in used.get("tokens_by_tool", {}).items():
        metrics = []
        for field, label in _TOKEN_LABELS.items():
            value = group.get(field)
            shown = "unavailable"
            if value is not None:
                covered = group["reported_turns"][field]
                shown = f"{value:,} ({covered}/{group['turns']} turns)"
            metrics.append(f"{label} {shown}")
        token_lines.append(f"Reported tokens · {tool} · " + ", ".join(metrics))
    return [
        f"Run {data['run']} · " + " · ".join(title),
        seats,
        *([approval] if approval else []),
        *([stated] if stated else []),
        *([looked] if looked else []),
        f"Model families taking part: {_family_names(data['families']) or 'unknown'}",
        usage,
        *token_lines,
        counts,
    ]


def _minutes(seconds: int) -> str:
    return f"{seconds // 60}m {seconds % 60:02d}s" if seconds >= 60 else f"{seconds}s"


_STILL_OPEN = "still open, says "


def _remarks(remarks: list[str]) -> list[str]:
    """Remarks for the short report: reviewers who all say "still open" share one line.

    The first one's reason stands for the rest; the full report keeps every reason.
    """
    still = [r[len(_STILL_OPEN) :].partition(": ") for r in remarks if r.startswith(_STILL_OPEN)]
    if len(still) < 2:
        return remarks
    names = ", ".join(who for who, _sep, _why in still)
    first_who, _sep, first_why = still[0]
    merged = f"still open, say {names}. {first_who}: {first_why}"
    return [merged, *(r for r in remarks if not r.startswith(_STILL_OPEN))]


def _finding_lines(finding: dict[str, Any], run_id: int, *, mark: str) -> list[str]:
    severity = " [blocker]" if finding["severity"] == "blocker" else ""
    lines = [f"{mark} {finding['id']}{severity}  {finding['title']}  [{_source(finding, run_id)}]"]
    # An earlier finding's reviewers say what is left of it; that replaces its first wording.
    restated = not finding["new"] and any(r.startswith("still open") for r in finding["remarks"])
    if finding["status"] == "open" and finding["detail"] and not restated:
        lines.append(f"      {finding['detail']}")
    for remark in _remarks(finding["remarks"]):
        lines.append(f"      this run: {remark}")
    for note in finding["notes"]:
        lines.append(f"      author's note: {note['text']}")
    for objection in finding["objections"]:
        if objection["run"] == run_id:
            lines.append(
                f"      objection by {_refs([objection['turn']], run_id)}: "
                f"{_short(objection['text'])}"
            )
    return lines


def render_text(data: dict[str, Any]) -> str:
    """The report as the agent prints it."""
    run_id = data["run"]
    header = _header(data)
    lines = header[:1]
    for failure in data["failures"]:
        lines.append(f"! {failure['who']} failed ({failure['phase']}): {failure['cause']}")
    lines += header[1:]
    if data.get("notes"):
        lines.append("Notes:")
        lines += [f"  - {note}" for note in data["notes"]]
    lines.append("")
    findings = data["findings"]
    if data["prior"] is not None:
        earlier = [item for item in findings if not item["new"]]
        new = [item for item in findings if item["new"]]
        lines.append(f"Earlier findings (from run {data['prior']})")
        if not earlier:
            lines.append("  none")
        for status in ("resolved", "open", "dismissed"):
            for finding in earlier:
                if finding["status"] == status:
                    lines += _finding_lines(finding, run_id, mark=_MARK[status])
        lines += ["", "New findings"]
        if not new:
            lines.append("  none")
        for finding in new:
            mark = "+ New      " if finding["status"] == "open" else _MARK[finding["status"]]
            lines += _finding_lines(finding, run_id, mark=mark)
    else:
        lines.append("Findings, most important first")
        if not findings:
            lines.append("  none")
        for finding in findings:
            lines += _finding_lines(finding, run_id, mark=_MARK[finding["status"]])
    lines += ["", "Open disagreements"]
    if not data["disagreements"]:
        lines.append("  none")
    for item in data["disagreements"]:
        lines.append(f"- {item['topic']}")
        for position in item["positions"]:
            where = f"  [{_refs(position['turns'], run_id)}]" if position["turns"] else ""
            lines.append(f"    {position['participant']}: {position['position']}{where}")
    lines += ["", f"Full report with every turn: {data['html']}"]
    return "\n".join(lines)


# -- HTML ----------------------------------------------------------------------

_STYLE = """
body{font:15px/1.5 system-ui,sans-serif;max-width:60rem;margin:2rem auto;padding:0 1rem;
color:#1a1a1a;background:#fff}
h1{font-size:1.3rem;margin-bottom:.2rem} h2{font-size:1.05rem;margin-top:2rem}
.meta{color:#555;margin:.1rem 0} .fail{background:#fdecea;border-left:4px solid #c62828;
padding:.5rem .8rem;margin:.6rem 0}
details{border:1px solid #ddd;border-radius:6px;margin:.4rem 0;padding:.4rem .7rem}
details details{background:#fafafa} summary{cursor:pointer}
.id{font-weight:600} .tag{font-size:.8rem;border-radius:4px;padding:.05rem .4rem;margin-right:.3rem}
.resolved{background:#e3f4e6;color:#1b5e20} .open{background:#fff3d6;color:#7a4f00}
.dismissed{background:#eee;color:#444} .new{background:#e1ecfb;color:#0d47a1}
.blocker{background:#fdecea;color:#b71c1c} .who{color:#555;font-size:.85rem}
pre{white-space:pre-wrap;word-break:break-word;font:13px/1.45 ui-monospace,monospace;margin:.4rem 0}
blockquote{margin:.4rem 0;padding-left:.8rem;border-left:3px solid #bbb;color:#333}
@media (prefers-color-scheme:dark){body{background:#16181c;color:#e6e6e6}.meta,.who{color:#aaa}
details{border-color:#3a3d44}details details{background:#1d2026}blockquote{color:#ccc}}
"""


_SCRIPT = """<script>
document.querySelectorAll('details.turn').forEach(function (turn) {
  turn.addEventListener('toggle', function () {
    var pre = turn.querySelector('pre');
    var source = document.getElementById(turn.dataset.turn);
    if (turn.open && source && !pre.textContent) { pre.textContent = source.content.textContent; }
  });
});
</script>"""


def _esc(value: Any) -> str:
    return html.escape(str(value))


def _turn_texts(root: Path, refs: list[dict[str, Any]]) -> dict[tuple[int, str], dict[str, Any]]:
    texts: dict[tuple[int, str], dict[str, Any]] = {}
    for run_id in {ref["run"] for ref in refs}:
        for turn_id, data in store.turns(store.RunFolder(root, run_id)).items():
            texts[(run_id, turn_id)] = data
    return texts


def _turn_html(ref: dict[str, Any], texts: dict[tuple[int, str], dict[str, Any]]) -> str:
    data = texts.get((ref["run"], ref["turn"]))
    label = f"{_esc(ref['participant'])} · run {ref['run']} · turn {_esc(ref['turn'])}"
    key = f"turn-{ref['run']}-{_esc(ref['turn'])}"
    if data is None:
        missing = "<p>This turn's text is not available.</p>"
        return f"<details><summary>{label}</summary>{missing}</details>"
    about = " · ".join(
        _esc(part)
        for part in (data.get("phase"), data.get("tool"), data.get("model"), data.get("effort"))
        if part
    )
    return (
        f"<details class='turn' data-turn='{key}'><summary>{label} "
        f"<span class='who'>{about}</span></summary><pre></pre></details>"
    )


def _finding_html(
    finding: dict[str, Any], run_id: int, texts: dict[tuple[int, str], dict[str, Any]]
) -> str:
    status = "new" if finding["new"] and finding["status"] == "open" else finding["status"]
    tags = f"<span class='tag {status}'>{status}</span>"
    if finding["severity"] == "blocker":
        tags += "<span class='tag blocker'>blocker</span>"
    who = ", ".join(finding["raised_by"]) or "no participant"
    families = _family_names(finding["families"])
    body = [f"<p>{_esc(finding['detail'])}</p>"] if finding["detail"] else []
    if finding.get("evidence"):
        evidence = finding["evidence"]
        kind = "Quote of the revised text" if evidence["kind"] == "quote" else "Deleted text"
        body.append(
            f"<p><b>Evidence, checked against run {evidence['run']}'s copy of the material.</b> "
            f"{kind}:</p><blockquote>{_esc(evidence['text'])}</blockquote>"
        )
        body.append(_turn_html(evidence["turn"], texts))
    if finding.get("dismissal"):
        body.append(f"<p><b>Dismissed by the author:</b> {_esc(finding['dismissal']['note'])}</p>")
    for remark in finding["remarks"]:
        body.append(f"<p class='who'>Note: {_esc(remark)}</p>")
    for note in finding["notes"]:
        body.append(f"<p class='who'>Author's note ({_esc(note['at'])}): {_esc(note['text'])}</p>")
    for objection in finding["objections"]:
        body.append(
            f"<p><b>Objection by {_esc(objection['participant'])} (run {objection['run']}):</b> "
            f"{_esc(objection['text'])}</p>"
        )
        body.append(_turn_html(objection["turn"], texts))
    history = " → ".join(
        f"run {entry['run']}: {entry['status']}" + (f" ({entry['note']})" if entry["note"] else "")
        for entry in finding["history"]
    )
    body.append(f"<p class='who'>History: {_esc(history)}</p>")
    body += [_turn_html(ref, texts) for ref in finding["turns"]]
    return (
        f"<details><summary>{tags}<span class='id'>{_esc(finding['id'])}</span> "
        f"{_esc(finding['title'])} <span class='who'>{_esc(who)}"
        f"{' · ' + _esc(families) if families else ''}</span></summary>{''.join(body)}</details>"
    )


def render_html(data: dict[str, Any], root: Path) -> str:
    run_id = data["run"]
    refs: list[dict[str, Any]] = []
    for finding in data["findings"]:
        refs += finding["turns"]
        refs += [objection["turn"] for objection in finding["objections"]]
        if finding.get("evidence"):
            refs.append(finding["evidence"]["turn"])
    for item in data["disagreements"]:
        for position in item["positions"]:
            refs += position["turns"]
    discussion = data.get("discussion") or []
    refs += discussion
    texts = _turn_texts(root, refs)
    header = _header(data)
    parts = [
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>",
        f"<title>{_esc(header[0])}</title><style>{_STYLE}</style></head><body>",
        f"<h1>{_esc(header[0])}</h1>",
        *[f"<p class='meta'>{_esc(line)}</p>" for line in header[1:]],
    ]
    for failure in data["failures"]:
        parts.append(
            f"<div class='fail'><b>{_esc(failure['who'])} failed</b> ({_esc(failure['phase'])}): "
            f"{_esc(failure['cause'])}</div>"
        )
    if data.get("notes"):
        parts.append(
            "<p class='meta'><b>Notes:</b></p><ul>"
            + "".join(f"<li>{_esc(note)}</li>" for note in data["notes"])
            + "</ul>"
        )
    findings = data["findings"]
    if data["prior"] is not None:
        earlier = [item for item in findings if not item["new"]]
        parts.append(f"<h2>Earlier findings, from run {data['prior']}</h2>")
        for status in ("resolved", "open", "dismissed"):
            parts += [_finding_html(f, run_id, texts) for f in earlier if f["status"] == status]
        if not earlier:
            parts.append("<p>None.</p>")
        parts.append("<h2>New findings</h2>")
        new = [item for item in findings if item["new"]]
        parts += [_finding_html(f, run_id, texts) for f in new] or ["<p>None.</p>"]
    else:
        parts.append("<h2>Findings, most important first</h2>")
        parts += [_finding_html(f, run_id, texts) for f in findings] or ["<p>None.</p>"]
    if data.get("instructions"):
        parts.append("<h2>What each participant was told</h2>")
        for seat, text in data["instructions"].items():
            parts.append(
                f"<details><summary>{_esc(seat)}</summary><pre>{_esc(text)}</pre></details>"
            )
    parts.append("<h2>Open disagreements</h2>")
    if not data["disagreements"]:
        parts.append("<p>None.</p>")
    for item in data["disagreements"]:
        rows = []
        for position in item["positions"]:
            turns = "".join(_turn_html(ref, texts) for ref in position["turns"])
            rows.append(
                f"<p><b>{_esc(position['participant'])}:</b> "
                f"{_esc(position['position'])}</p>{turns}"
            )
        parts.append(
            f"<details open><summary>{_esc(item['topic'])}</summary>{''.join(rows)}</details>"
        )
    if discussion:
        parts.append("<h2>The discussion</h2>")
        for ref in discussion:
            to = (
                "final answer"
                if ref["final"]
                else ", ".join(f"@{who}" for who in ref["recipients"]) or "the lead"
            )
            parts.append(f"<p class='who'>@{_esc(ref['participant'])} → {_esc(to)}</p>")
            parts.append(_turn_html(ref, texts))
    # Each turn's text is in the file once; a turn opened under a finding shows it in place.
    for (turn_run, turn_id), turn in sorted(texts.items()):
        parts.append(
            f"<template id='turn-{turn_run}-{_esc(turn_id)}'>"
            f"{_esc(turn.get('text', ''))}</template>"
        )
    parts.append(_SCRIPT)
    parts.append("</body></html>")
    return "\n".join(parts)


def write(run: store.RunFolder) -> dict[str, Any]:
    """Render the run's report files in its own folder; returns the report data."""
    data = build(run)
    store.write_json(run.report_json, data)
    run.report_md.write_text(render_text(data) + "\n", encoding="utf-8")
    run.report_html.write_text(render_html(data, run.root), encoding="utf-8")
    return data
