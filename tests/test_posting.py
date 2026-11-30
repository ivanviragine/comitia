"""Posting a run's findings: what is sent is what was shown, and only with approval."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from conftest import Project
from typer.testing import CliRunner

from comitia import cli, diffs, posting, store, web

runner = CliRunner()

DIFF = """\
diff --git a/app/tokens.py b/app/tokens.py
--- a/app/tokens.py
+++ b/app/tokens.py
@@ -10,4 +10,5 @@ def issue(user):
     token = secrets.token_hex(16)
-    store.save(token, ttl=3600)
+    store.save(token, ttl=86400)
+    audit.log("issued", user)
     return token
diff --git a/README.md b/README.md
--- a/README.md
+++ b/README.md
@@ -1,2 +1,2 @@
 # App
-Tokens last an hour.
+Tokens last a day.
"""


def review(phase: str, tool: str, prompt: str) -> Any:
    """Claude quotes an added line; Gemini raises a point with nothing to quote."""
    if phase == "first":
        if tool == "claude":
            quoted = {
                "title": "A day is too long for a reset token",
                "detail": "Shorten the lifetime.",
                "severity": "blocker",
                "quote": "+    store.save(token, ttl=86400)",
            }
            return {"findings": [quoted]}
        loose = {"title": "No test covers expiry", "detail": "Add one.", "severity": "advice"}
        return {"findings": [{**loose, "quote": ""}]}
    return {"findings": [], "disagreements": []}  # the writer adds nothing: both stand alone


@pytest.fixture
def reviewed(project: Project, monkeypatch: pytest.MonkeyPatch) -> tuple[Project, dict[str, str]]:
    """A finished run on pull request 12, and the pull request's diff as GitHub has it now."""
    live = {"text": DIFF}

    def capture(command: list[str], root: Any, what: str) -> str:
        return live["text"] if command[:3] == ["gh", "pr", "diff"] else "abc123"

    monkeypatch.setattr(diffs, "_capture", capture)
    saved = diffs.from_pull_request(project.root, 12)
    _folder, state, _ask = project.run(review, material=str(saved))
    assert state["status"] == "done"
    return project, live


def test_a_quote_is_placed_on_its_line_of_the_diff() -> None:
    assert posting.locate(DIFF, "+    store.save(token, ttl=86400)") == (
        "app/tokens.py",
        11,
        "RIGHT",
    )
    assert posting.locate(DIFF, 'audit.log("issued", user)') == ("app/tokens.py", 12, "RIGHT")
    # An unchanged line is still a line of the new file; a removed one is on the old side.
    assert posting.locate(DIFF, "token = secrets.token_hex(16)") == ("app/tokens.py", 10, "RIGHT")
    assert posting.locate(DIFF, "store.save(token, ttl=3600)") == ("app/tokens.py", 11, "LEFT")
    assert posting.locate(DIFF, "Tokens last a day.") == ("README.md", 2, "RIGHT")
    # Too short to say which line, or not in the diff at all.
    assert posting.locate(DIFF, "token") is None
    assert posting.locate(DIFF, "nothing like this is in the change") is None


def test_the_post_is_composed_from_the_run_and_shown_whole(
    reviewed: tuple[Project, dict[str, str]],
) -> None:
    project, _live = reviewed
    folder = store.find_run(project.root, "last")

    post = posting.compose(project.root, folder)

    assert post.destination == {"pr": 12} and post.where == "pull request #12"
    assert post.findings == ("F1", "F2")
    [comment] = post.comments
    assert (comment.finding, comment.path, comment.line, comment.side) == (
        "F1",
        "app/tokens.py",
        11,
        "RIGHT",
    )
    assert "**F1 · blocker · A day is too long for a reset token**" in comment.body
    assert "_Raised by claude._" in comment.body
    # The placed finding is one line in the body; the other is there in full.
    assert "see the comment on `app/tokens.py` line 11" in post.body
    assert "**F2 · advice · No test covers expiry**\n\nAdd one." in post.body
    assert "Reviewers: claude (claude-opus-5-5), gemini (gemini-4-argon)" in post.body
    shown = posting.preview(post)
    assert post.digest in shown and "Comment on app/tokens.py line 11:" in shown

    # Only the findings asked for; a finding that is not in the run is refused.
    only = posting.compose(project.root, folder, ["f2"])
    assert only.findings == ("F2",) and only.comments == () and only.digest != post.digest
    with pytest.raises(posting.PostError, match="No finding F9"):
        posting.compose(project.root, folder, ["F9"])


def test_a_pull_request_that_moved_gets_no_line_comments(
    reviewed: tuple[Project, dict[str, str]],
) -> None:
    project, live = reviewed
    live["text"] = DIFF + "+one more line\n"

    post = posting.compose(project.root, store.find_run(project.root, "last"))

    assert post.comments == ()
    assert "changed since run 1 reviewed it" in post.warnings[0]
    assert "**F1 · blocker · A day is too long for a reset token**\n\nShorten" in post.body


def test_posting_needs_approval_and_is_recorded(
    reviewed: tuple[Project, dict[str, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    project, _live = reviewed
    sent: list[tuple[list[str], dict[str, Any]]] = []

    def gh(root: Path, arguments: list[str], payload: dict[str, Any]) -> dict[str, Any]:
        sent.append((arguments, payload))
        return {"html_url": "https://github.com/acme/app/pull/12#pullrequestreview-1"}

    monkeypatch.setattr(posting, "_gh", gh)

    # An agent with nothing to ask the user cannot post.
    monkeypatch.setattr(cli, "_interactive", lambda: False)
    refused = runner.invoke(cli.app, ["post"])
    assert refused.exit_code == cli.EXIT_NOT_APPROVED and sent == []

    # In a terminal the user sees the whole post, and declining sends nothing.
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    monkeypatch.setattr(cli, "_confirm", lambda question: False)
    declined = runner.invoke(cli.app, ["post"])
    assert declined.exit_code == cli.EXIT_NOT_APPROVED and sent == []
    assert "Comment on app/tokens.py line 11:" in declined.output

    monkeypatch.setattr(cli, "_confirm", lambda question: True)
    posted = runner.invoke(cli.app, ["post", "--json"])
    assert posted.exit_code == 0, posted.output
    result = json.loads(posted.output)
    assert result["posted"] and result["url"].endswith("pullrequestreview-1")
    [(arguments, payload)] = sent
    assert "repos/{owner}/{repo}/pulls/12/reviews" in arguments
    # A comment, never an approval or a request for changes.
    assert payload["event"] == "COMMENT" and payload["body"] == result["body"]
    assert payload["comments"] == [
        {
            "path": "app/tokens.py",
            "line": 11,
            "side": "RIGHT",
            "body": result["comments"][0]["body"],
        }
    ]

    folder = store.find_run(project.root, "last")
    [entry] = posting.posts(folder)
    assert entry["approved_via"] == "the terminal" and entry["digest"] == result["digest"]
    assert entry["findings"] == ["F1", "F2"] and entry["comments"] == 1
    # Posting again is allowed, and says it was already done.
    again = posting.compose(project.root, folder)
    assert "was already posted to pull request #12" in again.warnings[0]


def test_markdown_is_printed_without_asking(
    reviewed: tuple[Project, dict[str, str]], project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "_interactive", lambda: False)
    printed = runner.invoke(cli.app, ["post", "--markdown"])
    assert printed.exit_code == 0, printed.output
    assert "### Comitia review: 2 findings" in printed.output
    assert "#### `app/tokens.py` line 11" in printed.output

    # A run on a file has no pull request to post to: it is Markdown, and says why.
    project.run(review)
    plain = runner.invoke(cli.app, ["post"])
    assert plain.exit_code == 0, plain.output
    assert "did not review a pull request" in plain.output
    assert "**F1 · blocker · A day is too long for a reset token**" in plain.output


def test_the_page_posts_only_what_it_showed(
    reviewed: tuple[Project, dict[str, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    project, live = reviewed
    sent: list[dict[str, Any]] = []

    def gh(root: Path, arguments: list[str], payload: dict[str, Any]) -> dict[str, Any]:
        sent.append(payload)
        return {"html_url": "https://github.com/acme/app/pull/12#pullrequestreview-2"}

    monkeypatch.setattr(posting, "_gh", gh)
    viewer = web.Service(project.root, can_approve=False)
    service = web.Service(project.root, can_approve=True)

    shown = service.post_preview("1", {})
    assert shown["pr"] == 12 and shown["findings"] == ["F1", "F2"] and len(shown["comments"]) == 1
    assert "#### `app/tokens.py` line 11" in shown["markdown"]
    # A page that was not started from a terminal can look, not post.
    with pytest.raises(web.ApiError, match="terminal"):
        viewer.post("1", {"digest": shown["digest"]})
    # What goes out is what was shown: a pull request that moved is a different post.
    live["text"] = DIFF + "+one more line\n"
    with pytest.raises(web.ApiError, match="changed since it was shown"):
        service.post("1", {"digest": shown["digest"]})
    assert sent == []

    live["text"] = DIFF
    done = service.post(
        "1",
        {"findings": ["F2"], "digest": service.post_preview("1", {"findings": ["F2"]})["digest"]},
    )
    assert done["url"].endswith("pullrequestreview-2") and "comments" not in sent[0]
    [entry] = service.run("1")["posts"]
    assert entry["findings"] == ["F2"] and entry["approved_via"] == "the page (approval: host)"
