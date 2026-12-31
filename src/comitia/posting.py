"""Sending a run's findings somewhere, once the user approved exactly what goes.

Where findings go is not the recipe's business: it follows from what was
reviewed. A run whose material is a pull request can post a review on it,
with a comment on the line each finding quotes; any run can be written out as
Markdown. Nothing leaves the machine without the user's own approval of the
text shown to them, and every post is recorded in the run.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from crossby.api import company_name

from comitia import control, diffs, records, store
from comitia import findings as fd
from comitia.plan import Plan, terminal_lines
from comitia.recipe import public_name

_TIMEOUT = 60
# A shorter quote matches too many lines to say which one a finding is about.
MIN_QUOTE_CHARS = 8
_HUNK = re.compile(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@")


class PostError(Exception):
    """The findings cannot be composed or sent as asked."""


class StalePullRequestError(PostError):
    """The approved review no longer matches the live pull request."""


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
    closed: tuple[str, ...] = ()

    @property
    def digest(self) -> str:
        """Names this exact content, so what is sent is what was shown."""
        payload = json.dumps(
            [
                self.run,
                self.destination,
                self.findings,
                self.body,
                [vars(item) for item in self.comments],
            ],
            sort_keys=True,
        )
        return store.sha256(payload.encode())[:12]

    @property
    def where(self) -> str:
        if self.destination is None:
            return "Markdown"
        if "repo" in self.destination:
            d = self.destination
            return f"{d['repo']}#{d['pr']} at {d['head']}"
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
    # Git counts LF-delimited lines. Other separators can occur inside source text.
    needle = next(
        (line.lstrip("+-").strip() for line in quote.split("\n") if line.lstrip("+-").strip()),
        "",
    )
    if len(needle) < MIN_QUOTE_CHARS:
        return None
    path: str | None = None
    old = new = 0
    in_hunk = False
    found: dict[str, tuple[str, int, str]] = {}
    for line in diff.split("\n"):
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
    label = " · Provisional" if finding.provisional else ""
    head = f"**{finding.id}{label} · {finding.severity} · {finding.title}**"
    detail = finding.detail.strip()
    return f"{head}\n\n{detail}\n\n_Raised by {_credit(finding)}._" if detail else head


def _reviewers(plan: Plan, ledger: records.Ledger, claims: list[dict[str, Any]]) -> str:
    seats = [f"{seat.id} ({seat.model or seat.tool})" for seat in plan.participants]
    observed = {ledger.reviewer_family(plan, s.id) for s in plan.participants}
    if not seats:
        # Regrouping has no reviewer seats of its own. Credit the pinned source claims.
        seats = sorted({who for claim in claims for who in claim["raised_by"]})
        observed = {name for claim in claims for name in claim.get("families", [])}
    families = ", ".join(company_name(name) for name in sorted(x for x in observed if x))
    return ", ".join(seats) + (f" · {families}" if families else "")


def compose(
    root: Path, folder: store.RunFolder, wanted: list[str] | None = None, *, local: bool = False
) -> Post:
    """What posting this run would send: the review body and its line comments."""

    if not control.finished(folder):
        raise PostError("Expected completed findings")
    try:
        outcome = fd.load(folder)
    except fd.FindingError as exc:
        raise PostError(str(exc)) from None
    plan, _ = records.verify(folder)
    chosen = choose(outcome, wanted)
    target = destination(root, plan)
    if not plan.spec or "findings" not in plan.spec.kinds:
        raise PostError("Expected completed findings")
    if plan.format != "independent" and plan.visibility == "private":
        raise PostError("Cannot post private claims")
    ledger = records.Ledger(folder)
    if plan.source is not None and any(o.grouping for o in plan.spec.outputs.values()):
        parent = store.find_run(root, plan.source)
        records.verify(parent)
        snapshot = records.Ledger(parent).snapshot(plan.source_digest)
    else:
        snapshot = ledger.snapshot()
    claims = {r["id"]: r["value"] for r in snapshot["records"] if r["kind"] == "claims"}
    for f in chosen:
        if not f.matches_claim(claims.get(f.id)):
            raise PostError("Unauthenticated claim")
    if local or plan.destination is None:
        target = None
    elif not target or target["pr"] != plan.destination["pr"]:
        raise PostError("PR destination changed")
    else:
        try:
            diffs.repository_parts(plan.destination["repo"])
        except diffs.DiffError as exc:
            raise StalePullRequestError(str(exc)) from exc
        try:
            if diffs.revision(root, target["pr"], plan.destination["repo"]) != plan.destination:
                raise StalePullRequestError("PR revision changed")
        except diffs.DiffError as exc:
            raise PostError(str(exc)) from exc
    warnings: list[str] = []
    comments: list[Comment] = []
    if target is not None and plan.destination is not None:
        copy = (folder.material / target["copy_name"]).read_bytes().decode("utf-8")
        try:
            current = diffs.fetch_pull_request(root, target["pr"], plan.destination["repo"])
        except diffs.DiffError as exc:
            raise PostError(str(exc)) from None
        if current != copy:
            raise StalePullRequestError("PR diff changed")
        for finding in chosen:
            place = next(
                (hit for quote in finding.quotes if (hit := locate(copy, quote)) is not None),
                None,
            )
            if place is not None:
                comments.append(Comment(finding.id, *place, body=_block(finding)))
    if target:
        warnings.extend(_uncertain(folder, {finding.id for finding in chosen}))
    for earlier in posts(folder):
        warnings.append(
            f"Run {folder.id} was already posted to {earlier.get('where')} on "
            f"{str(earlier.get('at'))[:10]}: {earlier.get('url')}"
        )

    placed = {comment.finding: comment for comment in comments}
    count = len(chosen)
    partial = folder.read_state()["status"] == "partial"
    label = "Assigned reviewers" if partial else "Reviewers"
    coverage = "Partial review. Some contributions or outputs are missing. " if partial else ""
    reviewers = _reviewers(plan, ledger, [claims[f.id] for f in chosen])
    if any(c.get("retry_from") for c in ledger.data["calls"].values()):
        # Bind confirmation to the refreshed review, including a zero-claim recovery.
        attempts = sum(c["attempts"] for c in ledger.data["calls"].values())
        coverage += f"Updated after {attempts} attempts. "
    lines = [
        f"### Comitia review: {count} finding{'s' if count != 1 else ''}",
        "",
        f"Run {folder.id} of `{public_name(plan.recipe)}`. {label}: {reviewers}. "
        f"{coverage}Original participant findings.",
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
        destination=None if local else plan.destination,
        findings=tuple(finding.id for finding in chosen),
        body="\n".join(lines).rstrip() + "\n",
        comments=tuple(comments),
        warnings=tuple(warnings),
        closed=tuple(f.id for f in chosen if f.status != "open"),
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
    return terminal_lines(lines)


# -- sending ---------------------------------------------------------------------


class RefusedError(PostError):
    """The request did not start or the server definitively rejected it."""


def _gh(root: Path, arguments: list[str], payload: dict[str, Any]) -> dict[str, Any]:
    try:
        done = subprocess.run(
            ["gh", *arguments, "--include"],
            cwd=root,
            input=json.dumps(payload).encode(),
            capture_output=True,
            timeout=_TIMEOUT,
            check=False,
        )
    except FileNotFoundError:
        raise RefusedError(
            "Posting to a pull request needs `gh`, which is not installed."
        ) from None
    except PermissionError:
        raise RefusedError(
            "Cannot start `gh`. Check execution permissions before retrying."
        ) from None
    except subprocess.TimeoutExpired:
        raise PostError(f"GitHub did not answer within {_TIMEOUT}s; check delivery.") from None
    # Only trust the HTTP status line emitted by gh --include. Error text can
    # quote arbitrary status codes, including ones from an unrelated request.
    headers, _, body = done.stdout.replace(b"\r\n", b"\n").partition(b"\n\n")
    match = re.match(rb"HTTP/[0-9.]+ (\d{3})\b", headers)
    status = int(match[1]) if match else None
    if status in {400, 401, 403, 404, 405, 409, 410, 413, 415, 422, 429}:
        raise RefusedError(
            f"GitHub refused this review (HTTP {status}). "
            "Correct the issue and approve a new attempt."
        )
    if done.returncode or status is None or not 200 <= status < 300:
        raise PostError("Delivery uncertain. Check the pull request before taking further action.")
    try:
        answer = json.loads(body)
    except ValueError:
        raise PostError("GitHub's answer could not be read. Check the pull request.") from None
    if not isinstance(answer, dict) or not answer.get("html_url"):
        raise PostError("Missing review URL. Check the pull request.")
    return answer


def _receipts(folder: store.RunFolder) -> dict[str, str]:
    return {
        item["digest"]: item["url"]
        for item in posts(folder)
        if isinstance(item.get("digest"), str) and isinstance(item.get("url"), str) and item["url"]
    }


def _reconcile(folder: store.RunFolder, ledger: records.Ledger) -> None:
    """Repair the journal after an interruption following a durable receipt."""
    receipts = _receipts(folder)
    changed = False
    for digest, entry in ledger.data.get("delivery", {}).items():
        if entry["state"] == "sending" and digest in receipts:
            entry.update(state="posted", url=receipts[digest])
            changed = True
    if changed:
        ledger.save()


def _uncertain(folder: store.RunFolder, selected: set[str]) -> list[str]:
    notices = []
    receipts = _receipts(folder)
    for digest, entry in records.Ledger(folder).data.get("delivery", {}).items():
        if entry["state"] != "sending" or digest in receipts:
            continue
        # An older journal has no selection, so any selection could overlap.
        if entry.get("findings") and selected.isdisjoint(entry["findings"]):
            continue
        token = entry.get("attempt", digest)
        notices.append(
            f"Already attempted delivery of {digest}. Check the PR for these findings. "
            f"Only if absent, record this with comitia post {folder.id} --mark-undelivered {token}."
        )
    return notices


def mark_undelivered(folder: store.RunFolder, token: str, *, approved_via: str) -> None:
    """Record manual verification, without submitting a review."""
    with records.lease(folder):
        ledger = records.Ledger(folder)
        _reconcile(folder, ledger)
        for digest, entry in ledger.data.get("delivery", {}).items():
            if entry.get("attempt", digest) != token or entry["state"] != "sending":
                continue
            if not approved_via or any(p.get("digest") == digest for p in posts(folder)):
                raise PostError("Cannot clear a recorded delivery or bypass approval.")
            entry.update(
                state="failed",
                verified_by=approved_via,
                verified_at=store.now(),
                reason="Confirmed absent on the pull request",
            )
            ledger.save()
            return
        raise PostError("No such uncertain delivery. Check the latest preview.")


def send(root: Path, folder: store.RunFolder, post: Post, *, approved_via: str) -> str:
    """Post the review as a comment (never an approval or a request for changes)."""
    if post.destination is None:
        raise PostError(f"Run {post.run} did not review a pull request; there is nowhere to post.")
    with records.lease(folder):
        actual = compose(root, folder, list(post.findings))
        if (
            not approved_via
            or post.digest != actual.digest
            or post.run != folder.id
            or actual.closed
            or post.closed
        ):
            raise PostError("Post changed or not approved")
        journal = records.Ledger(folder)
        _reconcile(folder, journal)
        if post.digest in _receipts(folder):
            raise PostError("Already attempted. The delivery is recorded.")
        if notices := _uncertain(folder, set(post.findings)):
            raise PostError(" ".join(notices))
        pending = journal.data.setdefault("delivery", {})
        previous = pending.get(post.digest)
        if previous and previous["state"] != "failed":
            raise PostError("Already attempted. Verify delivery before retrying.")
        pending[post.digest] = {
            "state": "sending",
            "attempt": secrets.token_hex(8),
            "findings": list(post.findings),
            "approved_via": approved_via,
            "at": store.now(),
        }
        if previous:
            pending[post.digest]["refusals"] = [*previous.pop("refusals", []), previous]
        journal.save()
        try:
            url = _deliver(root, folder, actual, approved_via)
        except RefusedError as exc:
            pending[post.digest].update(state="failed", reason=str(exc))
            journal.save()
            raise
        pending[post.digest].update(state="posted", url=url)
        journal.save()
        return url


def _deliver(root: Path, folder: store.RunFolder, post: Post, approved_via: str) -> str:
    assert post.destination
    number = post.destination["pr"]
    payload: dict[str, Any] = {"event": "COMMENT", "body": post.body}
    host, repo = diffs.repository_parts(post.destination["repo"])
    payload["commit_id"] = post.destination["head"]
    if post.comments:
        payload["comments"] = [
            {"path": c.path, "line": c.line, "side": c.side, "body": c.body} for c in post.comments
        ]
    answer = _gh(
        root,
        [
            "api",
            "--hostname",
            host,
            "--method",
            "POST",
            f"repos/{repo}/pulls/{number}/reviews",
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
    line = json.dumps(entry).encode("utf-8") + b"\n"
    with (folder.path / "posts.jsonl").open("a+b") as out:
        if out.tell():
            out.seek(-1, 2)
            if out.read(1) != b"\n":
                line = b"\n" + line
        out.write(line)
        out.flush()
        os.fsync(out.fileno())
    if os.name != "nt":
        parent = os.open(folder.path, os.O_RDONLY)
        try:
            os.fsync(parent)
        finally:
            os.close(parent)
    return url


def posts(folder: store.RunFolder) -> list[dict[str, Any]]:
    """Every time this run's findings were posted."""
    path = folder.path / "posts.jsonl"
    if not path.is_file():
        return []
    found = []
    for line in path.read_bytes().splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            found.append(entry)
    return found
