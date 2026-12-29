# Comitia

<p align="center">
  <img src="https://raw.githubusercontent.com/ivanviragine/comitia/main/docs/assets/comitia.jpeg" width="400" alt="Comitia logo with three AI agents around a code document">
</p>

Comitia runs human and AI discussions from YAML recipes. Use a second opinion, a structured debate, a document review or a council with a human chair. The same checked plan drives the CLI, Python API and local browser.

[Recipe concepts](docs/recipes.md) · [YAML reference](docs/recipes.md#yaml-reference) · [Browser walkthrough](docs/web-experience/WALKTHROUGH.md) · [Releases](docs/releases.md)

## First run

Comitia 2 requires Python 3.11 or later. Install it with [uv](https://docs.astral.sh/uv/) and check the version.

```sh
uv tool install comitia
comitia --version
```

Check that the command prints a 2.x version, such as `comitia 2.0.0`. If you already use 0.x, [back up your projects and migrate your settings](#upgrading-from-0x) before running `uv tool upgrade comitia`. For a source install, run `uv tool install .` from the root of your checkout.

To keep an existing 0.x tool installation available, run `uv sync --locked --extra dev` in the checkout and activate its environment with `source .venv/bin/activate` (PowerShell `.venv\Scripts\Activate.ps1`). Check `comitia --version` again, then change to your project root and [migrate your settings](#upgrading-from-0x) before setup.

Choose the project's approval policy in `.comitia.yml` first. The default is `host`. To install the `discuss` skill in the project without changing permissions, hooks or existing skills, run `comitia setup --skill-only`. Add `--host claude`, `codex`, `antigravity`, `cursor` or `grok` to target one host. Use `--skill-only --force` only when you intend to replace a differing copy.

Run `comitia setup --preview` to inspect the proposed settings, hooks and skills without writing. Full setup preserves edited skills. Use `comitia setup --skill-only --host HOST --force` only to replace an edited copy. Codex, Antigravity and Cursor share `.agents/skills/discuss/SKILL.md`. Grok Build keeps a differing copy in `.grok/skills`. Full setup also updates Claude Code settings and installs supported approval rules and hooks for `strict`. Changing policies later leaves existing rules in place.

See [host setup and approvals](docs/hosts.md) for host-specific instructions. Run `comitia --version` or `comitia -V` to see the installed version, including any release candidate suffix. Both work outside a project.

[Crossby](https://github.com/ivanviragine/crossby) runs participants through your coding tools. Each uses its configured account and billing. In Codex, invoke the skill with `$discuss`. In Claude Code or Antigravity CLI, use `/discuss`. For example, ask “Have two people challenge the rollout plan in decision.md. Show me the plan before running it.”

Run `comitia recipe list --details` to see the primary output and missing tools. For single-tool findings use `comitia check plan-codex --material PLAN.md`, `plan-claude` or `plan-antigravity` (the `agy` CLI). The check previews the chosen tool, material and permissions. A multi-tool recipe keeps its declared reviewers. For managed code review with challenge rounds, see [Magoo](https://github.com/ivanviragine/magoo-pr).

The first example needs Claude Code installed and signed in. You can also use human participants without a model account.

```sh
comitia check second-opinion --goal "What assumption should we test first?"
```

Review the plan and execute the printed command to send the question. When approval is required in your terminal, Comitia shows the plan and session limit again before asking. To use the local browser instead, run `comitia ui`. For `strict` approval, start it in your own terminal. See [browser approvals](docs/hosts.md#browser-approvals) and the [browser walkthrough](docs/web-experience/WALKTHROUGH.md).

In the browser, choose **New run → I’ll lead**, enter a goal, review the resolved human-council plan and approve it. Select one or more people in **To**, or type a leading `@` and confirm a recipient. Mentions inside a question do not change who answers. Each question uses one round. **Close panel** lets you finish early. The result shows your exact decision above the published record.

Choose **Let them discuss** for two shared rounds and a transcript. Speakers see earlier rounds. Watch committed turns as they arrive. A scheduled speaker can answer only when called. Start a new run for a new question. Reusing an exchange only produces new outputs from permitted saved evidence.

Independent reviews let you filter findings, inspect evidence, add notes and preview Markdown or a verified pull request review. A partial review with zero claims can still be missing responses. Critiques show the accepted draft, with comparisons when earlier versions are published. Delphi displays published aggregates only. A small group can still make estimates identifiable.

An eligible chair draft can survive a refresh in this tab until the request changes. After an interruption, refresh and check the active request. A queued reply needs no resubmission. If the worker cannot start, check the run folder permissions and process limits, then resume the same run. If the previous call’s outcome is unknown, retrying can duplicate work. Check the run before approving a retry or skip.


### Browser walkthrough

Open a finding’s source turns to inspect committed answers, including the run number for earlier evidence. **Captured material** shows the original files as reviewed. The saved HTML includes expandable cited turns for offline reading. Treat that file as sensitive. Anonymous estimates and unpublished private replies stay hidden. Independent replies stay private until published, including in a shared exchange. Publish a transcript to inspect individual revision reasons. Older HTML files may still contain unpublished replies. Keep those copies private.

## Design the result first

Use one recipe for each job. Start with the output the user needs and work back to the exchange.

- **Participants** contribute as named humans or agents. A role owns its turns and findings.
- **Exchange** sets speaking order, visibility and limits. The owner receives direct responses, a transcript, an accepted draft or anonymous statistics from committed records.
- **Lead** is optional. Name an existing participant or give the lead its own role. A moderator can close with an answer. Only a lead with `authority: decide` can make a binding decision. Preserve the exact final turn. A missing final turn means there is no verdict.
- **Synthesizer** is optional. It sees only the selected inputs and returns all authored sections together. It may group claims by reference. Comitia checks membership and severity, and retains each original ID. A failed synthesizer leaves direct results intact.
- **Outputs** have a name, type and source. Mark exactly one primary when asking for several. Report the author's identity and the status of each output. A recommendation may disagree with the lead.

## Choose the exchange

| Exchange type | Use it when | How the result is built |
| --- | --- | --- |
| Independent | Get separate opinions or review a change | Each role responds privately. Request responses or attributable findings. |
| Consultation | A lead needs follow-up with one expert | The lead directs questions and closes with an answer. |
| Panel | A chair needs specific people to weigh in | The chair chooses recipients. Shared replies reach peers on later dispatches. Private replies go to the chair. |
| Discussion | Let peers build on earlier rounds | Use shared visibility for peer feedback. Participants contribute once per round. An optional lead closes. |
| Debate | Compare assigned positions | Define each advocate's stance. Run opening, rebuttal and closing rounds. Add a deciding lead for a verdict. |
| Critique | Improve one draft | Name a reviser. Critics address a version. In private rounds, only the reviser and closing lead see all critiques and revision reasons. Critics see the revised draft. Return the last accepted artifact. A failed revision retains that artifact and skips the lead’s closing decision. |
| Delphi | Estimate under uncertainty | Collect private numbers. Publish only mean or median at the chosen precision once the minimum response count is met. Small groups can still reveal individual values. |

## Choose a built-in recipe

Run `comitia recipe list` and prefer the recipe the user requests. Copy a built-in recipe with `comitia recipe new NAME --from BUILTIN` to customize it.

| Built-in recipe | Purpose | Primary output |
| --- | --- | --- |
| `plan-claude`, `plan-codex`, `plan-antigravity` | Review a plan with one named tool | Findings |
| `second-opinion` | One independent expert, zero synthesis | Responses |
| `prd-review` | Review a specification or plan | Grouped findings |
| `pr-review` | Review correctness, security, design and tests | Grouped findings |
| `pr-review-light` | Review a docs or tests change | Grouped findings |
| `message-test` | Compare isolated buyer and skeptic personas. Supply `personas/buyer/instructions.md` and `personas/skeptic/instructions.md`. | Responses |
| `deep-review` | Question one critic and track issues | Lead answer |
| `decision-debate` | Weigh adopting a proposal against keeping the current approach | Decision |
| `discussion` | Operations and Support share two rounds | Transcript |
| `human-council` | A human chair directs a panel | Human decision |
| `brief` | Turn two independent views into a document | Templated brief |

See the [full PR review](src/comitia/builtins/pr-review.yml) and [light PR review](src/comitia/builtins/pr-review-light.yml) recipes for the model and effort assigned to each reviewer. Run `comitia check pr-review --pr NUMBER` to inspect the plan and any provider restrictions before launch.

## Write your own recipe

In the browser form, choose a tool to see its Crossby model catalog and supported effort levels. Choose **Custom model…** for another model ID. Select a project persona folder or write instructions. Participants can also use discovered skills and MCP servers. A lead may be a participant or a dedicated role. Use `stance` only for discussion and debate speakers. Review the plan to verify the requested access.

Use **Recipes** in the browser to configure the participants, lead, exchange, named outputs and optional synthesizer. Inspect YAML, review the draft flow and choose **Save and check** to verify the saved copy. See the [two-question panel with a summary](docs/examples/chair-summary.yml).

Customize a built-in recipe or save your own YAML under `recipes/NAME.yml`. Each participant needs a distinct ID and either `tool` or `human: true`. An existing participant can become the lead through `lead.participant`. Give a separate lead its own tool or human role. Use a synthesizer only for authored outputs or grouping findings.

These additional examples work from the checkout. You can also copy the files into a project's `recipes/` directory.

| Goal | Command to check the recipe | What comes back |
| --- | --- | --- |
| [Discuss a rollout](docs/examples/discussion.yml) | `comitia check docs/examples/discussion.yml --goal "How should we roll out offline access?"` | Two rounds of shared turns. Each speaker sees the previous round. |
| [Revise a draft](docs/examples/critique.yml) | `comitia check docs/examples/critique.yml --material README.md` | One initial file, the last accepted text and its revision history. The input file stays unchanged. |
| [Estimate an effort](docs/examples/delphi.yml) | `comitia check docs/examples/delphi.yml --goal "How many days to migrate 200 reports?"` | Three people each submit a number per round. Only the aggregate feeds the next round. |
| [Summarize a discussion](docs/examples/summary.yml) | `comitia check docs/examples/summary.yml --source RUN` | Replace `RUN` with the discussion's ID. One fresh synthesizer reads shared turns. No speaker is called again. |

## Check, approve and follow through

1. Run `comitia check RECIPE --goal "Question"` or supply `--material FILE`, `--pr NUMBER` or `--diff RANGE`. A goal and material can be combined. Use `--params '{"key":"value"}'` for declared parameters. Show the plan, including audience, providers, roles, limits, output sources and any warnings. Address refusals before launch.
2. Use the exact `comitia run` command printed by check. Use plain commands with the same project and `COMITIA_HOME`. The project's `.comitia.yml` sets approval. The default `host` uses host permissions or terminal confirmation. `strict` requires explicit approval through a supported host or the user's terminal. `none` permits unattended runs. Recipes can tighten the policy. Respect refusals.
3. Check `comitia status RUN --json`. For a waiting human, show only their request and obtain their actual answer in the required format. Submit it with `comitia resume RUN --role ROLE --request-id ID --reply 'REPLY'`. A chair can send `{"question":"What fails?","to":["delivery"]}` or `{"final":"Hold the release"}`. Resume a stopped run with `comitia resume RUN`. Never fabricate a human turn or replay an uncertain delivery.
4. Read `comitia report RUN --json`. Return the primary result, missing contributions, disagreements, artifact references and the HTML path. A partial review with no findings is inconclusive.
5. For a new synthesizer, check a recipe containing only authored outputs with `comitia check OTHER --source RUN`. Use only the original recipe's allowed `reuse_inputs`. Omit new material, parameters and goal. The original exchange stays sealed. A saved discussion without findings can also be checked with the original roles and exchange and only a findings output.

### Access and provider limits

Pass `--material` once per file. Participants see project-relative paths such as `src/checkout.py` and `tests/test_checkout.py` alongside the captured text. For files outside the project, Comitia labels each file with its basename. Rechecks use the same labels for both revisions. Numbered filenames in the run directory are for storage only.

`comitia consult` checks a panel or consultation and prints a run command. Every executable plan lists providers, required blocks and the maximum session count. `providers` limits which companies can receive material. Unknown routes are refused when an allowlist is set. `require_blocked` adds restrictions such as `web` or `reads_outside_workspace` to the default file edit and shell write blocks.

A participant with project access whose tool cannot search receives up to 300 relative project paths for navigation. Isolated roles never receive this list.

When Gemini leads a panel or consultation through `antigravity-cli`, Comitia asks for a structured reply. If the entire `final` string is another `{"final":"answer"}` with nonblank text, Comitia treats it as a duplicate wrapper and removes one layer before saving the turn. Use a different field name if the answer itself should be literal JSON.

AI synthesizers and AI Delphi respondents must be unable to read outside their workspace. The `message-test` recipe explicitly requires this too. The examples use Claude Code for isolated writing. The Codex backend tested here can participate in ordinary exchanges but cannot enforce this boundary. Check the installed tool's preflight before relying on it. Choose a compatible tool or a human and check the new plan if it is refused.

### Recovery and reuse

Use `comitia resume RUN --check` (optionally `--json`) to repeat preflight, see committed and possible remaining turns, check version changes and estimate the maximum additional sessions. Interactive terminals and the browser show this work summary for recovery before asking for approval. Use `--check --uncertain skip` to exclude uncertain calls from the quota check, or `--check --uncertain retry` to include retries. Delphi shows the approved session limit and keeps partial progress private. The preview leaves the run unchanged. Earlier closure or skipping uncertain work can reduce that limit.

- In an independent exchange, agent participants run concurrently within each phase. Human turns pause the schedule one at a time. Calls using a quota-managed tool in the same phase run in sequence to avoid overlapping usage measurements. Responses, votes and finding IDs follow recipe order even when the agents finish out of order.
- If an interrupted export leaves missing or stale files, use `comitia report RUN --rebuild` on a finished run. This regenerates the JSON, Markdown and HTML reports from the saved records without making provider calls.
- Append `--background` to a checked run or resume command to return immediately. Ctrl+C stops the UI without cancelling its background runs. Use `comitia runs` to find IDs and `comitia stop RUN` to request cancellation. Inspect `status`, `actions` and `pending` before resuming. A resume requires fresh approval and reuses committed turns. When every role is human, a resume uses the verified material copies even if the original file or PR has changed. Runs with agents still check the live inputs. A dependent review keeps the findings snapshot approved for its prompts. If you dismiss an inherited open finding while the review is paused, the published findings honor that dismissal without forwarding the new note. To include new notes in the prompts, check a new plan against the annotated run. Stricter approval required at start or resume stays with the run and any future use of its evidence.
- Resume needs the run’s saved call history. If `records.json` is missing, restore it from the same run before resuming. Starting over can repeat paid calls.
- Resume rechecks all approved agents, including those with saved answers. Keep those tools available until the run finishes. Comitia checks the installed CLI version again before each agent call. If the check detects an update, Comitia stops for reapproval. The check cannot prevent replacement of the executable in the interval between verification and launch. If only installed tool versions changed, review the differences before approving resume. A coding agent with a valid `host` or `strict` approval path receives a preview and exit code 3. Review the changes, then repeat the command with the exact `--confirm-versions` argument shown. It includes the run number, confirmation ID and readable version changes so they appear in the host’s approval prompt. On Windows the argument is a single shell-safe word. Copy it verbatim. During a private handoff the preview names tools and omits role IDs. A confirmation ID distinguishes changes to different seats using the same tool. A different run or version change requires its own preview. Embedded callers pass `show_changes` to `api.resume` to present the differences. Dispatch checks those exact versions again. Changes to the inputs, access rules or provider routes still require a new plan.
- If the worker cannot list project files, restore directory access and resume the failed run. No provider attempt was used. If workspace setup left files behind, check the participants folder named in the diagnostic.
- If an agent call was interrupted before its outcome was recorded, read `comitia status RUN`. Choose `comitia resume RUN --uncertain retry` to retry uncertain calls with attempts left, or `--uncertain skip` to keep them missing. A retry could duplicate work. Completed turns stay committed and exhausted calls stay missing.
- Comitia retries invalid replies and unclassified session failures within the approved attempt limit. A transient preflight refusal gets a short delay before retry. Timeouts, rate limits and permanent refusals leave that contribution missing without spending another session.
- If the lead closes before asking a question and participant responses are the primary output, the run is partial. The report marks the responses missing.
- When no participant completes a turn, Comitia skips synthesis and marks its outputs missing. It also skips a writer with no visible input from its selected sources. A completed review with zero findings still supplies valid claims input. Foreground `run` and `resume` exit 1 when every call fails. Delphi requires at least one published aggregate for synthesis and a successful exit. The report stays `partial` so diagnostics and usage remain available. Partial runs with committed work can still exit 0. Check the report status and missing outputs in automation.
- On a failed or partial run, read `diagnostics` in the JSON report. Check quota, sign-in or model availability before retrying. Keep completed results and explain which outputs are missing. A failed synthesizer leaves direct results available.
- `--source` requires a sealed exchange with completed contributions visible to the requested synthesizer. A completed review with zero findings can supply empty claims. A run with no completed contributions cannot be reused. A partial exchange stays partial when rewritten. A synthesizer failure alone does not invalidate a complete exchange.
- `--prior RUN` or `--prior last` rechecks earlier findings against revised material at the same paths with the same roles and exchange. `last` searches completed and partial reviews of this recipe, matching files or the original PR or diff selection. A recipe in the project’s `recipes/` folder has the same name whether selected by short name, relative path or absolute path. If both extensions exist, the short name selects `.yml` and the explicit `.yaml` path stays distinct. Files outside that folder keep separate identities. Check pins the chosen number. If the latest identifiable match has a damaged plan or evidence, check suggests an older verified number when available. A plan too damaged to identify its recipe, roles or material cannot be matched. Confirm the selected run number in the plan. Select it explicitly to change the review you are comparing against. Each captured PR records its host, owner and repository. If an older snapshot lacks that identity or the repository has moved, start a new run with `--pr` and no `--prior` from the current repository. Approve a fresh plan for older stopped independent rechecks and for paused extractions whose session budget has changed. Earlier text may reach reviewers again. Both reuse paths preserve stricter approval and required blocks. Repeat or narrow any provider allowlist. Choose one of `--prior` and `--source` per plan.

## Track findings

Completed and partial reports show `sessions.by_role`, including attempts, observed models, claims stated before grouping, model time and provider-reported costs and tool steps. Counts include retries. If attempts lack session records, `count` and `session_seconds` are `null`. `recorded_count` shows how many sessions were logged. Missing measurements stay unknown. Partial coverage shows the number of reporting sessions. A tool step can represent a call or a round, depending on the provider. Usage is withheld during human turns and for anonymous Delphi runs.

A claim is an issue raised by a participant. Comitia records a validated claim as a finding with a stable ID, status and history. Grouping preserves each finding and its severity.

If a stalled reader blocks a handoff for ten seconds, close that reader and resume the stopped worker. During a private human turn, CLI and browser history hide the goal, material and finding counts. Use the live request for the current turn. During handoff, new JSON, Markdown and HTML exports omit the pending request. Comitia withholds the saved HTML link because earlier exports may contain another recipient’s prompt. Wait for the run to finish before annotating or exporting findings. A matched finding keeps its ID and history. When a reviewer raises it again, the report uses the latest wording, quotes and strongest current severity. A dismissed finding keeps the original and records the objection. Address the requested issues by ID. Record changes with `comitia note F3 --run RUN --text "what changed"`. Recheck the same material path with `--prior RUN` on check. A resolution requires judgment and verified evidence. Independent reviewers commit current claims before seeing earlier findings, author notes or verdicts. When a reviewer has fresh claims, every recheck verdict must include `matches`. Use the 1-based numbers of claims that repeat the reviewer’s own earlier finding, or `[]` for no matches. Interactive reviewers use `same_as` during extraction. A linked dismissal remains dismissed and records the objection. Unlinked claims with new wording are treated as new findings. When matching fails, check flagged claims against earlier dismissals before acting. Dismiss only at the user's direction with `comitia dismiss F3 --run RUN --note "reason"`. For batches use several IDs or `--from-file FILE` with one `ID: reason` per line.

Preview with `comitia post RUN --finding F3`. Verify the repository, PR number and commit. Posting sends individual findings, so select one representative per duplicate group. Only after authorization, repeat the selection with `--confirm DIGEST`. A mismatch returns exit code 3 with a fresh preview and sends nothing. Review the new preview and obtain approval again. Use `--markdown` for local export. After a confirmed rejection, correct the cause and approve another attempt. If delivery is uncertain, inspect the PR before taking any further action. Comitia blocks overlapping findings while delivery is uncertain. Only after verifying that the review is absent, use `comitia post RUN --mark-undelivered TOKEN` with the attempt token from the preview. This records your check. Preview and approve a fresh post separately.

## Example with two authored outputs

Save as `recipes/advice.yml` and run `comitia check advice --goal "Where should we test first?"`. The analyst supplies a direct response. A fresh synthesizer returns both the recommendation and the plan in one call.

```yaml
participants:
  analyst: {tool: claude}
exchange: {type: independent}
synthesizer: {tool: claude, inputs: [goal, responses]}
outputs:
  view: {type: responses, source: participants}
  advice: {type: recommendation, source: synthesizer, primary: true}
  next: {type: plan, source: synthesizer}
```

If a plan depends on constraints in a file, include `material` in `synthesizer.inputs` only when the synthesizer is authorized to see it. For example, a total weight and a crate count cannot establish how to divide a shipment. A synthesizer with only those figures should ask for the packing limits before proposing a split.

If a synthesizer requests exchange evidence but cannot see any, the plan warns the owner. The report also checks what actually reached the synthesizer. For example, private panel replies cannot support minutes from `shared_turns`. Select an authorized verdict or reconsider the recipe before running it.

For `plan` and `recommendation` outputs, `comitia check` warns when the synthesizer’s inputs omit a supplied goal (including parameters) or material. The report repeats the warning in each available affected output’s `diagnostic`. Check the proposed steps against the original constraints. Comitia validates the structure of the reply. Factual accuracy still needs review.

For a document, use a template containing `$body`. A custom output takes a flat mapping such as `fields: {owner: string, days: integer}` and can use `$owner` and `$days` in its template. Supported fields are string, integer, number and boolean. Rendering never executes template code.

## Find reports across linked worktrees

Run `comitia runs --worktrees` in the same Git clone to find completed reviews and waiting
turns recorded since this feature was installed. Use the printed `comitia report N --store KEY`
even after removing a task worktree. Only the original checkout can resume or edit the run.
Older runs without a recorded association remain checkout-local. Waiting entries show no prompt.

## Shared quota and usage

Use `tool: grok` for Grok Build and `tool: cursor` for Cursor. Choose an explicit Grok model before selecting effort. For approvals under Grok Build, run Comitia in your own terminal or start the browser there.

To compare models by available quota, give an eligible AI participant, lead or synthesizer up to six `capacity_candidates` in YAML. For example, a reviewer can use the following settings.

```yaml
tool: grok
model: grok-4.7
capacity_candidates:
  - {tool: antigravity-cli, model: gemini-helium, effort: medium}
```

`comitia check` preflights eligible models and compares assignments across the whole recipe. The estimate counts fixed roles, rounds and potential retries against shared pools. Human replies use no quota. Unknown consumption is shown separately. Narrow the alternatives if more than 4,096 assignments qualify. Without alternatives, checks skip quota probes.

Automatic selection requires a verified model-to-pool mapping. Crossby supports specific Grok Build, Antigravity CLI and Claude Code models. Check each candidate with `crossby usage --tool TOOL --model MODEL`. Fixed roles can still run when their estimates are unknown.

**Isolated roles.** AI synthesizers and Delphi respondents can compare explicit Claude Code Sonnet and Opus models when workspace isolation passes and Crossby can verify the signed-in Claude.ai subscription. See the [recipe example](docs/recipes.md#roles). The five-hour and weekly limits are shared. Switching models can help with a model-specific cap only while both shared limits have room. Claude reports current headroom without an estimate of how many runs remain.

If quota verification fails, check your login and the model IDs. You can omit `capacity_candidates` to propose a fixed tool that passes isolation checks. Review the new plan before running it.

A private recheck budgets judgments only for eligible authors. In a shared review, all reviewers may be asked about open findings. The session limit remains a conservative ceiling.

The plan ID covers the selected tools and models. Reading timestamps and remaining quota can change. If check proposes a different assignment, review and approve a new plan. Resume keeps the original assignment and checks remaining demand. A provider can still refuse a call after approval.

Completed and partial reports show available input, output, cached and total token counts per tool and how many attempts reported each. Missing values remain unknown. Cumulative session figures stay out of invocation totals. Pending human requests and Delphi results hide session details.

**Provider** marks costs returned for individual calls. To allocate subscription
costs separately, use `crossby stats --all-projects --insights --plans ~/plans.json`.
Calculated amounts stay outside the saved panel totals.

`crossby stats --all-projects` includes local Comitia provider attempts, including failures. Comitia supplies the project path, provider, model, effort, timing, outcome and reported usage. These records omit prompts, answers, role names and generated workspace paths. Reading a report or reusing a saved exchange adds no usage for the original calls.

## Python

```python
from pathlib import Path
from comitia import api

root = Path.cwd()
spec = api.load(root, "second-opinion")
p, inputs = api.check(root, "second-opinion", spec, [], goal="Which risks matter?")
shown = api.present(p, inputs, print)


def approve(policy):
    return "terminal" if input(f"Approve ({policy})? [y/N] ") == "y" else ""


folder = api.start(p, inputs, shown, approve)
api.execute(folder)
print(api.report(folder))
```

The embedding application supplies the approval callback. It must implement the effective policy and refuse when authorization is unavailable. A run stores its plan, captured inputs, restricted call ledger and rendered reports under `~/.comitia` by default. Treat this directory as private. Visibility controls which evidence reaches a role. It cannot prevent a human or lead from relaying information.

## Upgrading from 0.x

Keep a copy of your 0.x environment, recipes, settings and customized skills. Historical runs and journals stay on disk. Read them with the old environment and start new review histories in v2.

1. **Move `panels:` out of `.comitia.yml` before full setup or checking a recipe.** V2 accepts only `approval` in that file. A leftover `panels:` block causes both commands to fail with `Extra inputs are not permitted`. Save the old definitions separately and retain your current approval policy. If you used the default, `approval: host` is sufficient. Comitia no longer reads panels from `.crossby.yml`. Leave that file intact for Crossby.
2. Convert each panel to `recipes/NAME.yml`. For example, copy [the pricing panel](docs/examples/pricing.yml) to `recipes/pricing.yml`. Map each member ID to a participant, choose a lead and specify its authority. Move visibility and the question limit under `exchange`. Use `consultation` for one other participant or `panel` for two or more. Replace the sample instructions with your own and review file access before running.
3. For other recipes, start with `comitia recipe new my-review --from pr-review` or a [working example](docs/examples/discussion.yml). Replace `format` with `exchange.type`, convert the participant list to a mapping, and move `limits.turn_timeout` to a top-level number of seconds. Define [outputs and their sources](docs/recipes.md#outputs) explicitly. Add a synthesizer only for authored work or grouping.
4. Install the [skill and host configuration](docs/hosts.md) you need. Run `comitia check pricing --goal "Should we offer annual billing?"` in place of the old `comitia panel` command. Check the participants, providers, access, limits and outputs before using the printed run command. V2 has no `import-journal` command.

## Development

See [Contributing](CONTRIBUTING.md) for the Python checks, package tests and optional Chrome suite.

## External launch recovery and measured work

`comitia integration --json` advertises integration version 1. For a single
local document, supply the same `--origin` and `--launch-key` to check and
run. Use an opaque document identifier stable across revisions and a fresh
32-character lowercase hex launch key per intentional run. The checked
plan includes both values. Each changed revision still needs a new check
and native approval. Ordinary launches and PR material retain their original
identity rules.

Recover with `comitia integration --launch-key KEY --json`. The owner sees
the approved identity, named outputs, completion and optional usage.
A repeated key cannot dispatch again. Inspect interrupted or incomplete
reservations before deciding on a new launch. Keep the original material
available for a resume that requires revalidation.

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
