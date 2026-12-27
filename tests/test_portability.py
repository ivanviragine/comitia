"""CLI startup, worker liveness and the browser editor on native Windows and POSIX."""

import os
import subprocess
import sys

import pytest
from test_binding import DIRECT

from comitia import __version__, control
from comitia.web import drafts


def test_startup_without_posix_locks():
    check = subprocess.run(
        [
            sys.executable,
            "-c",
            'import sys; sys.modules["fcntl"]=None; from comitia.commands import main; main()',
            "--version",
        ],
        capture_output=True,
        text=True,
    )
    assert check.returncode == 0, check.stderr
    assert check.stdout.strip() == f"comitia {__version__}"


def test_worker_liveness_does_not_signal_the_process():
    assert control.alive(os.getpid())
    assert not control.alive(0)
    assert not control.alive(-1)


def test_browser_create_edit_and_delete(project):
    target = drafts.edit(project.root, "saved", {"new": True}, DIRECT)
    assert target == drafts.project_files(project.root)["saved"]
    assert drafts.read(target) == DIRECT
    edited = "# user\n" + DIRECT
    drafts.edit(project.root, "saved", {"expected_revision": drafts.revision(DIRECT)}, edited)
    assert drafts.read(target) == edited
    drafts.edit(project.root, "saved", {"expected_revision": drafts.revision(edited)}, None)
    assert not target.exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Requires native Windows API")
def test_partial_windows_replacement_restores_original(tmp_path, monkeypatch):
    import ctypes
    from types import SimpleNamespace

    target = tmp_path / "original.yml"
    target.write_bytes(b"original")
    (tmp_path / "new").write_bytes(b"replacement")

    def partial(original, replacement, backup, *_):
        os.rename(original, backup)
        ctypes.set_last_error(1177)
        return 0

    monkeypatch.setattr(ctypes, "WinDLL", lambda *a, **kw: SimpleNamespace(ReplaceFileW=partial))
    with pytest.raises(OSError):
        drafts._Directory(tmp_path, None).swap("new", target.name)
    assert target.read_bytes() == b"original"
