import pytest
from test_claims import CLAIM, REVIEW
from test_runner import Responses, prepare

from comitia import diffs, posting


def test_delivery(project, monkeypatch):
    dest = {"pr": 12, "head": "a" * 40, "repo": "github.com/o/r"}
    root = project.root
    monkeypatch.setattr(diffs, "revision", lambda *a: dest.copy())
    monkeypatch.setattr(diffs, "fetch_pull_request", lambda *a: "diff text")
    run = prepare(project, REVIEW, material=[root / "PRD.md", diffs.from_pull_request(root, 12)])
    from comitia import runner

    runner.execute(run, ask=Responses(CLAIM))
    assert {"post", "export", "note", "dismiss"} <= set(runner.report(run)["actions"])
    preview = posting.compose(root, run)
    sent = []

    def crash(root, args, payload):
        sent.append(payload)
        raise OSError("after delivery")

    monkeypatch.setattr(posting, "_gh", crash)
    dest["head"] = "b" * 40
    assert "risk" in posting.markdown(posting.compose(root, run, local=True))
    with pytest.raises(posting.PostError, match="revision"):
        posting.send(root, run, preview, approved_via="user")
    dest["head"] = "a" * 40
    with pytest.raises(OSError):
        posting.send(root, run, preview, approved_via="user")
    with pytest.raises(posting.PostError, match="attempted"):
        posting.send(root, run, preview, approved_via="user")
    assert sent == [{"event": "COMMENT", "body": preview.body, "commit_id": dest["head"]}]
