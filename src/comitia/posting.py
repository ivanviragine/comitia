"""Sending a run's findings somewhere, once the user approved exactly what goes.

Where findings go is not the recipe's business: it follows from what was
reviewed. A run whose material is a pull request can post a review on it,
with a comment on the line each finding quotes; any run can be written out as
Markdown. Nothing leaves the machine without the user's own approval of the
text shown to them, and every post is recorded in the run.
"""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from crossby.api import company_name

from comitia import diffs, store
from comitia import findings as fd
from comitia.plan import Plan

_TIMEOUT = 60
# A shorter quote matches too many lines to say which one a finding is about.
MIN_QUOTE_CHARS = 8
_HUNK = re.compile(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@")


class PostError(Exception):
    """The findings cannot be composed or sent as asked."""


@dataclass(frozen=True)
class Comment:
    """One finding, placed on the line of the diff it quotes."""

    finding: str
    path: str
    line: int
    # "RIGHT": a line of the new file; "LEFT": a removed line.
    side: str
    body: str


@dataclass(frozen=True)
class Post:
    """Exactly what would be sent, and where."""

    run: int
    # ``{"pr": 12}`` for a pull request review, ``None`` for Markdown only.
    destination: dict[str, Any] | None
    findings: tuple[str, ...]
    body: str
    comments: tuple[Comment, ...] = ()
    warnings: tuple[str, ...] = field(default_factory=tuple)

    @property
    def digest(self) -> str:
        """Names this exact content, so what is sent is what was shown."""
        payload = json.dumps(
            [self.run, self.destination, self.body, [vars(item) for item in self.comments]],
            sort_keys=True,
        )
        return store.sha256(payload.encode())[:12]

    @property
    def where(self) -> str:
        if self.destination is None:
            return "Markdown"
        return f"pull request #{self.destination['pr']}"


# -- what to send ----------------------------------------------------------------


def destination(root: Path, plan: Plan) -> dict[str, Any] | None:
    """Where this run's findings belong: the pull request it reviewed, if it reviewed one."""
    pulls = []
    for item in plan.material:
        origin = diffs.source(root, item.path)
        if origin and "pr" in origin:
            pulls.append({"pr": int(origin["pr"]), "copy_name": item.copy_name})
    return pulls[0] if len(pulls) == 1 else None


def choose(outcome: fd.Outcome, wanted: list[str] | None) -> list[fd.Finding]:
    """The findings to send: the ones named, or every open one."""
    if not wanted:
        chosen = [finding for finding in outcome.findings if finding.status == "open"]
        if not chosen:
            raise PostError(f"Run {outcome.run} has no open finding to post.")
        return chosen
    seen: dict[str, fd.Finding] = {}
    for name in wanted:
        try:
            finding = outcome.get(name)
        except fd.FindingError as exc:
            raise PostError(str(exc)) from None
        seen[finding.id] = finding
    return sorted(seen.values(), key=lambda finding: finding.number)


def locate(diff: str, quote: str) -> tuple[str, int, str] | None:
    """The file, line and side of the diff line a quote points at, if exactly one kind fits.

    An added line wins over an unchanged one, and that over a removed one:
    a review is about what the change brings.
    """
    needle = next(
        (line.lstrip("+-").strip() for line in quote.splitlines() if line.lstrip("+-").strip()),
        "",
    )
    if len(needle) < MIN_QUOTE_CHARS:
        return None
    path: str | None = None
    old = new = 0
    in_hunk = False
    found: dict[str, tuple[str, int, str]] = {}
    for line in diff.splitlines():
        if line.startswith("diff --git "):
            path, in_hunk = None, False
        elif line.startswith("+++ ") and not in_hunk:
            target = line[4:].strip()
            path = None if target == "/dev/null" else target.removeprefix("b/")
        elif (hunk := _HUNK.match(line)) is not None:
            old, new, in_hunk = int(hunk[1]), int(hunk[2]), True
        elif in_hunk and path is not None and line[:1] in {"+", "-", " "}:
            kind, text = line[0], line[1:]
            if needle in text:
                place = (path, old, "LEFT") if kind == "-" else (path, new, "RIGHT")
                found.setdefault(kind, place)
            if kind != "-":
                new += 1
            if kind != "+":
                old += 1
    return found.get("+") or found.get(" ") or found.get("-")


def _credit(finding: fd.Finding) -> str:
    return ", ".join(finding.raised_by) or "a reviewer"


def _block(finding: fd.Finding) -> str:
    head = f"**{finding.id} · {finding.severity} · {finding.title}**"
    detail = finding.detail.strip()
    return f"{head}\n\n{detail}\n\n_Raised by {_credit(finding)}._" if detail else head


def _reviewers(plan: Plan) -> str:
    seats = [f"{seat.id} ({seat.model or seat.tool})" for seat in plan.participants]
    families = ", ".join(
        company_name(name) for name in sorted({s.family for s in plan.participants if s.family})
    )
    return ", ".join(seats) + (f" · {families}" if families else "")


def compose(root: Path, folder: store.RunFolder, wanted: list[str] | None = None) -> Post:
    """What posting this run would send: the review body and its line comments."""
    try:
        outcome = fd.load(folder)
    except fd.FindingError as exc:
        raise PostError(str(exc)) from None
    plan = Plan.model_validate(store.read_json(folder.plan))
    chosen = choose(outcome, wanted)
    target = destination(root, plan)
    warnings: list[str] = []
    comments: list[Comment] = []
    if target is not None:
        copy = (folder.material / target["copy_name"]).read_text(encoding="utf-8")
        try:
            current = diffs.fetch_pull_request(root, target["pr"])
        except diffs.DiffError as exc:
            raise PostError(str(exc)) from None
        if current != copy:
            warnings.append(
                f"Pull request #{target['pr']} changed since run {folder.id} reviewed it, so "
                "findings are not placed on lines; they all go in the review body."
            )
        else:
            for finding in chosen:
                place = next(
                    (hit for quote in finding.quotes if (hit := locate(copy, quote)) is not None),
                    None,
                )
                if place is not None:
                    comments.append(Comment(finding.id, *place, body=_block(finding)))
    for earlier in posts(folder):
        warnings.append(
            f"Run {folder.id} was already posted to {earlier.get('where')} on "
            f"{str(earlier.get('at'))[:10]}: {earlier.get('url')}"
        )

    placed = {comment.finding: comment for comment in comments}
    count = len(chosen)
    if any(f.who == "the report writer" and f.phase == "report" for f in outcome.failures):
        merged = "The report writer failed; findings are listed unmerged."
    elif any(e.data.get("participant") == plan.writer.id for e in store.read_events(folder.events)):
        merged = "A report writer merged what they said."
    else:
        merged = "No new findings to merge, so no report writer ran."
    lines = [
        f"### Comitia review: {count} finding{'s' if count != 1 else ''}",
        "",
        f"Run {folder.id} of `{plan.recipe}`. Reviewers: {_reviewers(plan)}. Each reviewed "
        f"the change on its own. {merged}",
        "",
    ]
    for finding in chosen:
        comment = placed.get(finding.id)
        if comment is not None:
            lines.append(
                f"**{finding.id} · {finding.severity} · {finding.title}**: "
                f"see the comment on `{comment.path}` line {comment.line}."
            )
        else:
            lines.append(_block(finding))
        lines.append("")
    return Post(
        run=folder.id,
        destination={"pr": target["pr"]} if target is not None else None,
        findings=tuple(finding.id for finding in chosen),
        body="\n".join(lines).rstrip() + "\n",
        comments=tuple(comments),
        warnings=tuple(warnings),
    )


def markdown(post: Post) -> str:
    """The post as one Markdown document, line comments included."""
    parts = [post.body.rstrip()]
    for comment in post.comments:
        parts.append(f"#### `{comment.path}` line {comment.line}\n\n{comment.body}")
    return "\n\n".join(parts) + "\n"


def preview(post: Post) -> str:
    """The post as the user reads it before approving."""
    lines = [f"To: {post.where} · run {post.run} · {len(post.findings)} findings · {post.digest}"]
    lines += [f"! {warning}" for warning in post.warnings]
    lines += ["", "Review body:", ""]
    lines += [f"  {line}" if line else "" for line in post.body.rstrip().splitlines()]
    for comment in post.comments:
        side = "" if comment.side == "RIGHT" else " (removed line)"
        lines += ["", f"Comment on {comment.path} line {comment.line}{side}:", ""]
        lines += [f"  {line}" if line else "" for line in comment.body.splitlines()]
    return "\n".join(lines)


# -- sending ---------------------------------------------------------------------


def _gh(root: Path, arguments: list[str], payload: dict[str, Any]) -> dict[str, Any]:
    try:
        done = subprocess.run(
            ["gh", *arguments],
            cwd=root,
            input=json.dumps(payload).encode(),
            capture_output=True,
            timeout=_TIMEOUT,
            check=False,
        )
    except FileNotFoundError:
        raise PostError("Posting to a pull request needs `gh`, which is not installed.") from None
    except subprocess.TimeoutExpired:
        raise PostError(f"GitHub did not answer within {_TIMEOUT}s; nothing was posted.") from None
    if done.returncode != 0:
        reason = (done.stderr or done.stdout).decode("utf-8", "replace").strip().splitlines()
        raise PostError(f"GitHub refused the review: {reason[-1] if reason else 'no reason given'}")
    try:
        answer = json.loads(done.stdout.decode("utf-8", "replace"))
    except ValueError:
        raise PostError("GitHub's answer could not be read; check the pull request.") from None
    return answer if isinstance(answer, dict) else {}


def send(root: Path, folder: store.RunFolder, post: Post, *, approved_via: str) -> str:
    """Post the review as a comment (never an approval or a request for changes)."""
    if post.destination is None:
        raise PostError(f"Run {post.run} did not review a pull request; there is nowhere to post.")
    number = post.destination["pr"]
    payload: dict[str, Any] = {"event": "COMMENT", "body": post.body}
    if post.comments:
        payload["comments"] = [
            {"path": c.path, "line": c.line, "side": c.side, "body": c.body} for c in post.comments
        ]
    answer = _gh(
        root,
        [
            "api",
            "--method",
            "POST",
            f"repos/{{owner}}/{{repo}}/pulls/{number}/reviews",
            "--input",
            "-",
        ],
        payload,
    )
    url = str(answer.get("html_url") or "")
    entry = {
        "at": store.now(),
        "where": post.where,
        "url": url,
        "findings": list(post.findings),
        "comments": len(post.comments),
        "digest": post.digest,
        "approved_via": approved_via,
    }
    with (folder.path / "posts.jsonl").open("a", encoding="utf-8") as out:
        out.write(json.dumps(entry) + "\n")
    return url


def posts(folder: store.RunFolder) -> list[dict[str, Any]]:
    """Every time this run's findings were posted."""
    path = folder.path / "posts.jsonl"
    if not path.is_file():
        return []
    found = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            found.append(entry)
    return found
