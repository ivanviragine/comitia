"""A diff as material: a Git range in the project, or a pull request.

The diff is written to a file in the project's store, outside the working tree,
and that file is the material. ``check`` names it in the command it prints, so
the run discusses the diff the user saw, not whatever the range means later.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Any

from comitia import store

_TIMEOUT = 60


class DiffError(Exception):
    """The diff could not be produced."""


def _capture(command: list[str], root: Path, what: str) -> str:
    try:
        done = subprocess.run(command, cwd=root, capture_output=True, timeout=_TIMEOUT, check=False)
    except FileNotFoundError:
        raise DiffError(f"{what} needs `{command[0]}`, which is not installed.") from None
    except subprocess.TimeoutExpired:
        raise DiffError(f"{what} took longer than {_TIMEOUT}s.") from None
    if done.returncode != 0:
        reason = done.stderr.decode("utf-8", "replace").strip().splitlines()
        raise DiffError(f"{what} failed: {reason[-1] if reason else 'no reason given'}")
    return done.stdout.decode("utf-8", "replace")


def _folder(root: Path) -> Path:
    return store.project_store(root) / "diffs"


def _save(root: Path, name: str, text: str, what: str, origin: dict[str, Any]) -> Path:
    if not text.strip():
        raise DiffError(f"{what} is empty; there is nothing to review.")
    store.prepare_project_store(root)
    path = _folder(root) / f"{name}.diff"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.with_suffix(".json").write_text(json.dumps(origin), encoding="utf-8")
    return path


def source(root: Path, path: str | Path) -> dict[str, Any] | None:
    """Where a saved diff came from: ``{"pr": 12}`` or ``{"diff": "main...HEAD"}``."""
    saved = Path(path)
    if saved.parent != _folder(root) or saved.suffix != ".diff":
        return None
    try:
        origin = json.loads(saved.with_suffix(".json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        # Saved before origins were recorded: a pull request's diff still says so by name.
        named = re.fullmatch(r"pr-(\d+)", saved.stem)
        return {"pr": int(named[1])} if named else None
    return origin if isinstance(origin, dict) else None


def label(path: str) -> str:
    """A material path as people say it: a saved diff is named by where it came from."""
    saved = Path(path)
    if saved.parent.name == "diffs" and saved.suffix == ".diff":
        pull = re.fullmatch(r"pr-(\d+)", saved.stem)
        if pull:
            return f"PR #{pull[1]}"
        if saved.stem.startswith("diff-"):
            return f"diff {saved.stem[len('diff-') :]}"
    return path


def from_range(root: Path, revisions: str) -> Path:
    """``git diff REVISIONS`` in the project, as a material file."""
    revisions = revisions.strip()
    if not revisions or revisions.startswith("-") or any(c.isspace() for c in revisions):
        raise DiffError("--diff takes one Git range, such as main...HEAD.")
    what = f"The diff {revisions}"
    text = _capture(["git", "diff", "--no-color", "--no-ext-diff", revisions, "--"], root, what)
    # Keeps what makes a range readable (HEAD~1..HEAD); a slash becomes an underscore.
    slug = re.sub(r"[^A-Za-z0-9_.~^@-]+", "_", revisions)[:60].strip("_.") or "range"
    return _save(root, f"diff-{slug}", text, what, {"diff": revisions})


def from_pull_request(root: Path, number: int) -> Path:
    """``gh pr diff NUMBER`` for the project's repository, as a material file."""
    if number <= 0:
        raise DiffError("--pr takes a pull request number.")
    what = f"The diff of pull request {number}"
    return _save(root, f"pr-{number}", fetch_pull_request(root, number), what, {"pr": number})


def fetch_pull_request(root: Path, number: int) -> str:
    """The pull request's diff as it is now."""
    what = f"The diff of pull request {number}"
    return _capture(["gh", "pr", "diff", str(number), "--color", "never"], root, what)


def pull_request_head(root: Path, number: int) -> str | None:
    """Why the working tree is not the pull request's code, or ``None`` when it is."""
    try:
        head = _capture(
            ["gh", "pr", "view", str(number), "--json", "headRefOid", "--jq", ".headRefOid"],
            root,
            "pr",
        ).strip()
        here = _capture(["git", "rev-parse", "HEAD"], root, "git").strip()
    except DiffError:
        return None
    if head and head != here:
        return (
            f"The working tree is not at pull request {number}'s head ({head[:9]}): reviewers "
            f"who read other files will see different code. `gh pr checkout {number}` fixes that."
        )
    return None
