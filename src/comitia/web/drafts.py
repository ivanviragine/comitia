"""Optimistic concurrency for the browser's YAML editor."""

from __future__ import annotations

import os
import re
import secrets
import stat
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any

from comitia import contract, locking, recipe, store, visibility


class Conflict(recipe.RecipeError):
    """A browser edit needs a fresh revision or confirmation."""


def revision(text: str) -> str:
    return store.sha256(text.encode("utf-8"))


class _Directory:
    """Use a pinned directory descriptor where available."""

    def __init__(self, path: Path, fd: int | None):
        self.path = path
        self.fd = fd

    def child(self, name: str) -> Path:
        return self.path / name if self.fd is None else Path(name)

    def link(self, source: str, target: str) -> None:
        # Publish only into an absent name, including when an external writer
        # has created a new revision while the previous one was being checked.
        os.link(
            self.child(source),
            self.child(target),
            src_dir_fd=self.fd,
            dst_dir_fd=self.fd,
            follow_symlinks=False,
        )

    def remove(self, name: str) -> None:
        os.unlink(self.child(name), dir_fd=self.fd)

    def read(self, name: str) -> tuple[str, int]:
        path = self.child(name)
        before = os.stat(path, dir_fd=self.fd, follow_symlinks=False)
        if not stat.S_ISREG(before.st_mode) or _reparse(before):
            raise recipe.RecipeError("Choose a regular file inside recipes.")
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
        if self.fd is not None:
            flags |= os.O_NOFOLLOW | os.O_NONBLOCK
        fd = os.open(path, flags, dir_fd=self.fd)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or not os.path.samestat(before, info):
                raise Conflict("Recipe changed. Reload or save a copy.")
            return stream.read().decode("utf-8"), info.st_mode & 0o777


def _reparse(info: os.stat_result) -> bool:
    return bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


@contextmanager
def _directory(path: Path) -> Iterator[_Directory]:
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or _reparse(info):
        raise recipe.RecipeError("Choose a regular recipes directory.")
    if os.name == "nt":
        yield _Directory(path, None)
        return
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        yield _Directory(path, fd)
    finally:
        os.close(fd)


@contextmanager
def _project_lock(root: Path) -> Iterator[None]:
    if os.name == "nt":
        with locking.exclusive(store.prepare_project_store(root) / ".recipes.lock"):
            yield
    else:
        import fcntl

        with _directory(root) as directory:
            assert directory.fd is not None
            fcntl.flock(directory.fd, fcntl.LOCK_EX)
            yield


def _files(directory: _Directory) -> dict[str, Path]:
    names = os.listdir(directory.fd if directory.fd is not None else directory.path)
    return {
        Path(name).stem: directory.path / name
        for name in sorted(names)
        if Path(name).match("*.y*ml")
    }


def project_files(root: Path) -> dict[str, Path]:
    try:
        with _directory(root / recipe.RECIPES_DIR) as directory:
            return _files(directory)
    except FileNotFoundError:
        return {}


def read(path: Path) -> str:
    with _directory(path.parent) as directory:
        return directory.read(path.name)[0]


@contextmanager
def _claim(directory: _Directory, name: str, old: str | None) -> Iterator[None]:
    """Validate the bytes actually displaced, including non-cooperating writers."""
    if old is None:
        yield
        return
    saved = f".{name}.{secrets.token_hex(12)}.saved"
    try:
        os.rename(
            directory.child(name),
            directory.child(saved),
            src_dir_fd=directory.fd,
            dst_dir_fd=directory.fd,
        )
    except FileNotFoundError:
        raise Conflict("Recipe removed. Reload or save a copy.") from None
    try:
        if directory.read(saved)[0] != old:
            raise Conflict("Recipe changed. Reload or save a copy.")
        yield
    except BaseException:
        try:
            directory.link(saved, name)
        except OSError as exc:
            raise Conflict(f"Concurrent edit. Recover the earlier file from {saved}.") from exc
        directory.remove(saved)
        raise
    directory.remove(saved)


def edit(root: Path, name: str, payload: dict[str, Any], text: str | None) -> Path:
    """Claim the checked revision and never replace a concurrent save."""
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,31}", name):
        raise recipe.RecipeError("Choose a lowercase name with letters, digits, - or _.")
    path = root / recipe.RECIPES_DIR
    with _project_lock(root):
        if path.is_symlink() or (path.exists() and not path.is_dir()):
            raise recipe.RecipeError("Choose a regular recipes directory.")
        if text is not None:
            path.mkdir(exist_ok=True)
        elif not path.exists():
            raise Conflict("Recipe removed. Reload or save a copy.")
        with _directory(path) as directory:
            current = _files(directory).get(name)
            expected = payload.get("expected_revision")
            mode = None
            old = None
            if current is not None:
                old, mode = directory.read(current.name)
                if payload.get("new") or revision(old) != expected:
                    raise Conflict("Recipe already exists or changed. Reload or save a copy.")
                if text is None:
                    with _claim(directory, current.name, old):
                        return current
                if text == old:
                    return current
            elif text is None or expected is not None:
                raise Conflict("Recipe removed. Reload or save a copy.")
            elif name in recipe.builtins() and payload.get("shadow") is not True:
                raise Conflict("Confirm that this copy should shadow the built-in.")

            target = current or path / f"{name}.yml"
            temp = f".comitia-{secrets.token_hex(12)}"
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
            fd = os.open(directory.child(temp), flags, 0o600, dir_fd=directory.fd)
            try:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(text.encode("utf-8"))
                    if mode is not None and directory.fd is not None:
                        os.fchmod(fd, mode)
                with _claim(directory, target.name, old):
                    try:
                        directory.link(temp, target.name)
                    except FileExistsError:
                        raise Conflict("Recipe already exists. Reload or save a copy.") from None
                return target
            finally:
                with suppress(FileNotFoundError):
                    directory.remove(temp)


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
