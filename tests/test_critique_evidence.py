"""A critique is evidence about the version the critic actually read."""

import json

from test_drafts import DRAFT
from test_runner import Responses, prepare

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
    replies = Responses(
        "Keep old clients.",
        edit("v0", versions[1], False),
        "Keep offline edits.",
        edit("v1", versions[2], True),
        "[]",
        json.dumps(claims),
    )
    assert runner.execute(first, ask=replies)["status"] == "done"
    path.write_text(versions[2])
    second = prepare(project, spec, material=[path], prior=first.id)
    votes = {
        f"F{i + 1}": dict(verdict="fixed", reason="removed", kind="deletion", text=versions[i])
        for i in (0, 1)
    }
    recheck = Responses("Keep both.", edit("v0", versions[2], True), json.dumps(votes), "[]", "[]")
    assert runner.execute(second, ask=recheck)["status"] == "done"
    result = findings.load(second)
    assert [f.status for f in result.findings] == ["resolved", "resolved"]
    assert [f.evidence.text for f in result.findings] == versions[:2]
