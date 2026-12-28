"""Exercise the worker launcher with a real Ctrl+C inside a disposable Windows console."""

import ctypes
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from comitia import control


def worker():
    # Match the worker's cancellation signal without contacting a provider.
    signal.signal(signal.SIGINT, lambda *_: Path("cancelled").touch())
    Path("ready").touch()
    for _ in range(200):
        if Path("finish").exists():
            return
        time.sleep(0.05)
    raise TimeoutError("Controller did not finish")


def controller():
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.FreeConsole()
    if not kernel.AllocConsole():
        raise ctypes.WinError(ctypes.get_last_error())
    # Only send the event inside the private console we just created.
    assert kernel.GetConsoleProcessList((ctypes.c_ulong * 2)(), 2) == 1
    interrupted = threading.Event()

    @ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_ulong)
    def handler(event):
        if event == 0:
            interrupted.set()
            return 1
        return 0

    assert kernel.SetConsoleCtrlHandler(handler, True)
    popen = subprocess.Popen
    children = []

    def spawn(args, **kwargs):
        child = popen([args[0], __file__, "worker"], **kwargs)
        children.append(child)
        return child

    folder = SimpleNamespace(id=1, path=Path.cwd(), root=Path.cwd())
    with patch.object(control.subprocess, "Popen", spawn):
        control.spawn_background(folder)
    child = children[0]
    try:
        for _ in range(300):
            if Path("ready").exists():
                break
            assert child.poll() is None, Path("run.log").read_text()
            time.sleep(0.05)
        assert Path("ready").exists()
        # CTRL_C_EVENT to all processes attached to this console.
        assert kernel.GenerateConsoleCtrlEvent(0, 0)
        assert interrupted.wait(5)
        time.sleep(0.5)
    finally:
        kernel.SetConsoleCtrlHandler(handler, False)
        Path("finish").touch()
        assert child.wait(timeout=10) == 0, Path("run.log").read_text()
    assert not Path("cancelled").exists()


if __name__ == "__main__":
    if sys.argv[1:]:
        worker()
    else:
        controller()
