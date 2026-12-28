"""Optimistic concurrency for the browser's YAML editor."""

from __future__ import annotations

import ctypes
import errno
import os
import re
import secrets
import stat
import sys
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any

from comitia import contract, locking, recipe, store, visibility

_UNSUPPORTED_RENAME = {errno.ENOSYS, errno.EINVAL, errno.ENOTSUP, errno.EOPNOTSUPP}
_NO_EXCHANGE = "Atomic replacement unavailable on this filesystem. Save a copy instead."


class LinkedDirectoryError(recipe.RecipeError):
    """The browser must never follow a linked recipes directory."""


class Conflict(recipe.RecipeError):
    """A browser edit needs a fresh revision or confirmation."""


def revision(text: str, filename: str | None) -> str:
    """Changing which file owns a catalog entry invalidates an open editor."""
    return store.sha256(((filename or "") + "\0" + text).encode("utf-8"))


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
        if sys.platform == "win32":
            # Windows rename refuses an existing destination, even on FAT.
            os.rename(self.child(source), self.child(target))
            return
        try:
            os.link(
                self.child(source),
                self.child(target),
                src_dir_fd=self.fd,
                dst_dir_fd=self.fd,
                follow_symlinks=False,
            )
            return
        except OSError as exc:
            if exc.errno not in {errno.EPERM, errno.ENOTSUP, errno.ENOSYS, errno.EMLINK}:
                raise
        # Some volumes allow atomic exclusive renames but no hard links.
        # A plain POSIX rename could overwrite an external editor's new file.
        try:
            self._rename(source, target, exclusive=True)
        except OSError as exc:
            if exc.errno in _UNSUPPORTED_RENAME:
                raise recipe.RecipeError(
                    "This filesystem cannot safely create a recipe. "
                    "Choose a volume with hard links or exclusive rename support."
                ) from exc
            raise

    def swap(self, source: str, target: str) -> str:
        """Publish without a missing-file interval. Return the displaced file."""
        if sys.platform == "win32":
            # ReplaceFile preserves the destination ACL and supports a backup.
            saved = f".{target}.{secrets.token_hex(12)}.saved"
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            if not kernel.ReplaceFileW(
                str(self.child(target)),
                str(self.child(source)),
                str(self.child(saved)),
                0,
                None,
                None,
            ):
                error = ctypes.WinError(ctypes.get_last_error())
                # A failed Windows replacement can already have moved the old
                # file to backup. Never replace a writer that recreated it.
                if self.child(saved).exists():
                    try:
                        os.rename(self.child(saved), self.child(target))
                    except OSError as exc:
                        raise Conflict(
                            f"Replacement failed. Recover the original from {saved}."
                        ) from exc
                # Only after recovering the backup, distinguish unsupported
                # ReplaceFile operations from access or sharing failures.
                # INVALID_FUNCTION, NOT_SUPPORTED, CALL_NOT_IMPLEMENTED
                if error.winerror in {1, 50, 120}:
                    raise recipe.RecipeError(_NO_EXCHANGE) from error
                raise error
            return saved
        try:
            self._rename(source, target, exclusive=False)
        except OSError as exc:
            if exc.errno in _UNSUPPORTED_RENAME:
                raise recipe.RecipeError(_NO_EXCHANGE) from exc
            raise
        return source

    def _rename(self, source: str, target: str, *, exclusive: bool) -> None:
        libc = ctypes.CDLL(None, use_errno=True)
        # Both exchanges use flag 2. RENAME_EXCL (macOS) and RENAME_NOREPLACE
        # (Linux) move the source only if the destination is absent.
        symbol = {"darwin": "renameatx_np", "linux": "renameat2"}.get(sys.platform)
        rename = getattr(libc, symbol, None) if symbol else None
        if rename is None:
            raise OSError(errno.ENOSYS, "Atomic rename unavailable")
        flags = (4 if sys.platform == "darwin" else 1) if exclusive else 2
        if rename(self.fd, os.fsencode(source), self.fd, os.fsencode(target), flags):
            error = ctypes.get_errno()
            raise OSError(error, os.strerror(error))

    def remove(self, name: str) -> None:
        os.unlink(self.child(name), dir_fd=self.fd)

    def read(self, name: str) -> tuple[str, int]:
        raw, mode = self.contents(name)
        return raw.decode("utf-8"), mode

    def contents(self, name: str) -> tuple[bytes, int]:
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
            return stream.read(), info.st_mode & 0o777


def _reparse(info: os.stat_result) -> bool:
    return bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


@contextmanager
def _directory(path: Path) -> Iterator[_Directory]:
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or _reparse(info):
        raise LinkedDirectoryError(
            "The browser cannot read or edit project recipes through a linked recipes "
            "directory. Only built-in recipes are available."
        )
    if not stat.S_ISDIR(info.st_mode):
        raise recipe.RecipeError("Choose a regular recipes directory.")
    if sys.platform == "win32":
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateFileW.restype = wintypes.HANDLE
        # Open the directory itself, never a junction target. Denying delete
        # sharing prevents renaming it under subsequent pathname operations.
        handle = kernel.CreateFileW(str(path), 0, 3, None, 3, 0x02200000, None)
        if handle == wintypes.HANDLE(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            current = path.lstat()
            if _reparse(current) or not os.path.samestat(info, current):
                raise Conflict("Recipes directory changed. Reload the project.")
            yield _Directory(path, None)
        finally:
            kernel.CloseHandle(wintypes.HANDLE(handle))
        return
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        yield _Directory(path, fd)
    finally:
        os.close(fd)


@contextmanager
def _project_lock(root: Path) -> Iterator[None]:
    if os.name == "nt":
        with (
            _directory(root),
            locking.exclusive(store.prepare_project_store(root) / ".recipes.lock"),
        ):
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
def _claim(directory: _Directory, name: str, old: str) -> Iterator[None]:
    """Validate the bytes actually displaced, including non-cooperating writers."""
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
        except (OSError, recipe.RecipeError) as exc:
            raise Conflict(f"Concurrent edit. Recover the earlier file from {saved}.") from exc
        with suppress(FileNotFoundError):
            directory.remove(saved)
        raise
    directory.remove(saved)


def edit(root: Path, name: str, payload: dict[str, Any], text: str | None) -> Path:
    """Claim the checked revision and never replace a concurrent save."""
    # Only existing catalog entries can use legacy names. A supplied revision
    # never authorizes constructing a new path from an arbitrary stem.
    if not payload.get("expected_revision") and not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,31}", name):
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
                if payload.get("new") or revision(old, current.name) != expected:
                    raise Conflict("Recipe already exists or changed. Reload or save a copy.")
                if text == old:
                    return current
                if sys.platform == "win32" and not mode & stat.S_IWRITE:
                    raise Conflict("Recipe is read-only. Save a copy instead.")
                if text is None:
                    with _claim(directory, current.name, old):
                        return current
            elif text is None or expected is not None:
                raise Conflict("Recipe removed. Reload or save a copy.")
            elif name in recipe.builtins() and payload.get("shadow") is not True:
                raise Conflict("Confirm that this copy should shadow the built-in.")

            target = current or path / f"{name}.yml"
            temp = f".{target.name}.{secrets.token_hex(12)}.saved"
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
            fd = os.open(directory.child(temp), flags, 0o600, dir_fd=directory.fd)
            initial = os.fstat(fd)
            saved = None
            try:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(text.encode("utf-8"))
                    if mode is not None and directory.fd is not None:
                        os.fchmod(fd, mode)
                    stream.flush()
                    os.fsync(fd)
                if old is None:
                    try:
                        directory.link(temp, target.name)
                    except FileExistsError:
                        raise Conflict("Recipe already exists. Reload or save a copy.") from None
                    return target
                try:
                    saved = directory.swap(temp, target.name)
                except FileNotFoundError:
                    raise Conflict("Recipe removed. Reload or save a copy.") from None
            finally:
                # Once exchanged, temp may contain someone else's save.
                if saved is None:
                    with suppress(FileNotFoundError):
                        current_file = os.stat(
                            directory.child(temp), dir_fd=directory.fd, follow_symlinks=False
                        )
                        if os.path.samestat(initial, current_file):
                            directory.remove(temp)
            assert mode is not None
            try:
                displaced = directory.contents(saved)
                if displaced == (old.encode("utf-8"), mode):
                    directory.remove(saved)
                    return target
                # Compare bytes even for a half-written or non-UTF-8 revision.
                # An editor can also race the rollback. Keep moving the latest
                # observed save back into place, without spinning indefinitely.
                ours = (text.encode("utf-8"), mode)
                for retry in range(2):
                    if directory.contents(target.name) != ours:
                        break
                    saved = directory.swap(saved, target.name)
                    newer = directory.contents(saved)
                    if newer == ours:
                        # Only the first rollback can displace our own draft.
                        # Later swaps return an independent editor's revision.
                        if retry:
                            break
                        directory.remove(saved)
                        raise Conflict("Recipe changed. Reload or save a copy.")
                    ours, displaced = displaced, newer
            except Conflict:
                raise
            except (OSError, recipe.RecipeError) as exc:
                raise Conflict(f"Concurrent edit. Recover the earlier file from {saved}.") from exc
            raise Conflict(f"Concurrent edit. Recover the earlier file from {saved}.")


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
