"""Optimistic concurrency for the browser's YAML editor."""

import fcntl
import os
import re
import secrets
import stat
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any

from comitia import contract, recipe, store, visibility


class Conflict(recipe.RecipeError):
    """A browser edit needs a fresh revision or confirmation."""


def revision(text: str) -> str:
    return store.sha256(text.encode("utf-8"))


@contextmanager
def _directory(path: Path) -> Iterator[int]:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except NotADirectoryError:
        raise recipe.RecipeError("Choose a regular recipes directory.") from None
    try:
        yield fd
    finally:
        os.close(fd)


def _files(directory: int, path: Path) -> dict[str, Path]:
    return {
        Path(name).stem: path / name
        for name in sorted(os.listdir(directory))
        if Path(name).match("*.y*ml")
    }


def project_files(root: Path) -> dict[str, Path]:
    path = root / recipe.RECIPES_DIR
    try:
        with _directory(path) as directory:
            return _files(directory, path)
    except FileNotFoundError:
        return {}


def _read(directory: int, name: str) -> tuple[str, int]:
    if not stat.S_ISREG(os.stat(name, dir_fd=directory, follow_symlinks=False).st_mode):
        raise recipe.RecipeError("Choose a regular file inside recipes.")
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise recipe.RecipeError("Choose a regular file inside recipes.")
        return stream.read().decode("utf-8"), info.st_mode & 0o777


def read(path: Path) -> str:
    with _directory(path.parent) as directory:
        return _read(directory, path.name)[0]


def edit(root: Path, name: str, payload: dict[str, Any], text: str | None) -> Path:
    """Check and replace (or delete) under the same project lock and directory handle."""
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,31}", name):
        raise recipe.RecipeError("Choose a lowercase name with letters, digits, - or _.")
    path = root / recipe.RECIPES_DIR
    with _directory(root) as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if path.is_symlink() or (path.exists() and not path.is_dir()):
            raise recipe.RecipeError("Choose a regular recipes directory.")
        if text is not None:
            path.mkdir(exist_ok=True)
        elif not path.exists():
            raise Conflict("Recipe removed. Reload or save a copy.")
        with _directory(path) as directory:
            current = _files(directory, path).get(name)
            expected = payload.get("expected_revision")
            mode = None
            if current is not None:
                old, mode = _read(directory, current.name)
                if payload.get("new") or revision(old) != expected:
                    raise Conflict("Recipe already exists or changed. Reload or save a copy.")
                if text is None:
                    os.unlink(current.name, dir_fd=directory)
                    return current
                if text == old:
                    return current
            elif text is None or expected is not None:
                raise Conflict("Recipe removed. Reload or save a copy.")
            elif name in recipe.builtins() and payload.get("shadow") is not True:
                raise Conflict("Confirm that this copy should shadow the built-in.")

            target = current or path / f"{name}.yml"
            temp = f".comitia-{secrets.token_hex(12)}"
            # New browser drafts start owner-only. Edits retain the existing permissions.
            fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory)
            try:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(text.encode("utf-8"))
                    if mode is not None:
                        os.fchmod(fd, mode)
                if current is None:
                    # Refuse to replace a file created externally since the initial check.
                    try:
                        os.link(temp, target.name, src_dir_fd=directory, dst_dir_fd=directory)
                    except FileExistsError:
                        raise Conflict("Recipe already exists. Reload or save a copy.") from None
                else:
                    os.replace(temp, target.name, src_dir_fd=directory, dst_dir_fd=directory)
                return target
            finally:
                with suppress(FileNotFoundError):
                    os.unlink(temp, dir_fd=directory)


def flow(spec: contract.Recipe) -> list[dict[str, str]]:
    """Describe a validated draft. Only the checked plan determines actual calls."""
    x = spec.exchange
    members = ", ".join(who for who in spec.roles if who != spec.lead_id)
    steps = [dict(target="participants", title="Participants", detail=members)]
    if spec.lead and x.type in ("panel", "consultation"):
        steps.append(
            dict(target="lead", title="Lead", detail=f"{spec.lead_id} may ask or close immediately")
        )
    detail = {
        "independent": "Independent contributions",
        "consultation": f"Up to {x.max_rounds} questions to one expert",
        "panel": f"Up to {x.max_rounds} questions to selected members",
        "discussion": f"{x.max_rounds} rounds · speakers answer independently within each round",
        "debate": "Opening → rebuttal → closing",
        "critique": f"Up to {x.max_rounds} rounds · {x.reviser} can stop after a revision",
        "delphi": f"Up to {x.max_rounds} rounds · {x.statistic} requires {x.minimum} estimates",
    }[x.type]
    steps.append(dict(target="exchange", title=x.type, detail=f"{detail} · {x.visibility}"))
    if spec.lead:
        steps.append(
            dict(
                target="lead",
                title="Decision" if spec.lead.authority == "decide" else "Nonbinding close",
                detail=spec.lead_id or "",
            )
        )
    if spec.synthesizer:
        requested = spec.synthesizer.inputs
        possible = visibility.expected_evidence(spec) | {"goal", "material"}
        withheld = [kind for kind in requested if kind not in possible]
        detail = "Requested inputs · " + ", ".join(requested)
        if withheld:
            detail += ". Unavailable to this writer · " + ", ".join(withheld)
        if not possible.intersection(requested):
            detail += ". No selected evidence can reach the writer."
        elif warning := visibility.exchange_warning(spec):
            detail += ". " + warning
        steps.append(dict(target="synthesizer", title="Synthesis", detail=detail))
    for key, result in spec.outputs.items():
        author = spec.lead_id if result.source == "lead" else result.source
        steps.append(
            dict(
                target="outputs",
                title=key + (" ★" if key == spec.primary else ""),
                detail=f"{result.type} · {author}",
            )
        )
    return steps
