# One recipe, one optional synthesizer

**Comitia v2.** Recipes use the same contract across the CLI, Python and the browser.

[Built-in recipes](#choose-a-built-in-recipe) · [Write your own](#write-your-own-recipe) · [Example](#example-panel) · [Exchange types](#exchange-types) · [YAML reference](#yaml-reference) · [Outputs](#outputs) · [Reuse](#reuse)

A recipe defines how a group works together and what the caller gets back. A run binds a goal, material, or both, plus any declared parameters. Inputs and policies surround five concepts.

| Concept | Question | Responsibility |
| --- | --- | --- |
| Participants | Who contributes? | Named roles occupied by humans or agents. Each owns its statements and evidence. |
| Exchange | How do they interact? | Turn order, audience, feedback, stopping, and the record of what happened. |
| Lead | Who guides or decides? | An optional moderator directs the exchange. A deciding lead also owns the verdict. |
| Synthesizer | Who writes after the exchange? | One optional author with instructions and one permitted set of inputs. |
| Outputs | What comes back? | Named outputs, their source, structure, and primary result. |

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

See the [full PR review](../src/comitia/builtins/pr-review.yml) and [light PR review](../src/comitia/builtins/pr-review-light.yml) recipes for the model and effort assigned to each reviewer. Run `comitia check pr-review --pr NUMBER` to inspect the plan and observed providers before launch.

## Design the result first

Use one recipe for each job. Start with the output the user needs and work back to the exchange.

- **Participants** contribute as named humans or agents. A role owns its turns and findings.
- **Exchange** sets speaking order, visibility and limits. The owner receives direct responses, a transcript, an accepted draft or anonymous statistics from committed records.
- **Lead** is optional. Name an existing participant or give the lead its own role. A moderator can close with an answer. Only a lead with `authority: decide` can make a binding decision. Preserve the exact final turn. A missing final turn means there is no verdict.
- **Synthesizer** is optional. It sees only the selected inputs and returns all authored sections together. It may group claims by reference. Comitia checks membership and severity, and retains each original ID. A failed synthesizer leaves direct results intact.
- **Outputs** have a name, type and source. Mark exactly one primary when asking for several. Report the author's identity and the status of each output. A recommendation may disagree with the lead.

## Write your own recipe

In the browser form, choose a tool to see its Crossby model catalog and supported effort levels. Choose **Custom model…** for another model ID. Select a project persona folder or write instructions. Participants can also use discovered skills and MCP servers. A lead may be a participant or a dedicated role. Use `stance` only for discussion and debate speakers. Review the plan to verify the requested access.

Use **Recipes** in the browser to configure the participants, lead, exchange, named outputs and optional synthesizer. Inspect YAML, review the draft flow and choose **Save and check** to verify the saved copy. See the [two-question panel with a summary](examples/chair-summary.yml).

Customize a built-in recipe or save your own YAML under `recipes/NAME.yml`. Each participant needs a distinct ID and either `tool` or `human: true`. An existing participant can become the lead through `lead.participant`. Give a separate lead its own tool or human role. Use a synthesizer only for authored outputs or grouping findings.

These additional examples work from the checkout. You can also copy the files into a project's `recipes/` directory.

| Goal | Command to check the recipe | What comes back |
| --- | --- | --- |
| [Discuss a rollout](examples/discussion.yml) | `comitia check docs/examples/discussion.yml --goal "How should we roll out offline access?"` | Two rounds of shared turns. Each speaker sees the previous round. |
| [Revise a draft](examples/critique.yml) | `comitia check docs/examples/critique.yml --material README.md` | One initial file, the last accepted text and its revision history. The input file stays unchanged. |
| [Estimate an effort](examples/delphi.yml) | `comitia check docs/examples/delphi.yml --goal "How many days to migrate 200 reports?"` | Three people each submit a number per round. Only the aggregate feeds the next round. |
| [Summarize a discussion](examples/summary.yml) | `comitia check docs/examples/summary.yml --source RUN` | Replace `RUN` with the discussion's ID. One fresh synthesizer reads shared turns. No speaker is called again. |

## Example panel

```yaml
participants:
  reliability: {tool: claude}
  delivery: {tool: codex}
exchange: {type: panel, visibility: shared, max_rounds: 4}
lead: {tool: claude, authority: moderate}
synthesizer:
  tool: claude
  inputs: [goal, shared_turns]
  instructions: |
    Recommend a course of action and explain what would change it.
    Attribute dissent in the minutes. Keep proposals distinct from commitments.
    Tie the steps to the recommendation and flag unassigned work.
outputs:
  recommendation: {type: recommendation, source: synthesizer, primary: true}
  minutes: {type: summary, source: synthesizer}
  next_steps: {type: plan, source: synthesizer}
  record: {type: transcript, source: exchange}
```

Save as `recipes/advice-panel.yml` and run `comitia check advice-panel --goal "Should we expand the rollout?"`. Choose any installed synthesizer that supports the requested access. Ordinary writers use the project workspace and receive only the selected synthesis inputs in their prompt.

The moderator controls questions. Comitia records committed turns. A fresh synthesizer gets the approved goal and shared turns and returns three named sections together. The recommendation is advice. The minutes are the same synthesizer's account and may reflect its judgment. The transcript gives the caller the underlying record within their access. Markdown, HTML and JSON render those same results without new calls.

### Check what the synthesizer can see

If a plan depends on constraints in a file, include `material` in `synthesizer.inputs` only when the synthesizer is authorized to see it. For example, a total weight and a crate count cannot establish how to divide a shipment. A synthesizer with only those figures should ask for the packing limits before proposing a split.

If a synthesizer requests exchange evidence but cannot see any, the plan warns the owner. The report also checks what actually reached the synthesizer. For example, private panel replies cannot support minutes from `shared_turns`. Select an authorized verdict or reconsider the recipe before running it.

For `plan` and `recommendation` outputs, `comitia check` warns when the synthesizer’s inputs omit a supplied goal (including parameters) or material. The report repeats the warning in each available affected output’s `diagnostic`. Check the proposed steps against the original constraints. Comitia validates the structure of the reply. Factual accuracy still needs review.

For a document, use a template containing `$body`. A custom output takes a flat mapping such as `fields: {owner: string, days: integer}` and can use `$owner` and `$days` in its template. Supported fields are string, integer, number and boolean. Rendering never executes template code.

## Who owns the result?

| Requested result | How Comitia obtains it | What happens on failure |
| --- | --- | --- |
| Individual responses | Return attributable participant statements. | Name missing contributions, keep available ones. |
| Answer or binding decision | Preserve the lead's explicit final turn verbatim. A decision requires deciding authority. | Mark a missing conclusion. Never promote a question, timeout or synthesized recommendation to a verdict. |
| Transcript or aggregate | Project committed records for the intended audience or compute a specified statistic. | Disclose gaps and incomplete samples. Refuse unsafe projections. |
| Findings | Retain participant claims and references. Optional synthesis proposes groups. Comitia validates and assigns IDs. | Keep ungrouped claims, blockers, evidence, prior history and dissent. |
| Recommendation, summary, comparison, ideas, plan or document | Validate a single structured response from the synthesizer, with one field per output. | Keep direct results available. Mark authored work incomplete and retry together within the approved budget. |

**Two useful variations**

- For a binding council decision, set `lead.authority` to `decide` and choose `{type: decision, source: lead, primary: true}`. Remove the synthesizer if the only other output is the transcript. A separate assessment can disagree with the decision without replacing it.
- For an independent PR review, use `exchange: {type: independent}`, omit the lead and request `{type: findings, source: participants, grouping: synthesizer, primary: true}`. Give the synthesizer access to the allowed claims. Omit grouping and the synthesizer for raw findings. Material is required for evidence-based rechecks.

## Exchange types

| Exchange type | Use it when | Who steers and what is preserved | How the result is built |
| --- | --- | --- | --- |
| Independent | First opinions must be separate. | No lead. Each participant responds without peer replies. | Each role responds privately. Request responses or attributable findings. |
| Consultation | One person or agent needs follow-up questions with one expert. | A lead questions one other role and can close with an answer. | The lead directs questions and closes with an answer. |
| Panel | A chair chooses whom to consult. | A lead directs at least two other roles. Private replies go to the chair. Shared replies become available to peers. | The chair chooses recipients. Shared replies reach peers on later dispatches. Private replies go to the chair. |
| Discussion | Participants should respond to peers over rounds. | Speakers follow a fixed schedule. Use shared visibility for peer feedback. An optional lead closes after the last round. | Use shared visibility for peer feedback. Participants contribute once per round. An optional lead closes. |
| Debate | Positions require a fair hearing and rebuttal. | Assign stances explicitly and preserve openings, rebuttals and closings. A verdict needs an explicit decider. | Define each advocate's stance. Run opening, rebuttal and closing rounds. Add a deciding lead for a verdict. |
| Critique | A draft should improve through feedback. | Name the reviser. Record versions, critiques and the accepted revision. | Name a reviser. Critics address a version. In private rounds, only the reviser and closing lead see all critiques and revision reasons. Critics see the revised draft. Return the last accepted artifact. A failed revision retains that artifact and skips the lead’s closing decision. |
| Delphi | Estimates should evolve after anonymous feedback. | Give each round the approved aggregate without peer identities. Keep individual estimates restricted. | Collect private numbers. Publish only mean or median at the chosen precision once the minimum response count is met. Small groups can still reveal individual values. |

## YAML reference

Save a recipe as `recipes/NAME.yml`. A project recipe with a built-in name takes precedence. Run `comitia run NAME --goal "Question"` directly. Use `comitia check` with the same arguments for an optional preview. A new exchange needs a goal, material or both. Supply files with repeated `--material FILE`, a pull request with `--pr NUMBER` or a Git range with `--diff RANGE`.

Use unique string keys. Quote names that YAML would read as booleans, such as `"on"`. Participant IDs, parameter names and output names start with a lowercase letter and contain up to 32 lowercase letters, digits, underscores or hyphens. Participant IDs `lead`, `synthesizer` and `all` are reserved.

For a recipe with a `days` integer parameter, use `--params '{"days":5}'` in a POSIX shell or `--params "{\"days\":5}"` in Command Prompt. In PowerShell 7.3 or later with [standard argument passing](https://learn.microsoft.com/en-us/powershell/module/microsoft.powershell.core/about/about_parsing#passing-arguments-to-native-commands), use the POSIX example. In Windows PowerShell, use `--params '{\"days\":5}'`.

On Windows, copy the entire command printed by `check`, including `--windows-args` when present. It escapes special characters as UTF-8 bytes (for example, `_20` for a space) so Command Prompt and PowerShell pass the same values. Review the readable values in the plan before approving. If the command exceeds the [Command Prompt limit](https://learn.microsoft.com/en-us/troubleshoot/windows-client/shell-experience/command-line-string-limitation), use PowerShell. For very long inputs, use the browser or move the text to a material file.

### Top-level fields

| Field | Default | What to supply |
| --- | --- | --- |
| `description` | None | When to use the recipe, in up to 300 characters. The recipe lists show it. It stays out of the plan, so changing it never changes an approval or a recheck. |
| `participants` | Required | Mapping of IDs to [roles](#roles). Include at least one participant **besides** the lead. A named participant who becomes lead leaves the speaker list. |
| `exchange` | Required | [Turn rules](#turn-rules), including `type`. |
| `lead` | None | Required for consultation and panel. Forbidden for independent and Delphi. Optional otherwise. |
| `synthesizer` | None | Exactly one when requesting authored outputs or grouped findings. Omit otherwise. |
| `outputs` | Required | Nonempty mapping of names to [output definitions](#outputs). |
| `parameters` | `{}` | Mapping from names to `string`, `integer`, `number` or `boolean`. Supply exactly those keys and types. Supply `--params` with the goal or material. |
| `reuse_inputs` | `[responses, shared_turns, aggregate, verdict]` | Evidence a later synthesizer can request. [Reuse](#reuse) also checks the original audience. |
| `approval` | Project policy | `none` runs directly. If either project or recipe selects `strict`, confirm once on the terminal or page. Legacy `host` means `none`. See [setup](hosts.md). |
| `providers` | Legacy | Ignored. The plan shows observed companies. An unknown or changed provider produces a notice and the tool still runs. |
| `require_blocked` | `[]` | Additional restrictions beyond `file_edits` and `shell_writes`. Check that every tool can enforce them. |
| `turn_timeout` | `900` | Seconds per agent attempt, 1–21,600. |
| `attempts` | `2` | Attempts per agent call, a positive count including the first, renewed on explicit recovery. Some failures such as rate limits stop early. |

Other restriction names are `shell_commands`, `hooks`, `mcp_tools`, `connectors`, `plugins`, `web` and `reads_outside_workspace`. The last one isolates roles from the project. Comitia requires it for Delphi, including its synthesizer. Other exchanges can request isolation explicitly. Check the actual plan before approving access.

Reviewers with project access can inspect Git and search through Crossby. A plan reports built-in inspection separately from recipe MCP and shell commands. When live search is unavailable, the reviewer gets a path to the project inventory. Missing files or inventory failures are reported without stopping the review. Comitia runs no project tests.

### Roles

Each participant needs one occupant. Use `human: true` for a person or `tool` for an agent. Optional lists default to empty. Omit unused settings.

| Participant field | Meaning |
| --- | --- |
| `human` | Defaults to `false`. A human receives a request and supplies the answer. Omit all agent settings. |
| `tool` | Crossby tool ID. The catalog defines `claude`, `codex`, `antigravity-cli`, `antigravity`, `cursor`, `grok`, `copilot`, `opencode` and `vscode`. Preflight checks the installed backend and its capabilities. |
| `model`, `effort` | Use tool defaults when omitted. Effort values are `low`, `medium`, `high`, `xhigh` and `max` where supported. Grok Build requires a model for effort selection. |
| `capacity_candidates` | Alternative models. Large sets of assignments are sampled deterministically. Each needs `tool` and a nonblank `model`. Each may set `effort`. With alternatives, the original tool joins the comparison only if its model is explicit. The tool must meet the requested access requirements. Low or unknown quota is advisory. See [shared quota](usage.md#shared-quota-and-usage). |
| `instructions` | Literal text or a project-relative text file such as `personas/cto.md`. Also available to humans. |
| `persona` | Agent folder containing `instructions.md` and optional text references. Choose either this or `instructions`. |
| `skills` | Project skill folder paths. Each needs `SKILL.md` and a unique folder name. |
| `mcp` | Names under `mcpServers` in the project’s `.mcp.json`. Review tool access before approval. |
| `stance` | Position to defend. Optional for discussion speakers and required for every debate speaker, including human advocates. Omit it for the lead and all other exchanges. |
| `icon` | Picture in the browser. Only for participants. See **Icons** below. |

**Lead.** Set `authority` to `moderate` for a nonbinding conclusion or `decide` for a binding decision. Select an existing role with `lead: {participant: cto, authority: decide}`. This form inherits the participant's configuration. For a separate lead use `authority` and an occupant, for example `lead: {human: true, authority: decide}`. A dedicated agent lead accepts `tool`, `model`, `effort`, `capacity_candidates` and `instructions`. A human lead can also have instructions.

**Icons.** `icon` accepts `analyst`, `architect`, `buyer`, `correctness`, `cto`, `delivery`, `designer`, `editor`, `expert`, `operations`, `product`, `reviewer`, `security`, `skeptic`, `support` or `tester`. It only changes the picture, never the participant's ID, instructions, prompt or tool. Agents are not told about it. A review can still continue from an earlier run that had other icons. Without `icon`, the browser uses the one that matches the participant's ID, then the mark of the tool if the ID names it, then the first letters. `design`, `tests`, `testing` and `reliability` match `designer`, `tester` and `operations`. A number at the end, as in `reviewer-2`, makes no difference. A small badge shows the tool.

**Synthesizer.** Define a separate human or agent using the same occupant settings as a dedicated lead. Omit `authority` and `participant`. Give it a nonempty `inputs` list. The default is `[goal, shared_turns, responses]`. For both dedicated leads and synthesizers, omit `persona`, `skills`, `mcp`, `stance` and `icon`.

Delphi and explicitly isolated writers must pass workspace isolation checks. For example, this synthesizer can use either of two explicit Claude Code models for a shared discussion.

```yaml
synthesizer:
  tool: claude
  model: claude-sonnet-5.6
  capacity_candidates:
    - {tool: claude, model: claude-opus-5.6}
  inputs: [shared_turns]
```

For Delphi, use the same `tool`, `model` and `capacity_candidates` fields on each AI respondent. Crossby can check the native Claude.ai login, the five-hour and weekly limits, and any applicable model cap. API keys, custom routes, spend-only readings and text-only usage cannot establish this quota. For a fixed isolated tool, omit `capacity_candidates`. A human synthesizer needs no tool or quota settings.

### Turn rules

| `exchange.type` | Speakers besides the lead | Schedule and visibility |
| --- | --- | --- |
| `independent` | 1 or more | One independent round. Speakers never see each other’s responses, even with shared visibility. |
| `consultation` | 1 | The lead asks questions of the sole expert and can close early. |
| `panel` | 2 or more | The lead selects one or more recipients per question. A question to several recipients counts once. The lead can close at any time. |
| `discussion` | 1 or more | Each speaker contributes once per round. Shared replies appear in the next round. |
| `debate` | 2 or more | Exactly three rounds. Set `visibility: shared` so advocates can read earlier arguments before rebuttal and closing. |
| `critique` | 2 or more | Supply one initial file. Set `reviser` to a participant other than the lead. At least one critic must remain. The reviser supplies a full replacement and reason, even when stopping early. |
| `delphi` | 2 or more | Private numeric estimates only. A round below `minimum` ends the exchange without publishing that round’s aggregate. |

- `visibility` defaults to `private`. Choose `shared` to let peers read earlier turns when scheduled. Private questions reach the selected recipients. Replies reach the lead. In a private critique, the reviser and any closing lead see all critiques and revision reasons. Critics see their own feedback and the next draft. Keep confidential details out of the draft itself. A published transcript can expose directed turns to the owner. Delphi always requires private visibility.
- `max_rounds` defaults to 4 and accepts positive integers. It limits questions in a consultation or panel, with a separate closing turn. Independent always uses one round. Debate defaults to 3 and requires exactly 3.
- Delphi’s `minimum` defaults to 3 and must be between 2 and the respondent count. Set it to 2 for two respondents. `statistic` defaults to `median` and also accepts `mean`. `precision` sets decimal places from 0–8 and defaults to 2. A small group can reveal individual estimates.

### Outputs

Each entry in `outputs` requires a `type` and a `source`. The `primary` flag defaults to `false`. Set `primary: true` on exactly one entry when requesting several. A single output is automatically primary.

| `source` | Allowed `type` values | Requirements |
| --- | --- | --- |
| `participants` | `responses`, `findings` | Unavailable for Delphi. Only `findings` can set `grouping: synthesizer`. |
| `lead` | `answer`, `decision` | Requires the lead’s final turn. A decision requires `authority: decide`. |
| `exchange` | `transcript`, `artifact`, `aggregate` | Artifact is exclusive to critique. Aggregate is exclusive to Delphi. A Delphi transcript contains only qualifying round aggregates. |
| `synthesizer` | `recommendation`, `summary`, `comparison`, `ideas`, `plan`, `document`, `custom` | One response supplies every authored section. Each must be nonempty text except for a typed custom result. |

Only one findings output can request `grouping`. Use an independent exchange or shared visibility and include `claims` in `synthesizer.inputs`. Each claim ID must appear exactly once. Each group takes its strongest member’s severity. If validation still fails after the allowed attempts, the report marks grouping partial, shows original findings and marks the accompanying authored sections missing.

For `custom`, define `fields` with 1–64 names and the same types as `parameters`. Field names start with a lowercase letter and contain up to 64 lowercase letters, digits or underscores. Only `custom` and `document` accept an optional `template` of up to 65,536 characters. Reference all declared fields and no others, for example `fields: {owner: string, days: integer}` with `template: "$owner needs $days days"`. Documents use `$body`. Use `$$` for a literal dollar sign.

### Synthesizer inputs

| Input | What it can supply |
| --- | --- |
| `goal` | The original question and parameters. |
| `material` | The captured files or diff. |
| `responses` | Independent participant responses. |
| `shared_turns` | Shared questions, replies, round contributions or critiques. Private directed turns are excluded. |
| `claims` | Findings available from an independent or shared exchange. |
| `verdict` | A lead’s explicit closing answer or decision. |
| `aggregate` | Qualifying Delphi statistics. |
| `artifact` | The latest accepted critique draft. |

For Delphi, select only `goal`, `material` and `aggregate`. Choose inputs that support the requested result. A private panel can supply `verdict` without revealing private replies. See [the chair and summary example](examples/chair-summary.yml).

### Reuse

Run `comitia check docs/examples/summary.yml --source RUN` from the checkout with the ID of a completed [shared discussion](examples/discussion.yml). The [summary recipe](examples/summary.yml) still declares participants and an exchange, but only the new synthesizer runs.

Use the original sealed run as the source. Ungrouped synthesis uses the original claims with dismissal status captured at check time. It receives no later author text. Grouped findings use the approved findings snapshot. A pending or queued human turn blocks reuse. A derived run cannot itself be a source. Omit new goals, materials, parameters and parameter declarations. Each requested input must appear in the original `reuse_inputs` and pass audience checks. To allow a later summary to see the original question, explicitly include `goal` in `reuse_inputs` **before** the first run.

For a different grouping, request grouped findings from an eligible review that allows reuse of `claims`. For extraction from a discussion without findings, keep the original roles, lead and exchange and request only ungrouped findings. Use [`--prior`](running.md#recovery-and-reuse) for a review of revised material.

## Recover a partial panel

Use `comitia resume RUN --check --json` for an optional preview of the remaining work. Once a tool is available again, use `comitia resume RUN` to retry known failures. Comitia keeps accepted turns, author decisions, attempt history and the sealed evidence used by earlier child runs. Only affected summaries refresh. Uncertain dispatches still offer a retry or skip choice.

Resume uses the captured material and checks only unfinished seats. Installed version changes appear in the report. A pending reply stays valid until answered or superseded. The worker waits while a reader holds the handoff lock.

For a new review with `--prior RUN` or `--prior last`, keep the role IDs, purpose, authority and exchange. The tool, model, effort and capacity candidates can change. Quote or deletion evidence may be short or repeated if it overlaps an edit in the same file or draft. Use `comitia close F3 --run RUN` or Close in the report to record an author resolution, separate from a verified vote. To take back your own close or dismissal, use `comitia reopen F3 --run RUN` or Reopen in the report.

## Rules that instructions cannot enforce

1. Identify roles independently of model names. A lead can have its own seat or explicitly use a participant. Count that person once, exclude them from the other seats and never infer authority from ordering. Even when a participant and the synthesizer use the same model, synthesis starts a fresh session with its own instructions and permitted inputs.
2. Require at least one output and exactly one primary when several are requested. Infer the only output as primary. Reject duplicate IDs, invalid sources, conflicting authority, missing authors and unused synthesizers before approval. A primary flag selects what to display first.
3. Resolve who can read each input and where it may flow. Limit prompts, workspaces, files, tools, extraction, retries, rendered results and saved-run reuse to the approved evidence. Carry restrictions through derived text. Shared turns may contain information relayed by a lead. Visibility controls delivery and cannot promise semantic secrecy or human forgetfulness.
4. Show roles, access, provider exposure, session bounds, retries, human waits, outputs and data flows in the plan. Bind approval to that plan. If isolation cannot be enforced, refuse the configuration. An instruction to ignore sensitive material provides no isolation.
5. Commit direct records before optional synthesis. Keep the source run, turn IDs, actual author, input references, policy, attempt and validation outcome for every result. Check references and structure programmatically. Neutrality, correctness and faithful paraphrase still require judgment.
6. Check each claim and named section independently. Keep valid fragments provisional if a repair fails. The report names the gaps. A complete repair replaces provisional data. Direct records remain available.
7. When grouping and prose are requested together, propose groups by claim reference in the same response. Comitia rejects missing, repeated or unknown claims and incorrect severity. The original findings remain in the ledger even when grouping fails. Prose may cite stable claim references. It cannot assign finding IDs or resolve findings.

## Why one synthesizer, and where it stops working

One synthesizer makes a recommendation and its action plan easier to keep consistent. A single request can avoid rereading the same material. Long outputs, coupled retries and competing objectives can erase that saving. One author cannot independently audit its own recommendation. A private record cannot become a public brief simply by asking for discretion.

The synthesizer should distinguish facts from proposals, retain stated constraints across sections and identify missing facts before recommending action. For plans and recommendations, Comitia warns the owner at approval and in the report when the synthesizer’s inputs omit a supplied goal or material. This check uses input categories. It cannot establish whether the responses repeat every relevant constraint. The warning never enters the synthesizer’s prompt.

For another synthesizer or narrower evidence, start a new approved run over a permitted projection of the **same sealed exchange**. Bind the parent and projection by digest. Give the new synthesizer no implicit access to the original workspace, private transcript, earlier authored outputs or live participants. Reject a view that cannot be constructed safely. A second session with the same model can share its biases. A human already exposed to private inputs cannot serve as a blind reviewer.

This costs an extra operation and gives the two outputs separate completion states. Reconsider multiple synthesizers inside a recipe if the common job becomes delivering two independently authored assessments together with coordinated success or failure. V2 omits per-output synthesizer overrides, output dependency graphs and a general approval workflow for documents.
