# Use Comitia from your own code

## Python

```python
from pathlib import Path
from comitia import api

root = Path.cwd()
spec = api.load(root, "second-opinion")
p, inputs = api.check(root, "second-opinion", spec, [], goal="Which risks matter?")
shown = api.present(p, inputs, print)

def approve(policy):
    if policy == "none":
        return "direct request"
    return "terminal" if input(f"Approve ({policy})? [y/N] ") == "y" else ""

folder = api.start(p, inputs, shown, approve)
api.execute(folder)
print(api.report(folder))
```

The embedding application supplies the approval callback. It must implement the effective policy and refuse when authorization is unavailable. A run stores its plan, captured inputs, restricted call ledger and rendered reports under `~/.comitia` by default. Treat this directory as private. Visibility controls which evidence reaches a role. It cannot prevent a human or lead from relaying information.

## Recover a launch from another app

`comitia integration --json` advertises integration version 1. For a single
local document, supply the same `--origin` and `--launch-key` to check and
run. Use an opaque document identifier stable across revisions and a fresh
32-character lowercase hex launch key per intentional run. The checked
plan includes both values. Use a fresh key and plan for each changed revision. Ordinary launches and PR material retain their original
identity rules.

Recover with `comitia integration --launch-key KEY --json`. The owner sees
the approved identity, named outputs, completion and optional usage.
A repeated key cannot dispatch again. Inspect interrupted or incomplete
reservations before deciding on a new launch. Keep the original material
available for a resume that requires revalidation.
