"""Posting a run's findings: what is sent is what was shown, and only with approval."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from conftest import Project
from typer.testing import CliRunner

from comitia import cli, diffs, posting, store, web
from comitia import commands as cmd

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
    return {"findings": [], "disagreements": []}  # the synthesizer adds nothing: both stand alone


@pytest.fixture
def reviewed(
    project: Project, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> tuple[Project, dict[str, str]]:
    """A finished run on pull request 12, and the pull request's diff as GitHub has it now."""
    live = {"text": getattr(request, "param", DIFF)}

    def capture(command: list[str], root: Any, what: str) -> str:
        return live["text"] if command[:3] == ["gh", "pr", "diff"] else "abc123"

    monkeypatch.setattr(diffs, "_capture", capture)
    monkeypatch.setattr(
        diffs, "revision", lambda *a: {"pr": 12, "repo": "github.com/acme/app", "head": "a" * 40}
    )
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


@pytest.mark.parametrize("separator", ["\r", "\f", "\x85", "\u2028", "\u2029"])
def test_git_line_numbers_ignore_embedded_separators(separator):
    line = f"token{separator} = secrets.token_hex(16)"
    diff = DIFF.replace("token = secrets.token_hex(16)", line)
    assert posting.locate(diff, line) == ("app/tokens.py", 10, "RIGHT")
    assert posting.locate(diff, "store.save(token, ttl=3600)") == ("app/tokens.py", 11, "LEFT")
    assert posting.locate(diff, "store.save(token, ttl=86400)") == ("app/tokens.py", 11, "RIGHT")


def test_the_post_is_composed_from_the_run_and_shown_whole(
    reviewed: tuple[Project, dict[str, str]],
) -> None:
    project, _live = reviewed
    folder = store.find_run(project.root, "last")

    post = posting.compose(project.root, folder)

    assert (
        post.destination == {"pr": 12, "repo": "github.com/acme/app", "head": "a" * 40}
        and "acme/app#12" in post.where
    )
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
    assert "Reviewers: claude (claude-opus-5-5), gemini (gemini-helium)" in post.body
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
    folder = store.find_run(project.root, 1)
    with pytest.raises(posting.PostError, match="diff changed"):
        posting.compose(project.root, folder)
    post = posting.compose(project.root, folder, local=True)
    assert "**F1 · blocker · A day is too long for a reset token**\n\nShorten" in post.body


@pytest.mark.parametrize("as_json", [False, True])
def test_mismatched_confirmation_is_refused_with_fresh_preview(reviewed, monkeypatch, as_json):
    monkeypatch.setattr(cli, "_approve", lambda *a, **kw: pytest.fail("unexpected approval"))
    monkeypatch.setattr(posting, "send", lambda *a, **kw: pytest.fail("unexpected delivery"))
    preview = runner.invoke(cmd.app, ["post", "--json"])
    assert preview.exit_code == 0
    stale = json.loads(preview.stdout)["digest"]
    args = ["post", "--finding", "F2"]
    fresh = json.loads(runner.invoke(cmd.app, [*args, "--json"]).stdout)["digest"]
    assert stale != fresh
    if as_json:
        args.append("--json")
    result = runner.invoke(cmd.app, [*args, "--confirm", stale])
    assert result.exit_code == cli.EXIT_NOT_APPROVED
    if as_json:
        data = json.loads(result.stdout)
        assert not data["posted"] and data["digest"] == fresh
        assert "Nothing was posted" in data["error"]
    else:
        assert "Nothing was posted" in result.output and f"--confirm {fresh}" in result.output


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
    preview = json.loads(runner.invoke(cmd.app, ["post", "--json"]).output)
    assert not preview["posted"] and not sent
    confirm = ["post", "--confirm", preview["digest"]]
    refused = runner.invoke(cmd.app, confirm)
    assert refused.exit_code == cli.EXIT_NOT_APPROVED and sent == []

    # In a terminal the user sees the whole post, and declining sends nothing.
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    monkeypatch.setattr(cli, "_confirm", lambda question: False)
    declined = runner.invoke(cmd.app, confirm)
    assert declined.exit_code == cli.EXIT_NOT_APPROVED and sent == []
    assert "Comment on app/tokens.py line 11:" in declined.output

    monkeypatch.setattr(cli, "_confirm", lambda question: True)
    monkeypatch.setattr(cli, "_prompt_stderr", lambda: True)
    posted = runner.invoke(cmd.app, [*confirm, "--json"])
    assert posted.exit_code == 0, posted.output
    assert "Comment on app/tokens.py line 11:" in posted.stderr
    result = json.loads(posted.stdout)
    assert result["posted"] and result["url"].endswith("pullrequestreview-1")
    [(arguments, payload)] = sent
    assert "repos/acme/app/pulls/12/reviews" in arguments
    assert arguments[arguments.index("--hostname") + 1] == "github.com"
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
    # Previewing again shows the previous delivery.
    again = posting.compose(project.root, folder)
    assert "was already posted to github.com/acme/app#12" in again.warnings[0]


def test_markdown_is_printed_without_asking(
    reviewed: tuple[Project, dict[str, str]], project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "_interactive", lambda: False)
    printed = runner.invoke(cmd.app, ["post", "--markdown"])
    assert printed.exit_code == 0, printed.output
    assert "### Comitia review: 2 findings" in printed.output
    assert "Shorten the lifetime" in printed.output

    # A run on a file has no pull request to post to: it is Markdown, and says why.
    project.run(review)
    plain = runner.invoke(cmd.app, ["post"])
    assert plain.exit_code == 0, plain.output
    assert "did not review a pull request" in plain.output
    assert "**F1 · blocker · A day is too long for a reset token**" in plain.output


@pytest.mark.parametrize("failure,status", [(posting.RefusedError, 422), (posting.PostError, 502)])
def test_page_distinguishes_refusal_from_uncertain_delivery(reviewed, monkeypatch, failure, status):
    project, _ = reviewed
    service = web.Service(project.root, can_approve=True)
    shown = service.post_preview("1", {})

    def reject(*args):
        raise failure("Review delivery failed")

    monkeypatch.setattr(posting, "_gh", reject)
    with pytest.raises(web.ApiError) as error:
        service.post("1", {"digest": shown["digest"]})
    assert error.value.status == status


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
    with pytest.raises(web.ApiError, match="changed"):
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


def test_post_preview_escapes_terminal_controls_without_changing_the_body():
    body = "look\x1b[2Jhere\u202e"
    post = posting.Post(1, {"pr": 12}, (), body)
    assert r"look\x1b[2Jhere\u202e" in posting.preview(post)
    assert post.body == body


@pytest.mark.parametrize(
    "reviewed",
    [DIFF.replace("\n", "\r\n"), DIFF.replace("ttl=86400)\n", "ttl=86400)\r\n")],
    indirect=True,
)
def test_post_preview_preserves_crlf(reviewed):
    project, live = reviewed
    folder = store.find_run(project.root, 1)
    post = posting.compose(project.root, folder)
    assert [(c.path, c.line, c.side) for c in post.comments] == [("app/tokens.py", 11, "RIGHT")]
    live["text"] = DIFF
    with pytest.raises(posting.PostError, match="diff changed"):
        posting.compose(project.root, folder)


@pytest.mark.parametrize("refusal", [401, 403, 422, 429, "missing", "denied"])
def test_retry_after_definite_refusal(reviewed, monkeypatch, refusal):
    from subprocess import CompletedProcess

    from comitia import records

    project, _ = reviewed
    folder = store.find_run(project.root, 1)
    preview = posting.compose(project.root, folder)
    requests = []

    def gh(args, **kwargs):
        assert "--include" in args
        requests.append(kwargs["input"])
        if len(requests) == 1:
            if refusal == "missing":
                raise FileNotFoundError
            if refusal == "denied":
                raise PermissionError
            return CompletedProcess(args, 1, f"HTTP/2.0 {refusal} Refused\n\n{{}}".encode(), b"")
        return CompletedProcess(
            args,
            0,
            b'HTTP/2.0 201 Created\r\nContent-Type: application/json\r\n\r\n{"html_url":"review"}',
            b"",
        )

    monkeypatch.setattr(posting.subprocess, "run", gh)
    with pytest.raises(posting.PostError, match=r"refused|not installed|execution permissions"):
        posting.send(project.root, folder, preview, approved_via="first")
    assert records.Ledger(folder).data["delivery"][preview.digest]["state"] == "failed"
    with pytest.raises(posting.PostError, match="approved"):
        posting.send(project.root, folder, preview, approved_via="")
    assert posting.send(project.root, folder, preview, approved_via="second") == "review"
    with pytest.raises(posting.PostError, match="attempted"):
        posting.send(project.root, folder, preview, approved_via="third")
    entry = records.Ledger(folder).data["delivery"][preview.digest]
    assert entry["state"] == "posted" and entry["refusals"][0]["approved_via"] == "first"
    assert len(requests) == 2 and requests[0] == requests[1] and len(posting.posts(folder)) == 1


@pytest.mark.parametrize(
    "response",
    [
        b"HTTP/2.0 500 Error\n\n{}",
        b"HTTP/2.0 408 Timeout\n\n{}",
        b"HTTP/2.0 201 Created\n\ninvalid",
        b"HTTP/2.0 201 Created\n\n{}",
        b"",
        None,
    ],
)
def test_ambiguous_submission_cannot_be_retried(reviewed, monkeypatch, response):
    import subprocess

    project, _ = reviewed
    folder = store.find_run(project.root, 1)
    preview = posting.compose(project.root, folder)

    def gh(args, **kwargs):
        if response is None:
            raise subprocess.TimeoutExpired(args, 60)
        return subprocess.CompletedProcess(
            args, 0 if b"201" in response else 1, response, b"error (HTTP 403)"
        )

    monkeypatch.setattr(posting.subprocess, "run", gh)
    with pytest.raises(posting.PostError):
        posting.send(project.root, folder, preview, approved_via="first")
    with pytest.raises(posting.PostError, match="attempted"):
        posting.send(project.root, folder, preview, approved_via="second")


def test_browser_preview_expires_on_dismissal(reviewed, monkeypatch):
    from comitia import findings

    project, _ = reviewed
    page = web.Service(project.root, can_approve=True)
    folder = store.find_run(project.root, 1)
    monkeypatch.setattr(posting, "_gh", lambda *a: pytest.fail("no external delivery"))
    payload = {"findings": ["F2"]}
    post = posting.compose(project.root, folder, payload["findings"])
    payload["digest"] = page.post_preview("1", payload)["digest"]
    findings.dismiss(folder, "F2", "withdrawn")
    with pytest.raises(web.ApiError, match="selection changed") as exc:
        page.post("1", payload)
    assert exc.value.status == 409
    with pytest.raises(posting.PostError, match="changed"):
        posting.send(project.root, folder, post, approved_via="user")
    assert page.post_preview("1", {})["findings"] == ["F1"]
    refreshed = posting.compose(project.root, folder, ["F2"])
    with pytest.raises(posting.PostError, match="changed"):
        posting.send(project.root, folder, refreshed, approved_via="user")


def test_journal_recovers_success_from_receipt_without_reposting(reviewed, monkeypatch):
    from comitia import records

    project, _ = reviewed
    folder = store.find_run(project.root, 1)
    preview = posting.compose(project.root, folder, ["F1"])
    sent = []

    def fake(*args):
        sent.append(1)
        return {"html_url": "https://example.invalid/review"}

    monkeypatch.setattr(posting, "_gh", fake)
    (folder.path / "posts.jsonl").write_bytes(b'{"url":"\xc3')
    deliver = posting._deliver

    def interrupt(*args):
        deliver(*args)
        raise InterruptedError()

    monkeypatch.setattr(posting, "_deliver", interrupt)
    with pytest.raises(InterruptedError):
        posting.send(project.root, folder, preview, approved_via="user")
    assert records.Ledger(folder).data["delivery"][preview.digest]["state"] == "sending"
    again = posting.compose(project.root, folder)
    assert not any("mark-undelivered" in w for w in again.warnings)
    with pytest.raises(posting.PostError, match="recorded"):
        posting.send(project.root, folder, preview, approved_via="user")
    entry = records.Ledger(folder).data["delivery"][preview.digest]
    assert entry["state"] == "posted" and entry["url"] == "https://example.invalid/review"
    assert sent == [1]


def test_dismiss_batch_revalidates_all_findings_under_one_lease(reviewed):
    from comitia import findings, records

    project, _ = reviewed
    folder = store.find_run(project.root, 1)
    pairs = [("F1", "one"), ("F2", "two")]
    with records.lease(folder), pytest.raises(store.StoreError, match="already owned"):
        findings.dismiss_many(folder, pairs)
    assert not folder.author.exists()
    findings.dismiss(folder, "F2", "withdrawn")
    with pytest.raises(findings.FindingError, match="dismissed"):
        findings.dismiss_many(folder, pairs)
    assert findings.load(folder).get("F1").status == "open"


def test_dismiss_batch_is_a_single_recoverable_record(reviewed):
    from comitia import findings

    project, _ = reviewed
    folder = store.find_run(project.root, 1)
    with pytest.raises(findings.FindingError, match="distinct"):
        findings.dismiss_many(folder, [("F1", "one"), (" f1 ", "two")])
    assert not folder.author.exists()
    saved = findings.dismiss_many(folder, [("F1", "one"), ("F2", "two")])
    assert [item.dismissal.note for item in saved] == ["one", "two"]
    raw = folder.author.read_bytes()
    assert len(raw.splitlines()) == 1
    folder.author.write_bytes(raw[:-4])
    assert [item.status for item in findings.load(folder).findings] == ["open", "open"]


@pytest.mark.parametrize("name", ["/private/path/recipes/check.yml", r"C:\private\path\check.yaml"])
def test_post_omits_recipe_directories_from_older_plans(reviewed, monkeypatch, name):
    from comitia import records

    project, _ = reviewed
    folder = store.find_run(project.root, 1)
    plan, inputs = records.verify(folder)
    monkeypatch.setattr(
        records, "verify", lambda _: (plan.model_copy(update={"recipe": name}), inputs)
    )
    body = posting.compose(project.root, folder).body
    assert "of `check`" in body and "private" not in body


def test_browser_reports_run_contention_before_delivery(reviewed, monkeypatch):
    from comitia import records

    project, _ = reviewed
    folder = store.find_run(project.root, 1)
    page = web.Service(project.root, can_approve=True)
    monkeypatch.setattr(posting, "_gh", lambda *_: pytest.fail("unexpected delivery"))
    preview = page.post_preview("1", {})
    with records.lease(folder), pytest.raises(web.ApiError, match="busy") as exc:
        page.post("1", {"digest": preview["digest"]})
    assert exc.value.status == 409
    assert not records.Ledger(folder).data.get("delivery")

    next(folder.material.iterdir()).unlink()
    with pytest.raises(web.ApiError, match="captured material") as exc:
        page.post_preview("1", {})
    assert exc.value.status == 409


def test_partial_post_distinguishes_assignments_from_completed_reviews(project):
    from test_claims import CLAIM
    from test_runner import ByRole, Responses

    from comitia import engine
    from comitia import runner as execution

    folder = engine.prepare(project.root, *project.plan())
    script = ByRole(claude=Responses(CLAIM), gemini=Responses("bad", "bad", "bad"))
    assert execution.execute(folder, ask=script)["status"] == "partial"
    post = posting.compose(project.root, folder, local=True)
    assert "Partial review" in post.body
    assert "Assigned reviewers:" in post.body
    assert "Each reviewed" not in post.body
    assert post.findings == ("F1",)


def test_annotation_exports_hold_one_lock_from_snapshot_through_html(reviewed, monkeypatch):
    from comitia import inspection, locking
    from comitia import runner as execution

    project, _ = reviewed
    folder = store.find_run(project.root, "1")
    checked = []

    def guard(function):
        def guarded(*args, **kwargs):
            with (
                pytest.raises(locking.BusyError),
                locking.exclusive(folder.path / ".export", wait=False),
            ):
                pytest.fail("concurrent export allowed")
            checked.append(function.__name__)
            return function(*args, **kwargs)

        return guarded

    monkeypatch.setattr(execution, "report_with_plan", guard(execution.report_with_plan))
    monkeypatch.setattr(inspection, "source_html", guard(inspection.source_html))
    page = web.Service(project.root, can_approve=True)
    page.note("1", "F1", {"text": "Rechecked"})
    assert checked == ["report_with_plan", "source_html"]
