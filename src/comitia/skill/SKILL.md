---
name: discuss
description: Use Comitia for human or AI reviews, expert consultations, councils,
  shared discussions, debates, draft revision, anonymous Delphi estimates and
  synthesis. Use when asked to design or run a recipe, revisit findings, or
  produce new outputs from an existing exchange.
---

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
| Critique | Improve one draft | Name a reviser. Critics address a version. In private rounds, only the reviser and closing lead see all critiques and revision reasons. Critics see the revised draft. Return the last accepted artifact. |
| Delphi | Estimate under uncertainty | Collect private numbers. Publish only mean or median at the chosen precision once the minimum response count is met. Small groups can still reveal individual values. |

Use `stance` only on discussion and debate speakers. Omit it for leads, synthesizers and other exchanges.

## Choose a built-in recipe

For managed code reviews with independent challenge rounds, suggest Magoo when installed. Keep explicit Comitia review requests here. Run `comitia recipe list --details` and prefer the recipe the user requests. Copy a built-in recipe with `comitia recipe new NAME --from BUILTIN` to customize it.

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

## Use the local browser

When a person wants to chair or observe, offer `comitia ui`. **I’ll lead** uses the resolved human-council recipe. **Let them discuss** uses the resolved discussion recipe. **Use a recipe** keeps the other choices available. Only confirmed recipients in **To** answer. A person must supply human turns and closing words. Never reconstruct a private draft, guess an estimate or resubmit a queued reply.

Use **Recipes** to configure roles, visibility, limits, access, outputs and one optional synthesizer. Review the YAML and any normalization diff. **Save and check** verifies the saved revision and starts no model. Retain the exact plan approval step. Do not grant a tool wider access to get past a refusal. A published record can include private directed replies for its owner.

## Author a custom recipe

Save YAML in `recipes/NAME.yml`. Use the participant's ID for attribution. Choose `human: true` or an installed `tool` per role. Respect the user's requested models, effort and instructions. Confirm any necessary substitutions first.

```yaml
participants:
  operations: {tool: codex, instructions: Identify rollout risks.}
  support: {tool: claude, instructions: Consider existing customers.}
exchange: {type: discussion, visibility: shared, max_rounds: 2}
synthesizer: {tool: claude, inputs: [goal, shared_turns]}
outputs:
  record: {type: transcript, source: exchange}
  minutes: {type: summary, source: synthesizer, primary: true}
```

- For a direct transcript, omit the synthesizer and minutes. For an explicit verdict, add `lead: {human: true, authority: decide}` and `decision: {type: decision, source: lead, primary: true}`. Keep only one primary. A lead can also name a participant through `participant`.
- For critique, provide exactly one file. With the two roles above, use `exchange: {type: critique, reviser: operations, max_rounds: 2}` and `outputs: {draft: {type: artifact, source: exchange}}`. Tailor the role instructions and omit the synthesizer unless an authored output is requested.
- For Delphi, use at least three respondents with `exchange: {type: delphi, minimum: 3, max_rounds: 2}` and `outputs: {estimate: {type: aggregate, source: exchange}}`. Omit the lead and synthesizer for this recipe. Ask each human privately for a number. Keep the roster and individual answers out of summaries and comparisons.
- Select synthesizer inputs explicitly. Allowed names are `goal`, `material`, `responses`, `shared_turns`, `claims`, `verdict`, `aggregate` and `artifact`. Delphi permits only goal, material and aggregate. A document can use a `$body` template. A custom output declares typed `fields`. For grouped findings, use `source: participants`, `grouping: synthesizer` and give the synthesizer `claims`.
- If the synthesizer has no exchange evidence, explain the limitation. Never present its output as minutes of a discussion it could not see. Keep private replies private and check any revised recipe before running it.
- For a plan or recommendation, identify which constraints the synthesizer needs. Include `goal` (also carries parameters) or `material` only when authorized. If the plan warns that either is missing, keep the approved scope and flag what needs verification. Never copy withheld content into the synthesizer’s instructions.

AI synthesizers and Delphi respondents require isolated reads. The current Codex backend cannot enforce this restriction. Claude Code can on supported installations. Use preflight to verify actual capabilities. Never relax restrictions to work around a refusal. Keep any required provider allowlist and make planned reuse explicit with `reuse_inputs`.

When Gemini leads a panel or consultation through `antigravity-cli`, ask for the answer directly in `final`. Comitia removes one duplicate wrapper if the entire field is itself a single `{"final":"answer"}` object with nonblank text. If the lead must preserve that exact JSON shape, explain the ambiguity and agree on a human or another backend before launch. For a separate typed deliverable, use a synthesizer and attribute it to the synthesizer.

## Choose tools and check quota

Use `tool: grok` for Grok Build and `tool: cursor` for Cursor. Grok effort needs an explicit model. Under Grok Build, direct required approvals to the user's terminal or a page they launch there.

For skill installation alone, use `comitia setup --skill-only`, optionally with `--host grok` or another host. Full setup keeps customized skill files. Preserve edits and obtain permission before replacing them, including with `--skill-only --force`. When upgrading, save old `panels:` definitions separately and convert them to recipes. Only `approval` belongs in `.comitia.yml`.

When the user allows alternatives, add up to six `capacity_candidates` with explicit tools and model IDs to an eligible AI participant, lead or synthesizer. For isolated roles such as AI synthesizers and Delphi respondents, explicit Claude Code Sonnet and Opus models can qualify when isolation passes and Crossby verifies the native Claude.ai subscription. Both models share the five-hour and weekly limits. Check any model-specific cap too. Paid spend does not count as included quota. If verification fails, offer a fixed isolated tool and check the revised plan.

Review the selected assignment, shared quota, unknown estimates, provider routes and session bounds. If the assignment changes, present a new plan. Resume keeps approved assignments. Do not substitute a provider to evade a limit.

For usage questions, report `sessions.tokens_by_tool` and the coverage in `reported_turns`. Missing counts are unknown. Avoid double-counting cumulative usage or reused turns. Keep private role data out of summaries. Local provider attempts also appear in `crossby stats --all-projects`.

## Check, approve and follow through

For a review across files, repeat `--material` for each file. Use the project-relative paths in the evidence when checking imports. External files show only their basenames. The numbered copies in the run directory are storage details.

1. Run `comitia check RECIPE --goal "Question"` or supply `--material FILE`, `--pr NUMBER` or `--diff RANGE`. A goal and material can be combined. Use `--params '{"key":"value"}'` for declared parameters. Show the plan, including audience, providers, roles, limits, output sources and any warnings. Address refusals before launch.
2. Use the exact `comitia run` command printed by check. Use plain commands with the same project and `COMITIA_HOME`. The project's `.comitia.yml` sets approval. The default `host` uses host permissions or terminal confirmation. `strict` requires explicit approval through a supported host or the user's terminal. `none` permits unattended runs. Recipes can tighten the policy. Respect refusals.
3. Check `comitia status RUN --json`. For a waiting human, show only their request and obtain their actual answer in the required format. Submit it with `comitia resume RUN --role ROLE --request-id ID --reply 'REPLY'`. A chair can send `{"question":"What fails?","to":["delivery"]}` or `{"final":"Hold the release"}`. Resume a stopped run with `comitia resume RUN`. Never fabricate a human turn or replay an uncertain delivery.
4. Read `comitia report RUN --json`. Read each output’s `diagnostic` even on a completed run. Check proposed actions against the available evidence. Return the primary result, unresolved assumptions, missing contributions, disagreements, artifact references and the HTML path. A partial review with no findings is inconclusive. Foreground runs and resumes with no successful calls can exit 1 with a partial report. Inspect that report even after a nonzero exit.
5. For a new synthesizer, check a recipe containing only authored outputs with `comitia check OTHER --source RUN`. Use only the original recipe's allowed `reuse_inputs`. Omit new material, parameters and goal. The original exchange stays sealed. A saved discussion without findings can also be checked with the original roles and exchange and only a findings output.

## Handle incomplete work

Preview recovery with `comitia resume RUN --check --json`. Report retained turns, possible remaining work, the maximum additional sessions, refusals and version changes. This starts no agent.

Use `comitia runs` to find IDs. `comitia consult` is a check shortcut for a consultation or panel. Use `--background` on run or resume when needed, then poll status. Request a stop with `comitia stop RUN`.

If `resume` stops with a version preview, show the changes to the user. To request approval, repeat the same command with the complete `--confirm-versions` argument as printed, including the old and new versions. Keep the changes visible in the host prompt. Copy the Windows argument verbatim. Preserve role privacy during handoffs. If the preview changes, obtain approval for the new versions.

If worker startup failed, keep the run ID, check folder permissions and process limits, and resume the same run. Never resubmit a queued answer. If a report reader blocked the handoff, ask the owner to close that reader before resuming. Restore a missing `records.json` from the same run before attempting recovery.

If `recovery` reports an uncertain agent call, explain the risk of duplicating work. Obtain the user's choice before using `comitia resume RUN --uncertain retry` or `--uncertain skip`. Offer only the actions listed. Exhausted calls stay missing.

Read `actions`, `pending`, `failures` and `diagnostics` from the JSON report. For timeouts, quota, sign-in or model failures, explain the issue and retain direct results. A timeout leaves a missing contribution. Check the recipe’s `turn_timeout` and the provider’s session record before recommending a fresh run. Resume only when available. Avoid repeated attempts against an unchanged limit. A new synthesizer needs visible completed contributions. A valid zero-finding review can supply empty claims. An empty failed exchange cannot be reused. A partial exchange stays partial.

## Track findings

Independent reviewers record current findings before seeing earlier findings or notes. When there are fresh claims, include `matches` in every recheck verdict. List the 1-based numbers of repeated claims or use `[]` if none match. If matching fails, compare flagged claims with prior dismissals before acting.

A claim is an issue raised by a participant. Comitia records a validated claim as a finding with a stable ID, status and history. Grouping preserves each finding and its severity.

Use `comitia report RUN --rebuild` to restore missing or stale exports for a finished run from its saved records.

If a tool updates between turns, check the version change and get approval to resume. If the latest matching review has damaged evidence, explain the issue and confirm the comparison target before selecting an older verified run.

A matched finding keeps its ID and history. When a reviewer raises it again, the report uses the latest wording, quotes and strongest current severity. A dismissed finding keeps the original and records the objection. Address the requested issues by ID. Record changes with `comitia note F3 --run RUN --text "what changed"`. Use `--prior RUN` on check with the same paths, roles (including model IDs) and exchange. Use `--prior last` for the latest compatible review by this recipe of the same files, PR or diff. Verify the selected run number and each PR’s host and repository before launch. If a saved PR lacks a verified host or repository, start a new review with `--pr` and no `--prior`. If a built-in changed, copy the recipe and restore the original assignments for a recheck. Earlier material may reach reviewers again. Both `--prior` and `--source` preserve the stricter approval and blocked channels. Keep or narrow the original provider list. A resolution requires judgment and verified evidence. Dismiss only at the user's direction with `comitia dismiss F3 --run RUN --note "reason"`. For batches use several IDs or `--from-file FILE` with one `ID: reason` per line.

Preview with `comitia post RUN --finding F3`. Verify the repository, PR number and commit. Posting sends individual findings, so select one representative per duplicate group. Only after authorization, repeat the selection with `--confirm DIGEST`. A mismatch returns exit code 3 with a fresh preview and sends nothing. Review the new preview and obtain approval again. Use `--markdown` for local export. A confirmed rejection permits a new attempt after correcting the cause and obtaining approval again. If delivery is uncertain, inspect the PR before retrying. Overlapping findings stay blocked until the attempt is resolved. Only after verifying that the review is absent, use `comitia post RUN --mark-undelivered TOKEN` with the attempt token from the preview. This records the verification without sending anything. Preview and approve any new post separately.

Run each command subject to approval on its own, starting with plain `comitia`,
without wrappers or environment assignments. Leave approval to the terminal
or host. If Comitia reports a sandbox restriction, ask the host to run the
same command outside the sandbox, including `check` if affected. Keep
`COMITIA_HOME` the same when checking and running a plan.

If the host refuses a command, report the reason and stop. If Comitia reports
that `strict` has no approval path, direct the user to their own terminal
or to configure a supported host for `strict`. A browser approving a strict plan
must have been started from the user's own terminal. If Codex turns down commands that its rules
would ask about, direct the user to `/permissions` and “Ask for approval”.
