import threading

from test_runner import Responses, prepare

from comitia import api, control


def test_stop_targets_the_execution_not_the_host(project, monkeypatch):
    from test_binding import DIRECT

    folder = prepare(project, DIRECT.replace("exchange:", "  peer: {human: true}\nexchange:"))
    from functools import partial

    from conftest import fake_preflight

    from comitia import service

    monkeypatch.setattr(
        service, "revalidate", partial(service.revalidate, preflight=fake_preflight)
    )
    folder.update_state(approval="host", approved_via="terminal")
    signals = []
    monkeypatch.setattr(control.os, "kill", lambda pid, sig: signals.append(sig))
    event = threading.Event()

    def stop(cancel):
        api.stop(folder)
        assert cancel.wait(2)
        return "saved"

    second = prepare(project)
    with control.cancellation(second, threading.Event()) as token:
        assert api.execute(folder, ask=Responses(stop), cancel=event)["status"] == "stopped"
        assert not (second.path / f".stop-{token}").exists()
    assert not any(signals)
    assert not list(folder.path.glob(".stop-*"))
    assert folder.read_state()["stop_token"] is None
