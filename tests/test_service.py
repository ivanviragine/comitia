import pytest
from conftest import fake_preflight
from test_binding import DIRECT
from typer.testing import CliRunner

from comitia import commands, contract, plan, service, store


def test_pinned_inputs_and_policy(project):
    p, i = service.check(
        project.root, "example", contract.parse(DIRECT), [], goal="go", preflight=fake_preflight
    )
    with pytest.raises(plan.PlanError):
        service.start(p, i, p.plan_id, lambda policy: "test")
    store.record_shown(project.root, p.plan_id)
    r = service.start(p, i, p.plan_id, lambda policy: "test")
    assert service.revalidate(r, fake_preflight) == p
    project.write(".comitia.yml", "approval: strict")
    with pytest.raises(plan.PlanError):
        service.revalidate(r, fake_preflight)
    r.update_state(status="stopped")
    service.resume(r, lambda policy: "terminal" if policy == "strict" else "")
    assert service.revalidate(r, fake_preflight) == p


def test_disabled_commands():
    for name in ("converse", "panel", "import-journal"):
        assert CliRunner().invoke(commands.app, [name]).exit_code != 0
