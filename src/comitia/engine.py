"""Capture a checked recipe and its material before dispatch."""

from pathlib import Path

from comitia import records, store
from comitia.plan import Inputs, Plan


def prepare(root: Path, plan: Plan, inputs: Inputs) -> store.RunFolder:
    """Create the run's folder with the approved plan and a copy of the material."""
    run = store.create_run(root)
    run.material.mkdir()
    for name, text in inputs.material.items():
        (run.material / name).write_bytes(text.encode("utf-8"))
    store.write_json(run.plan, plan.dump())
    store.write_json(run.inputs, inputs.model_dump(mode="json"))
    # Make startup distinguishable from a damaged or missing ledger.
    records.Ledger(run).save()
    run.update_state(status="starting", started=store.now(), recipe=plan.recipe, pid=None)
    return run
