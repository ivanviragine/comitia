"""CLI startup, worker liveness and the browser editor on native Windows and POSIX."""

import os
import subprocess
import sys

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
