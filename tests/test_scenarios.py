"""The release 1 acceptance scenarios, end to end against a stand-in engine."""

from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Any

import pytest
from conftest import Project, findings, simple_review

from comitia import diffs, posting, report, store
from comitia import findings as fd
from comitia.discussion.journal import EventType

REVISED = "# Spec\n\nGate 1 is owned by Ivan and ships on 1 March.\nPanels are in release 1.\n"


def snapshot(root: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(root)): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def second_review(verdicts: dict[str, list[dict[str, Any]]], same_as: dict[str, Any] | None = None):
    def answer(phase: str, tool: str, prompt: str) -> Any:
        if phase == "first":
            if tool == "claude":
                return findings(("Gate 2 timing is unclear", "advice"))
            return findings(("Still no rollback plan", "advice"))
        if phase == "verdicts":
            reply: dict[str, Any] = {"verdicts": verdicts[tool]}
            if same_as and tool in same_as:
                reply["same_as"] = same_as[tool]
            return reply
        return {
            "findings": [
                {
                    "title": "Gate 2 timing is unclear",
                    "summary": "Say when.",
                    "severity": "advice",
                    "sources": ["claude-1"],
                },
                {
                    "title": "Still no rollback plan",
                    "summary": "Add one.",
                    "severity": "advice",
                    "sources": ["gemini-1"],
                },
            ]
        }

    return answer


QUOTE = {"kind": "quote", "text": "Gate 1 is owned by Ivan"}
STANDARD_VERDICTS = {
    "claude": [
        {"id": "F1", "verdict": "resolved", "evidence": QUOTE, "comment": "an owner is named"},
        {"id": "F2", "verdict": "still_open"},
        {"id": "F3", "verdict": "still_open"},
    ],
    "antigravity-cli": [
        {"id": "F1", "verdict": "resolved", "evidence": QUOTE},
        {"id": "F2", "verdict": "resolved", "comment": "fixed"},
        {"id": "F3", "verdict": "still_open"},
    ],
}
SAME_AS = {"antigravity-cli": [{"finding": "gemini-1", "earlier": "F3"}]}


@pytest.mark.skipif(os.name != "posix", reason="checks Unix directory permissions")
@pytest.mark.parametrize("existing", [False, True])
@pytest.mark.parametrize("writer", ["run", "diff", "plan"])
def test_review_store_writes_keep_new_and_existing_data_private(
    project: Project, monkeypatch: pytest.MonkeyPatch, existing: bool, writer: str
) -> None:
    folder = store.project_store(project.root)
    if existing:
        folder.mkdir(parents=True)
        folder.chmod(0o755)
        (folder / "previous").write_text("saved review data", encoding="utf-8")

    previous_mask = os.umask(0o022)
    try:
        if writer == "run":
            assert store.create_run(project.root).path.is_dir()
        elif writer == "diff":
            monkeypatch.setattr(diffs, "_capture", lambda *_: "review material")
            saved = diffs.from_range(project.root, "HEAD~1")
            assert saved.read_text(encoding="utf-8") == "review material"
        else:
            store.record_shown(project.root, "test-plan")
            assert store.was_shown(project.root, "test-plan")
    finally:
        os.umask(previous_mask)

    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    if existing:
        assert (folder / "previous").read_text(encoding="utf-8") == "saved review data"


def test_first_run_links_every_finding_to_its_turns(project: Project) -> None:
    before = snapshot(project.root)
    folder, state, _ask = project.run(simple_review)

    assert state["status"] == "done"
    outcome = fd.load(folder)
    assert [f.id for f in outcome.findings] == ["F1", "F2", "F3"]
    merged = outcome.findings[0]
    assert merged.raised_by == ["claude", "gemini"]
    assert merged.families == ["anthropic", "google"]
    turns = store.turns(folder)
    for finding in outcome.findings:
        assert finding.turns, finding.id
        for ref in finding.turns:
            assert ref.turn in turns and turns[ref.turn]["participant"] == ref.participant

    text = report.render_text(report.build(folder))
    assert "written by claude-opus-5-5 (Anthropic, also a participant's family)" in text
    assert "Model families taking part: Anthropic, Google" in text
    assert "Stated in this run: claude 2 · gemini 2" in text
    assert "F1 [blocker]  Gate 1 has no owner  [claude, gemini · Anthropic, Google" in text
    html = folder.report_html.read_text()
    assert "<details class='turn' data-turn='turn-1-t2'>" in html
    assert html.count("Nobody owns gate 1 matters.") == 1  # each turn's text is there once
    assert "3 sessions" in text

    # Nothing else changes: no user file changed, and the run kept its copy of the material.
    assert snapshot(project.root) == before
    assert folder.material_text() == (project.root / "PRD.md").read_text()


def test_report_counts_usage_once_per_attempt_and_keeps_missing_counts(project: Project) -> None:
    folder, _, _ = project.run(simple_review)
    log = store.EventLog(folder.events, "test")
    log.emit(
        EventType.TURN_FINISHED,
        turn="retry",
        participant="claude",
        status="failed",
        provenance={"tool": "claude"},
        usage={"input_tokens": 100, "cached_tokens": 90},
    )
    log.emit(
        EventType.TURN_FINISHED,
        turn="retry",
        participant="claude",
        status="succeeded",
        provenance={"tool": "claude"},
        usage={"input_tokens": 200, "output_tokens": 0},
    )
    log.emit(EventType.MESSAGE_COMMITTED, turn="retry", usage={"input_tokens": 200})
    data = report.build(folder)
    counts = data["sessions"]["tokens_by_tool"]["claude"]
    assert counts["input_tokens"] == 300
    assert counts["output_tokens"] == 0
    assert counts["cached_tokens"] == 90
    assert counts["total_tokens"] is None
    assert counts["reported_turns"] == {"input_tokens": 2, "output_tokens": 1, "cached_tokens": 1}
    text = report.render_text(data)
    assert "input 300 (2/4 turns)" in text
    assert "output 0 (1/4 turns)" in text
    assert "total unavailable" in text
    assert "Reported tokens" in report.render_html(data, project.root)


def test_no_finding_is_lost_when_the_writer_drops_one(project: Project) -> None:
    def answer(phase: str, tool: str, prompt: str) -> Any:
        if phase == "writer":
            return {
                "findings": [
                    {"title": "Gate 1 has no owner", "sources": ["claude-1", "gemini-1"]},
                    {"title": "Invented by the writer", "sources": []},
                ]
            }
        return simple_review(phase, tool, prompt)

    folder, state, _ask = project.run(answer)

    titles = [f.title for f in fd.load(folder).findings]
    assert titles == ["Gate 1 has no owner", "Panels are out of scope", "No rollback plan"]
    assert state["status"] == "done"


def test_a_failed_writer_is_flagged_and_findings_stay(project: Project) -> None:
    def answer(phase: str, tool: str, prompt: str) -> Any:
        return "I would rather chat." if phase == "writer" else simple_review(phase, tool, prompt)

    folder, state, ask = project.run(answer)

    assert state["status"] == "partial"
    assert len(ask.prompts("writer")) == 2  # retried once
    assert "could not be read" in ask.prompts("writer")[1]
    outcome = fd.load(folder)
    assert len(outcome.findings) == 4  # unmerged: every stated finding on its own
    data = report.build(folder)
    text = report.render_text(data)
    html = report.render_html(data, project.root)
    preview = posting.preview(posting.compose(project.root, folder))
    assert "The report writer failed; findings are listed unmerged." in preview
    assert "report writer merged" not in preview
    for rendered in (text, html):
        assert "report writer failed; findings are listed unmerged" in rendered
        assert "written by claude-opus-5-5" not in rendered
    lines = text.splitlines()
    assert any(line.startswith("! the report writer failed") for line in lines[:8])
    assert lines.index("") > 5  # failures come before the findings


def test_a_failed_participant_is_named_at_the_top(project: Project) -> None:
    def answer(phase: str, tool: str, prompt: str) -> Any:
        if tool == "antigravity-cli":
            return None
        if phase == "writer":
            return {"findings": [{"title": "Gate 1 has no owner", "sources": ["claude-1"]}]}
        return simple_review(phase, tool, prompt)

    folder, state, _ask = project.run(answer)

    assert state["status"] == "partial"
    text = report.render_text(report.build(folder))
    assert "! gemini failed (first view): antigravity-cli session ended" in text
    assert len(fd.load(folder).findings) == 2


def test_a_run_that_cannot_go_on_ends_with_a_reason_and_no_report(project: Project) -> None:
    folder, state, _ask = project.run(lambda phase, tool, prompt: None)

    assert state["status"] == "failed"
    assert "no participant gave a first view" in state["reason"]
    assert not folder.findings.exists() and not folder.report_html.exists()
    events = store.read_events(folder.events)
    assert events[-1].type is EventType.CONVERSATION_FINISHED


def test_the_same_recipe_runs_on_another_document(project: Project) -> None:
    recipe_before = (project.root / "recipes/review.yml").read_bytes()
    project.write("docs/plan.md", "# Plan\n\nShip it on Friday.\n")
    project.run(simple_review)
    folder, state, ask = project.run(simple_review, "docs/plan.md")

    assert state["status"] == "done"
    assert "Ship it on Friday." in ask.prompts("first")[0]
    assert report.build(folder)["material"] == ["docs/plan.md"]
    assert (project.root / "recipes/review.yml").read_bytes() == recipe_before


def test_check_again_gives_every_earlier_finding_a_verdict(project: Project) -> None:
    first, _state, _ask = project.run(simple_review)
    fd.note(first, "F2", "I removed panels from release 1")  # a claim; the text still has them
    project.write("PRD.md", REVISED)

    folder, state, ask = project.run(second_review(STANDARD_VERDICTS, SAME_AS), prior="last")

    assert state["status"] == "done"
    by_id = {f.id: f for f in fd.load(folder).findings}
    assert by_id["F1"].status == "resolved"
    assert by_id["F1"].evidence is not None and by_id["F1"].evidence.text == QUOTE["text"]
    # "fixed" with no evidence never counts, whoever says it, and the author's note is no proof.
    assert by_id["F2"].status == "open"
    assert any("without evidence" in remark for remark in by_id["F2"].remarks)
    # Raised again in a fresh view: the same finding, not a new one.
    assert by_id["F3"].status == "open" and not by_id["F3"].new
    assert "Still no rollback plan" not in [f.title for f in by_id.values()]
    assert by_id["F4"].new and by_id["F4"].title == "Gate 2 timing is unclear"

    # The first view is fresh: no earlier findings, IDs or author notes.
    for prompt in ask.prompts("first"):
        assert "F1" not in prompt and "no owner" not in prompt and "I removed panels" not in prompt
    for prompt in ask.prompts("verdicts"):
        assert "F2: Panels are out of scope" in prompt
        assert "author's note: I removed panels from release 1" in prompt

    data = report.build(folder)
    assert data["counts"] == {"resolved": 1, "open": 2, "dismissed": 0, "new": 1}
    text = report.render_text(data)
    assert "✓ Resolved  F1 [blocker]  Gate 1 has no owner  [claude quotes “Gate 1 is owned" in text
    assert "+ New       F4  Gate 2 timing is unclear" in text
    assert text.index("Earlier findings") < text.index("New findings")
    open_line = next(line for line in text.splitlines() if "F3  No rollback plan" in line)
    # Reviewers run side by side, so which turn numbers each gets varies: read them back.
    assert open_line.endswith(", and run 1]")
    refs = set(open_line.rsplit(" · ", 1)[1].removesuffix(", and run 1]").split(", "))
    turns = {
        (event.data["participant"], event.data["phase"]): event.data["turn"]
        for event in store.read_events(folder.events)
        if event.type is EventType.TURN_STARTED
    }
    assert refs == {
        f"gemini {turns['gemini', 'first view']}",
        f"claude {turns['claude', 'verdicts']}",
        f"gemini {turns['gemini', 'verdicts']}",
    }


def test_unchanged_material_never_resolves_anything(project: Project) -> None:
    project.run(simple_review)
    verdicts = {
        tool: [
            {
                "id": fid,
                "verdict": "resolved",
                "evidence": {"kind": "quote", "text": "Gate 1 ships when ready."},
            }
            for fid in ("F1", "F2", "F3")
        ]
        for tool in ("claude", "antigravity-cli")
    }

    folder, _state, _ask = project.run(second_review(verdicts), prior="1")

    outcome = fd.load(folder)
    assert [f.status for f in outcome.findings if not f.new] == ["open", "open", "open"]
    assert "the material did not change" in outcome.get("F1").remarks[0]


def test_a_cited_deletion_counts_and_evidence_is_kept(project: Project) -> None:
    project.run(simple_review)
    project.write("PRD.md", "# Spec\n\nGate 1 ships when ready.\n")
    deletion = {"kind": "deletion", "text": "Panels are in release 1."}
    verdicts = {
        tool: [
            {"id": "F1", "verdict": "still_open"},
            {"id": "F2", "verdict": "resolved", "evidence": deletion},
            {"id": "F3", "verdict": "still_open"},
        ]
        for tool in ("claude", "antigravity-cli")
    }
    second, _state, _ask = project.run(second_review(verdicts), prior="last")
    assert fd.load(second).get("F2").status == "resolved"

    # A later run does not ask about it again, and it keeps its evidence.
    later = {
        tool: [{"id": "F1", "verdict": "still_open"}] for tool in ("claude", "antigravity-cli")
    }
    third, _state, ask = project.run(second_review(later), prior="last")

    kept = fd.load(third).get("F2")
    assert kept.status == "resolved" and kept.evidence is not None
    assert kept.evidence.kind == "deletion" and kept.evidence.run == second.id
    assert "F2:" not in ask.prompts("verdicts")[0]
    assert fd.load(third).get("F1").history[-1].run == third.id


def test_a_reviewers_own_verdict_outweighs_its_loose_link(project: Project) -> None:
    project.run(simple_review)
    project.write("PRD.md", REVISED)
    verdicts = {
        tool: [{"id": "F1", "verdict": "resolved", "evidence": QUOTE}]
        for tool in ("claude", "antigravity-cli")
    }
    linked = {"antigravity-cli": [{"finding": "gemini-1", "earlier": "F1"}]}

    folder, _state, _ask = project.run(second_review(verdicts, linked), prior="last")

    outcome = fd.load(folder)
    assert outcome.get("F1").status == "resolved" and outcome.disagreements == []
    assert "Still no rollback plan" in [f.title for f in outcome.findings if f.new]


def test_a_finding_left_open_by_one_run_can_be_resolved_by_the_next(project: Project) -> None:
    project.run(simple_review)
    project.write("PRD.md", REVISED)
    split = {
        "claude": [{"id": "F1", "verdict": "resolved", "evidence": QUOTE}],
        "antigravity-cli": [{"id": "F1", "verdict": "still_open"}],
    }
    second, _state, _ask = project.run(second_review(split), prior="last")
    assert fd.load(second).get("F1").status == "open"
    agreed = {
        tool: [{"id": "F1", "verdict": "resolved", "evidence": QUOTE}]
        for tool in ("claude", "antigravity-cli")
    }

    # The material is the same as in the second run, but not as when F1 was raised.
    third, _state, _ask = project.run(second_review(agreed), prior="last")

    assert fd.load(third).get("F1").status == "resolved"


def test_reviewers_who_disagree_leave_it_open(project: Project) -> None:
    project.run(simple_review)
    project.write("PRD.md", REVISED)
    verdicts = {
        "claude": [{"id": "F1", "verdict": "resolved", "evidence": QUOTE}],
        "antigravity-cli": [{"id": "F1", "verdict": "still_open", "comment": "no date"}],
    }

    folder, _state, _ask = project.run(second_review(verdicts), prior="last")

    outcome = fd.load(folder)
    assert outcome.get("F1").status == "open"
    assert outcome.disagreements[0].topic == "Whether F1 is resolved"
    assert "no participant gave a verdict" in outcome.get("F2").remarks[0]


def test_a_dismissed_finding_stays_dismissed_and_can_only_be_objected_to(project: Project) -> None:
    first, _state, _ask = project.run(simple_review)
    fd.dismiss(first, "F2", "Panels stay; the partners asked for them.")
    assert fd.load(first).get("F2").status == "dismissed"
    project.write("PRD.md", REVISED)

    def answer(phase: str, tool: str, prompt: str) -> Any:
        if phase == "first" and tool == "claude":
            return findings(("Panels should be dropped", "blocker"))
        if phase == "verdicts" and tool == "claude":
            return {
                "verdicts": [{"id": "F2", "verdict": "still_open"}],
                "same_as": [{"finding": "claude-1", "earlier": "F2"}],
                "objections": [{"id": "F2", "text": "Panels double the scope."}],
            }
        if phase == "verdicts":
            return {"verdicts": []}
        if phase == "writer":
            return {"findings": [{"title": "Still no rollback plan", "sources": ["gemini-1"]}]}
        return second_review({})(phase, tool, prompt)

    folder, _state, ask = project.run(answer, prior="last")

    outcome = fd.load(folder)
    dismissed = outcome.get("F2")
    assert dismissed.status == "dismissed"
    assert dismissed.dismissal is not None and "Panels stay" in dismissed.dismissal.note
    assert len(dismissed.objections) == 2 and all(o.turn.turn for o in dismissed.objections)
    assert "Panels should be dropped" not in [f.title for f in outcome.findings]
    assert "dismissed by the author: Panels stay" in ask.prompts("verdicts")[0]
    text = report.render_text(report.build(folder))
    assert "– Dismissed F2  Panels are out of scope  [author's note: Panels stay" in text
    assert "objection by claude" in text


def test_findings_keep_their_ids_across_three_runs(project: Project) -> None:
    project.run(simple_review)
    project.write("PRD.md", REVISED)
    project.run(second_review(STANDARD_VERDICTS, SAME_AS), prior="last")
    project.write("PRD.md", REVISED + "\nGate 2 ships in April.\n")
    verdicts = {
        "claude": [
            {
                "id": "F4",
                "verdict": "resolved",
                "evidence": {"kind": "quote", "text": "Gate 2 ships in April."},
            }
        ],
        "antigravity-cli": [],
    }

    def answer(phase: str, tool: str, prompt: str) -> Any:
        if phase == "first":
            return {"findings": []}
        return second_review(verdicts)(phase, tool, prompt)

    third, state, ask = project.run(answer, prior="last")

    assert state["status"] == "done"
    assert ask.prompts("writer") == []  # nothing new to merge, so no writer session
    assert "so no report writer ran" in report.render_text(report.build(third)).splitlines()[0]
    preview = posting.preview(posting.compose(project.root, third))
    assert "No new findings to merge, so no report writer ran." in preview
    assert "report writer merged" not in preview
    by_id = {f.id: f for f in fd.load(third).findings}
    assert list(by_id) == ["F1", "F2", "F3", "F4"]
    assert by_id["F1"].status == "resolved" and by_id["F4"].status == "resolved"
    assert [entry.run for entry in by_id["F3"].history] == [1, 2, 3]
    assert by_id["F1"].first_run == 1 and by_id["F4"].first_run == 2


def test_a_reviewer_that_found_nothing_is_named() -> None:
    seats = [{"id": "correctness", "stated": 0}, {"id": "security", "stated": 3}, {"id": "late"}]

    assert report._stated_line(seats) == "Stated in this run: correctness nothing · security 3"
    assert report._stated_line([{"id": "late", "stated": None}]) is None
    looked = [{"id": "a", "tool_steps": 0}, {"id": "b", "tool_steps": 12}, {"id": "c"}]
    assert report._looked_line(looked) == "Used tools before answering: a not at all · b 12"
    assert report._looked_line([{"id": "c", "tool_steps": None}]) is None


def test_reviewers_who_agree_it_is_still_open_share_a_line() -> None:
    remarks = [
        "still open, says claude: nothing changed",
        "still open, says gemini: the gate has no owner yet",
        "objection kept",
    ]

    assert report._remarks(remarks) == [
        "still open, say claude, gemini. claude: nothing changed",
        "objection kept",
    ]
    assert report._remarks(remarks[:1]) == remarks[:1]
    assert report.diffs.label("/home/x/.comitia/projects/p/diffs/pr-12.diff") == "PR #12"
    assert report.diffs.label("docs/PRD.md") == "docs/PRD.md"


def test_the_report_says_who_used_tools_before_answering(project: Project) -> None:
    # Claude answered without opening anything; Gemini looked; nobody is "not reported".
    folder, state, _ask = project.run(simple_review, tool_steps={"claude": 0, "antigravity-cli": 7})
    assert state["status"] == "done"
    data = report.build(folder)
    assert {seat["id"]: seat["tool_steps"] for seat in data["participants"]} == {
        "claude": 0,
        "gemini": 7,
    }
    assert "Used tools before answering: claude not at all · gemini 7" in report.render_text(data)

    # A tool that does not say is left out rather than shown as zero.
    folder, _state, _ask = project.run(simple_review, tool_steps={"antigravity-cli": 3})
    text = report.render_text(report.build(folder))
    assert "Used tools before answering: gemini 3" in text
    folder, _state, _ask = project.run(simple_review)
    assert "Used tools before answering" not in report.render_text(report.build(folder))


# -- a concern raised again joins its earlier finding --------------------------------------


def _again(
    writer: list[dict[str, Any]], verdicts: dict[str, list[dict[str, Any]]] | None = None
) -> Any:
    """Claude raises gate 2's timing, Gemini a panels point; the writer maps them as given."""
    prompts_seen: list[str] = []

    def answer(phase: str, tool: str, prompt: str) -> Any:
        if phase == "first":
            if tool == "claude":
                return findings(("Gate 2 timing is unclear", "advice"))
            return findings(("Panels should be dropped", "advice"))
        if phase == "verdicts":
            return {"verdicts": (verdicts or {}).get(tool, [])}
        prompts_seen.append(prompt)
        return {"findings": writer, "disagreements": []}

    answer.prompts = prompts_seen  # type: ignore[attr-defined]
    return answer


def _merged(title: str, source: str, same_as: str = "") -> dict[str, Any]:
    return {
        "title": title,
        "summary": f"{title}.",
        "severity": "advice",
        "sources": [source],
        "same_as": same_as,
    }


def test_a_concern_another_reviewer_raises_again_joins_its_dismissed_finding(
    project: Project,
) -> None:
    first, _state, _ask = project.run(simple_review)
    fd.dismiss(first, "F2", "Panels stay; the partners asked for them.")
    project.write("PRD.md", REVISED)
    answer = _again(
        [
            _merged("Panels should be dropped", "gemini-1", same_as="F2"),
            _merged("Gate 2 timing is unclear", "claude-1"),
        ]
    )

    folder, _state, _ask = project.run(answer, prior="last")

    assert "F2 (dismissed): Panels are out of scope" in answer.prompts[0]
    outcome = fd.load(folder)
    # Two statements: one is a new finding, the other an objection on F2. No new ID for it.
    assert [item.title for item in outcome.findings if item.new] == ["Gate 2 timing is unclear"]
    dismissed = outcome.get("F2")
    assert dismissed.status == "dismissed"
    [objection] = dismissed.objections
    assert (objection.participant, objection.text) == (
        "gemini",
        "raised it again: Panels should be dropped",
    )
    assert objection.turn.run == folder.id


def test_a_concern_raised_again_credits_its_open_finding(project: Project) -> None:
    project.run(simple_review)
    project.write("PRD.md", REVISED)
    answer = _again(
        [
            _merged("Gate 2 timing is unclear", "claude-1", same_as="[f1]"),
            _merged("Panels should be dropped", "gemini-1"),
        ]
    )

    folder, _state, _ask = project.run(answer, prior="last")

    outcome = fd.load(folder)
    assert [item.title for item in outcome.findings if item.new] == ["Panels should be dropped"]
    gate = outcome.get("F1")
    assert gate.status == "open"
    assert any(ref.run == folder.id and ref.participant == "claude" for ref in gate.turns)


def test_a_writer_naming_no_earlier_finding_gives_a_new_one(project: Project) -> None:
    project.run(simple_review)
    project.write("PRD.md", REVISED)
    answer = _again(
        [
            _merged("Gate 2 timing is unclear", "claude-1", same_as="F99"),
            _merged("Panels should be dropped", "gemini-1"),
        ]
    )

    folder, _state, _ask = project.run(answer, prior="last")

    new = [item.title for item in fd.load(folder).findings if item.new]
    assert new == ["Gate 2 timing is unclear", "Panels should be dropped"]


def test_a_concern_matching_a_resolved_finding_is_new_and_says_so(project: Project) -> None:
    project.run(simple_review)
    project.write("PRD.md", REVISED)
    # Claude resolves F3 with evidence in this run; the writer still maps Gemini's point to it.
    answer = _again(
        [
            _merged("Panels should be dropped", "gemini-1", same_as="F3"),
            _merged("Gate 2 timing is unclear", "claude-1"),
        ],
        verdicts={"claude": [{"id": "F3", "verdict": "resolved", "evidence": QUOTE}]},
    )

    folder, _state, _ask = project.run(answer, prior="last")

    outcome = fd.load(folder)
    assert outcome.get("F3").status == "resolved"
    new = {item.title: item for item in outcome.findings if item.new}
    assert set(new) == {"Panels should be dropped", "Gate 2 timing is unclear"}
    assert new["Panels should be dropped"].remarks == ["the same concern as F3, resolved earlier"]


def test_a_reviewer_that_already_objected_is_not_counted_twice(project: Project) -> None:
    first, _state, _ask = project.run(simple_review)
    fd.dismiss(first, "F2", "Panels stay; the partners asked for them.")
    project.write("PRD.md", REVISED)
    objected = {"antigravity-cli": [{"id": "F1", "verdict": "still_open"}]}
    answer = _again([_merged("Panels should be dropped", "gemini-1", same_as="F2")], objected)

    def with_objection(phase: str, tool: str, prompt: str) -> Any:
        reply = answer(phase, tool, prompt)
        if phase == "verdicts" and tool == "antigravity-cli":
            reply["objections"] = [{"id": "F2", "text": "Panels double the scope."}]
        return reply

    folder, _state, _ask = project.run(with_objection, prior="last")

    [objection] = fd.load(folder).get("F2").objections
    assert (objection.participant, objection.text) == ("gemini", "Panels double the scope.")
