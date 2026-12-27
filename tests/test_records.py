import pytest
from conftest import fake_preflight
from test_binding import DIRECT

from comitia import contract, engine, plan, records, store


def test_durable_attempts_and_exclusive_lease(project):
    p, i = plan.bind(
        project.root, "test", contract.parse(DIRECT), [], goal="go", preflight=fake_preflight
    )
    r = engine.prepare(project.root, p, i)
    with records.lease(r):
        with pytest.raises(store.StoreError), records.lease(r):
            pytest.fail("two owners")
        a = records.Ledger(r)
        a.begin("a", "reader", "response", 2)
    with records.lease(r):
        b = records.Ledger(r)
        with pytest.raises(store.StoreError, match="uncertain"):
            b.begin("a", "reader", "response", 2)
        value = ["saved"]
        b.finish("a", value=value)
        value.clear()
        assert b.data["calls"]["a"]["value"] == ["saved"]
        with pytest.raises(store.StoreError):
            b.begin("a", "reader", "response", 2)
        b.seal(p, [{"role": "reader"}])
    c = records.Ledger(r)
    assert c.snapshot()["records"][0]["role"] == "reader"
    c.snapshot()["records"].clear()
    assert c.snapshot()["records"]
    c.data["sealed"]["body"]["records"].clear()
    with pytest.raises(store.StoreError):
        c.snapshot()
    store.write_json(r.inputs, {"instructions": {"reader": "changed"}})
    with pytest.raises(plan.PlanError):
        records.verify(r)


def test_retry_does_not_carry_the_previous_error_between_writes(project):
    p, inputs = plan.bind(
        project.root, "test", contract.parse(DIRECT), [], goal="go", preflight=fake_preflight
    )
    run = engine.prepare(project.root, p, inputs)
    ledger = records.Ledger(run)
    ledger.begin("a", "reader", "response", 2)
    ledger.finish("a", error="first error", failure_code="invalid_output")
    ledger.begin("a", "reader", "response", 2)
    current = records.Ledger(run).data["calls"]["a"]
    assert current["attempts"] == 2 and current["state"] == "started"
    assert {"finished", "error", "failure_code", "value"}.isdisjoint(current)
    ledger.finish("a", error="second error", failure_code="timed_out")
    assert records.Ledger(run).data["calls"]["a"]["failure_code"] == "timed_out"
