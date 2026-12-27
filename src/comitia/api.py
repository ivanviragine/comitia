"""Public interface for Comitia recipes.

Call check, present, start and execute in order. The embedding application
provides a presenter and an approval callback. The callback receives the
effective policy and must collect any required user authorization. Returning
an empty string refuses dispatch. Each resume requires a fresh approval.
Pass a threading.Event as execute(cancel=...) or call stop(folder) to
request cooperative cancellation of that execution from any process.
"""

from comitia.contract import Recipe, parse, render
from comitia.control import stop
from comitia.plan import Inputs, Plan, PlanError
from comitia.runner import report
from comitia.service import Approve, check, execute, load, present, resume, start
from comitia.store import RunFolder, find_run

__all__ = [
    "Approve",
    "Inputs",
    "Plan",
    "PlanError",
    "Recipe",
    "RunFolder",
    "check",
    "execute",
    "find_run",
    "load",
    "parse",
    "present",
    "render",
    "report",
    "resume",
    "start",
    "stop",
]
