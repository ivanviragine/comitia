"""Defects found reviewing the whole product, each pinned by the case that showed it."""

from __future__ import annotations

from typing import Any

from conftest import Project, findings
from crossby.api import MCPServerConfig

from comitia import control, prompts, store
from comitia import findings as fd
from comitia import plan as planning


def test_a_long_sentence_of_instructions_is_text_not_a_file_name(project: Project) -> None:
    # Longer than a file name may be: asking the filesystem about it is an error.
    told = "Review this as the engineer who will be paged for it at night. " * 6
    project.write(
        "recipes/review.yml",
        f"participants:\n  - id: claude\n    tool: claude\n    instructions: >-\n      {told}\n",
    )
    _plan, inputs = project.plan()
    assert inputs.instructions["claude"].strip() == told.strip()


def test_a_finding_without_a_title_is_not_dropped() -> None:
    answer = (
        '{"findings": [{"detail": "The retry loop never backs off.\\nIt hammers the API.", '
        '"severity": "blocker"}, {"title": "", "quote": "x = 1"}, {"severity": "advice"}]}'
    )
    found = prompts.parse_first_view(answer, "claude")
    assert [(item.ref, item.title, item.severity) for item in found] == [
        ("claude-1", "The retry loop never backs off. It hammers the API.", "blocker"),
        ("claude-2", "x = 1", "advice"),
    ]
    merged = prompts.parse_writer('{"findings": [{"summary": "Say when.", "sources": ["a-1"]}]}')
    assert [item.title for item in merged.findings] == ["Say when."]


def test_the_writer_cannot_lower_a_blocker(project: Project) -> None:
    def answer(phase: str, tool: str, prompt: str) -> Any:
        if phase == "first":
            if tool == "claude":
                return findings(("Gate 1 has no owner", "blocker"))
            return findings(("No rollback plan", "advice"))
        return {
            "findings": [
                {"title": "Gate 1 has no owner", "severity": "advice", "sources": ["claude-1"]},
                {"title": "No rollback plan", "severity": "blocker", "sources": ["gemini-1"]},
            ]
        }

    folder, _state, _ask = project.run(answer)
    severities = {item.title: item.severity for item in fd.load(folder).findings}
    # Lowering a reviewer's blocker is refused; raising a point to one is the writer's call.
    assert severities == {"Gate 1 has no owner": "blocker", "No rollback plan": "blocker"}


def test_a_line_cut_short_in_the_authors_log_does_not_lose_the_report(project: Project) -> None:
    def answer(phase: str, tool: str, prompt: str) -> Any:
        if phase == "first":
            return findings(("Gate 1 has no owner", "blocker"))
        return {"findings": []}

    folder, _state, _ask = project.run(answer)
    fd.note(folder, "F1", "Named an owner.")
    with folder.author.open("a", encoding="utf-8") as handle:
        handle.write('{"kind": "note", "finding": "F1", "te\n[1, 2]\n')
    assert [note.text for note in fd.load(folder).get("F1").notes] == ["Named an owner."]


def test_a_run_whose_process_never_took_over_is_interrupted() -> None:
    assert control.current_status({"status": "starting", "started": store.now()}) == "starting"
    long_ago = "2026-01-01T00:00:00+00:00"
    assert control.current_status({"status": "starting", "started": long_ago}) == "interrupted"
    assert control.current_status({"status": "starting"}) == "starting"
    assert control.current_status({"status": "done", "started": long_ago}) == "done"


def test_an_mcp_servers_summary_shows_no_credential() -> None:
    server = MCPServerConfig(
        url="https://user:s3cret@mcp.example.com/v1?key=abc",
        transport="http",
        headers={"X-Api-Key": "abc"},
    )
    assert planning._mcp_summary(server) == "https://mcp.example.com/v1 · headers X-Api-Key"
