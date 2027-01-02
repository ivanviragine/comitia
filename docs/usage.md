# Quota and usage

## Shared quota and usage

Use `tool: grok` for Grok Build and `tool: cursor` for Cursor. Choose an explicit Grok model before selecting effort.

To compare models by available quota, give an eligible AI participant, lead or synthesizer a list of `capacity_candidates` in YAML. For example, a reviewer can use the following settings.

```yaml
tool: grok
model: grok-4.7
capacity_candidates:
  - {tool: antigravity-cli, model: gemini-helium, effort: medium}
```

`comitia check` preflights eligible models and compares assignments across the whole recipe. The estimate counts fixed roles, rounds and potential retries against shared pools. Human replies use no quota. Unknown consumption is shown separately. For more than 4,096 assignments, Comitia compares a deterministic sample and reports how many combinations it checked. All requested roles and attempts stay in the plan. Without alternatives, checks skip quota probes.

Automatic selection prefers runnable candidates with known available quota. A missing or low reading gives a warning and still allows a configured model to run. Crossby supports specific Grok Build, Antigravity CLI and Claude Code models. Check each candidate with `crossby usage --tool TOOL --model MODEL`. Fixed roles can still run when their estimates are unknown.

**Isolated roles.** Explicitly isolated synthesizers and Delphi respondents can compare explicit Claude Code Sonnet and Opus models when workspace isolation passes. See the [recipe example](recipes.md#roles). The five-hour and weekly limits are shared. Switching models can help with a model-specific cap only while both shared limits have room. Claude reports current headroom without an estimate of how many runs remain.

If the provider rejects a real call, resume the same panel when quota returns.

A private recheck budgets judgments only for eligible authors. In a shared review, all reviewers may be asked about open findings. The session limit remains a conservative ceiling.

The plan ID covers the selected tools and models. Reading timestamps and remaining quota can change. If check proposes a different assignment, review and approve a new plan. Resume keeps the original assignment and checks remaining demand. A provider can still refuse a call after approval.

Completed and partial reports show available input, output, cached and total token counts per tool and how many attempts reported each. Missing values remain unknown. Cumulative session figures stay out of invocation totals. Pending human requests and Delphi results hide session details.

**Provider** marks costs returned for individual calls. To allocate subscription
costs separately, use `crossby stats --all-projects --insights --plans ~/plans.json`.
Calculated amounts stay outside the saved panel totals.

`crossby stats --all-projects` includes local Comitia provider attempts, including failures. Comitia supplies the project path, provider, model, effort, timing, outcome and reported usage. These records omit prompts, answers, role names and generated workspace paths. Reading a report or reusing a saved exchange adds no usage for the original calls.

## Automatic cost coverage

Run `comitia stats` for a tool breakdown of Comitia attempts in local Crossby
history, including older calls, failures and retries. Filter with
`--project . --since 2027-01-01 --until 2027-02-01` (UTC, end exclusive).
Use `--json` for method counts, sources, confidence and reasons for missing prices.
This view excludes test projects by default. It cannot recover missing history
from older journals. It can overlap saved reports. Do not add their totals.

Provider prices, including zero, take priority. Remaining calls can use a
saved subscription allocation, token-based API equivalent or historical
median. API equivalents use standard text rates and do not indicate charges.
Configure recurring shares and rate overrides once with
[Crossby pricing](https://github.com/ivanviragine/crossby/blob/main/docs/usage-history.md#remember-prices-across-applications).
Reads are offline and never change saved decisions or receipts.

## Measure a run

Use `comitia report 7 --json --usage-summary` for per-role and panel
measurements. Each field reports how many calls supplied it. Include
uncertain calls in coverage, exclude confirmed refusals and keep individual
membership local with `--usage-members`. A missing price is unknown.
Delphi suppresses shared provider history and returns only a withheld
usage marker. Existing shared records remain unchanged.

Use `comitia report 7 --insights` to see phase costs, retry and failure
subsets, decision outputs, incomplete AI turns and recorded disagreements.
The owner usage projection and linked integrations include `insights_v1`.
It counts each finding ID once and separates new open findings from previous
open findings revisited this run. Multiple seats raising a finding does
not imply consensus. Decision counts refer to populated named outputs.
Retry amounts require recorded attempt order. Subsets can overlap.
