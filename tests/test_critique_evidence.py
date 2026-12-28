"""A critique is evidence about the version the critic actually read."""

import json

from test_drafts import DRAFT
from test_runner import ByRole, Responses, prepare

from comitia import findings, runner


def test_critique_deletions_use_each_cited_draft(project):
    spec = DRAFT.replace("type: artifact", "primary: true, type: artifact") + (
        "  review: {type: findings, source: participants}\n"
    )
    versions = ["Retire all legacy clients.", "Drop support for offline edits.", "Support both."]
    path = project.write("draft.md", versions[0])
    first = prepare(project, spec, material=[path])

    def edit(base, text, stop):
        return json.dumps(dict(base=base, reason="revise", text=text, stop=stop))

    claims = [
        {
            "title": f"Problem in draft {i}",
            "severity": "blocker",
            "turns": [f"critique-{i}-reader"],
            "quote": versions[i],
        }
        for i in (0, 1)
    ]
    replies = ByRole(
        reader=Responses("Keep old clients.", "Keep offline edits.", json.dumps(claims)),
        editor=Responses(edit("v0", versions[1], False), edit("v1", versions[2], True), "[]"),
    )
    assert runner.execute(first, ask=replies)["status"] == "done"
    path.write_text(versions[2])
    second = prepare(project, spec, material=[path], prior=first.id)
    votes = {
        f"F{i + 1}": dict(verdict="fixed", reason="removed", kind="deletion", text=versions[i])
        for i in (0, 1)
    }
    recheck = ByRole(
        reader=Responses("Keep both.", json.dumps(votes), "[]"),
        editor=Responses(edit("v0", versions[2], True), "[]"),
    )
    assert runner.execute(second, ask=recheck)["status"] == "done"
    result = findings.load(second)
    assert [f.status for f in result.findings] == ["resolved", "resolved"]
    assert [f.evidence.text for f in result.findings] == versions[:2]


def test_old_owner_citation_prompt_keeps_queued_valid_human_claims(project):
    from test_drafts import CHANGE
    from test_synthesis import reply

    from comitia import records

    text = (
        DRAFT.replace("reader: {tool: claude}", "owner: {human: true}").replace(
            "type: artifact", "primary: true, type: artifact"
        )
        + "  review: {type: findings, source: participants}\n"
    )
    run = prepare(project, text, material=[project.root / "PRD.md"])
    script = Responses(json.dumps(CHANGE), "[]")
    assert runner.execute(run, ask=script)["status"] == "waiting"
    reply(run, "improve the draft")
    assert runner.execute(run, ask=script)["status"] == "waiting"
    reply(run, [dict(title="Risk", severity="advice", turns=["critique-0-owner"])])
    ledger = records.Ledger(run)
    request = ledger.data["pending"]
    assert "Allowed IDs: critique-0-owner." in request["prompt"]
    request["prompt"] = request["prompt"].replace("critique-0-owner.", "critique-0-owner, v0.", 1)
    ledger.save()
    assert runner.execute(run, ask=script)["status"] == "done"
    assert findings.load(run).get("F1").title == "Risk"


def test_a_matched_finding_can_cite_more_than_one_reviewed_draft():
    from comitia import revisions, visibility

    finding = findings.Finding(
        id="F1",
        title="Risk",
        first_run=1,
        quotes=["first quote", "second quote"],
        turns=[
            findings.TurnRef(run=2, participant="owner", turn=k)
            for k in ["critique-0-owner", "critique-1-owner"]
        ],
    )
    rows = [
        visibility.row("v0", "owner", "artifact", "first quote"),
        visibility.row(
            "critique-0-owner", "owner", "shared_turns", {"critique": "a", "version": "v0"}
        ),
        visibility.row("v1", "editor", "artifact", "second quote"),
        visibility.row(
            "critique-1-owner", "owner", "shared_turns", {"critique": "b", "version": "v1"}
        ),
    ]
    assert visibility.own_turns([*rows, {"id": "prior-findings", "findings": []}], "owner") == {
        "critique-0-owner",
        "critique-1-owner",
    }
    sources = revisions._cited_draft(finding, rows, {}, 2)
    assert sources["draft"] == "second quote" and "first quote" in sources.values()


def test_obsolete_claim_request_with_only_the_callers_draft_is_retired(project, monkeypatch):
    from comitia import records, service, visibility

    text = """attempts: 1
participants:
  editor: {tool: claude}
  critic: {tool: claude}
  owner: {human: true}
lead: {participant: owner, authority: decide}
exchange: {type: critique, reviser: editor, max_rounds: 1}
outputs:
  findings: {type: findings, source: participants}
"""
    run = prepare(project, text, material=[project.root / "PRD.md"])
    original = visibility.own_turns
    with monkeypatch.context() as patch:
        patch.setattr(
            visibility,
            "own_turns",
            lambda rows, who: {"v0"} if who == "owner" else original(rows, who),
        )
        assert (
            runner.execute(run, ask=Responses("feedback", "bad revision", "[]"))["status"]
            == "waiting"
        )
    pending = runner.report(run)["pending"]
    assert pending["expires"] == 0
    service.resume(run, lambda _: "user")
    assert runner.execute(run, ask=Responses())["status"] == "partial"
    assert records.Ledger(run).data["pending"] is None


def test_deletion_or_quote_must_come_from_a_single_capture():
    drafts = ("First draft. Release before", "September when ready.")
    forged = "Release before September"
    assert not findings.check_evidence("deletion", forged, current="Updated.", prior=drafts)[0]
    assert not findings.check_evidence("quote", forged, current=drafts, prior="Earlier.")[0]
    assert findings.check_evidence(
        "deletion", "September when ready", current="Updated.", prior=drafts
    )[0]
