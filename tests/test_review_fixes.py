"""Defects found reviewing the whole product, each pinned by the case that showed it."""

from __future__ import annotations

from conftest import Project
from crossby.api import MCPServerConfig
from test_claims import CLAIM, REVIEW
from test_runner import Responses, prepare

from comitia import control, runner, store
from comitia import findings as fd
from comitia import plan as planning


def test_a_long_sentence_of_instructions_is_text_not_a_file_name(project: Project) -> None:
    # Longer than a file name may be: asking the filesystem about it is an error.
    told = "Review this as the engineer who will be paged for it at night. " * 6
    spec = REVIEW.replace("tool: claude", f'tool: claude, instructions: "{told}"')
    from comitia import records

    assert records.verify(prepare(project, spec))[1].instructions["reader"] == told


def test_a_finding_without_a_title_retries(project):
    folder = prepare(project, REVIEW)
    runner.execute(folder, ask=Responses('[{"detail":"missing title"}]', CLAIM))
    assert fd.load(folder).get("F1").title == "risk"


def test_a_line_cut_short_in_the_authors_log_does_not_lose_the_report(project):
    folder = prepare(project, REVIEW)
    runner.execute(folder, ask=Responses(CLAIM))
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
