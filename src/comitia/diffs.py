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
from urllib.parse import urlsplit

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
    # Plans canonicalize material paths, including a symlinked COMITIA_HOME.
    return (store.project_store(root) / "diffs").resolve()


def _snapshot_key(origin: dict[str, Any], content: bytes) -> str:
    return store.sha256(json.dumps(origin, sort_keys=True).encode() + b"\0" + content)


def _save(root: Path, name: str, text: str, what: str, origin: dict[str, Any]) -> Path:
    if not text.strip():
        raise DiffError(f"{what} is empty; there is nothing to review.")
    store.prepare_project_store(root)
    content = text.encode("utf-8")
    key = _snapshot_key(origin, content)
    path = _folder(root) / key / f"{name}.diff"
    path.parent.mkdir(parents=True, exist_ok=True)
    # Repeated previews of identical content leave existing snapshots alone.
    if not path.exists():
        import tempfile

        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
            tmp.write(content)
        Path(tmp.name).replace(path)
    store.write_json(path.with_suffix(".json"), origin)
    return path


def source(root: Path, path: str | Path) -> dict[str, Any] | None:
    """Return the original Git range or the captured repository and PR number."""
    # _read_material records project-local snapshots relative to the resolved root.
    saved = root.resolve() / path
    folder = _folder(root)
    snapshot = saved.parent.parent == folder and re.fullmatch("[a-f0-9]{64}", saved.parent.name)
    if (saved.parent != folder and not snapshot) or saved.suffix != ".diff":
        return None
    try:
        origin = json.loads(saved.with_suffix(".json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        origin = None
    named = re.fullmatch(r"pr-(\d+)", saved.stem)
    if named and (not isinstance(origin, dict) or origin.get("pr") != int(named[1])):
        # Keep old PR files identifiable. A new plan must verify the repository.
        return {"pr": int(named[1])}
    return origin if isinstance(origin, dict) else None


def label(path: str) -> str:
    """A material path as people say it: a saved diff is named by where it came from."""
    saved = Path(path)
    if (
        saved.parent.name == "diffs"
        or (saved.parent.parent.name == "diffs" and re.fullmatch("[a-f0-9]{64}", saved.parent.name))
    ) and saved.suffix == ".diff":
        pull = re.fullmatch(r"pr-(\d+)", saved.stem)
        if pull:
            return f"PR #{pull[1]}"
        if saved.stem.startswith("diff-"):
            return f"diff {saved.stem[len('diff-') :]}"
    if saved.parent.parent.name == "earlier" and re.fullmatch("[a-f0-9]{64}", saved.parent.name):
        return saved.stem.replace("run-", "run ")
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


def from_pull_request(root: Path, number: int, repository: str | None = None) -> Path:
    """``gh pr diff NUMBER`` for the project's repository, as a material file."""
    if number <= 0:
        raise DiffError("--pr takes a pull request number.")
    what = f"The diff of pull request {number}"
    # Resolve the default repository just once. Identical patches and numbers
    # in two repositories must still produce different capture paths.
    repo = revision(root, number, repository)["repo"]
    return _save(
        root,
        f"pr-{number}",
        fetch_pull_request(root, number, repo),
        what,
        {"pr": number, "repo": repo},
    )


def captured_revision(root: Path, path: str, origin: dict[str, Any], text: str) -> dict[str, Any]:
    """Recheck a snapshot against its own repository even if gh switched projects."""
    repo, number = origin.get("repo"), origin.get("pr")
    if (
        not isinstance(repo, str)
        or type(number) is not int
        or number <= 0
        or Path(path).parent.name != _snapshot_key(origin, text.encode())
    ):
        raise DiffError("Cannot verify captured PR repository. Capture the PR again.")
    current = revision(root, number, repo)
    if current["repo"] != repo or current["pr"] != number:
        raise DiffError("Incompatible repository or PR number. Capture the PR again.")
    if fetch_pull_request(root, number, repo) != text:
        raise DiffError("PR changed since capture")
    return current


def repository_parts(repository: str) -> tuple[str, str]:
    """An older owner/name might be on any host. Never infer a default for it."""
    match = re.fullmatch(
        r"(?P<host>[a-z0-9][a-z0-9.-]*(?::[0-9]+)?)/(?P<repo>[\w.-]+/[\w.-]+)", repository
    )
    if not match:
        raise DiffError("Cannot verify the PR host and repository. Start a new run with --pr.")
    return match["host"], match["repo"]


def fetch_pull_request(root: Path, number: int, repo: str) -> str:
    """The pull request's diff as it is now."""
    what = f"The diff of pull request {number}"
    repository_parts(repo)
    return _capture(
        ["gh", "pr", "diff", str(number), "--repo", repo, "--color", "never"],
        root,
        what,
    )


def revision(root: Path, number: int, repository: str | None = None) -> dict[str, Any]:
    # Resolve the same default host as gh pr diff, including a qualified GH_REPO.
    # gh api may expand owner/name but choose its API host separately.
    if repository is not None:
        repository_parts(repository)
    where = ["--repo", repository] if repository is not None else []
    raw = _capture(
        ["gh", "pr", "view", str(number), *where, "--json", "number,url,headRefOid"],
        root,
        "PR revision",
    )
    try:
        obj = json.loads(raw)
        url = urlsplit(obj["url"])
        sha = obj["headRefOid"]
        suffix = f"/pull/{number}"
        if (
            obj["number"] != number
            or not url.path.endswith(suffix)
            or not re.fullmatch("[0-9a-f]{40}", sha)
        ):
            raise ValueError
        repo = url.netloc.lower() + url.path.removesuffix(suffix)
    except (KeyError, ValueError, TypeError, AttributeError):
        raise DiffError("Invalid pull request identity") from None
    repository_parts(repo)
    if repository is not None and repo != repository:
        raise DiffError("PR repository changed. Capture the PR again in a new run.")
    return {"pr": number, "repo": repo, "head": sha}


def pull_request_head(root: Path, number: int, repository: str | None = None) -> str | None:
    """Why the working tree is not the pull request's code, or ``None`` when it is."""
    try:
        if repository:
            repository_parts(repository)
        where = ["--repo", repository] if repository else []
        head = _capture(
            [
                "gh",
                "pr",
                "view",
                str(number),
                *where,
                "--json",
                "headRefOid",
                "--jq",
                ".headRefOid",
            ],
            root,
            "pr",
        ).strip()
        here = _capture(["git", "rev-parse", "HEAD"], root, "git").strip()
    except DiffError:
        return None
    if head and head != here:
        suffix = f" --repo {repository}" if repository else ""
        return (
            f"The working tree is not at pull request {number}'s head ({head[:9]}): reviewers "
            "who read other files will see different code. "
            f"To switch, run `gh pr checkout {number}{suffix}`."
        )
    return None
