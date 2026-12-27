# One recipe, one optional synthesizer

**Comitia v2.** Recipes use the same contract across the CLI, Python and the browser.

A recipe defines how a group works together and what the caller gets back. A run binds a goal, material, or both, plus any declared parameters. Inputs and policies surround five concepts.

| Concept | Question | Responsibility |
| --- | --- | --- |
| Participants | Who contributes? | Named roles occupied by humans or agents. Each owns its statements and evidence. |
| Exchange | How do they interact? | Turn order, audience, feedback, stopping, and the record of what happened. |
| Lead | Who guides or decides? | An optional moderator directs the exchange. A deciding lead also owns the verdict. |
| Synthesizer | Who writes after the exchange? | One optional author with instructions and one permitted set of inputs. |
| Outputs | What comes back? | Named outputs, their source, structure, and primary result. |

## Example · advice, minutes and next steps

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

Save as `recipes/advice-panel.yml` and run `comitia check advice-panel --goal "Should we expand the rollout?"`. This example uses Claude Code for the synthesizer because its workspace must block outside reads. Verify the installed tool in preflight.

The moderator controls questions. Comitia records committed turns. A fresh synthesizer gets the approved goal and shared turns and returns three named sections together. The recommendation is advice. The minutes are the same synthesizer's account and may reflect its judgment. The transcript gives the caller the underlying record within their access. Markdown, HTML and JSON render those same results without new calls.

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

| Exchange type | Use it when | Who steers and what is preserved |
| --- | --- | --- |
| Independent | First opinions must be separate. | No lead. Each participant responds without peer replies. |
| Consultation | One person or agent needs follow-up questions with one expert. | A lead questions one other role and can close with an answer. |
| Panel | A chair chooses whom to consult. | A lead directs at least two other roles. Private replies go to the chair. Shared replies become available to peers. |
| Discussion | Participants should respond to peers over rounds. | Round rules or a facilitator govern turns. Preserve replies and disagreements. |
| Debate | Positions require a fair hearing and rebuttal. | Assign stances explicitly and preserve openings, rebuttals and closings. A verdict needs an explicit decider. |
| Critique | A draft should improve through feedback. | Name the reviser. Record versions, critiques and the accepted revision. |
| Delphi | Estimates should evolve after anonymous feedback. | Give each round the approved aggregate without peer identities. Keep individual estimates restricted. |

Use shared mechanics for exchange types. A new subject, persona or document format needs no new exchange protocol.

## Rules that instructions cannot enforce

1. Identify roles independently of model names. A lead can have its own seat or explicitly use a participant. Count that person once, exclude them from the other seats and never infer authority from ordering. Reusing a model for synthesis gives it a fresh session without inherited tools, credentials, persona or memory.
2. Require at least one output and exactly one primary when several are requested. Infer the only output as primary. Reject duplicate IDs, invalid sources, conflicting authority, missing authors and unused synthesizers before approval. A primary flag selects what to display first.
3. Resolve who can read each input and where it may flow. Limit prompts, workspaces, files, tools, extraction, retries, rendered results and saved-run reuse to the approved evidence. Carry restrictions through derived text. Shared turns may contain information relayed by a lead. Visibility controls delivery and cannot promise semantic secrecy or human forgetfulness.
4. Show roles, access, provider exposure, session bounds, retries, human waits, outputs and data flows in the plan. Bind approval to that plan. If isolation cannot be enforced, refuse the configuration. An instruction to ignore sensitive material provides no isolation.
5. Commit direct records before optional synthesis. Keep the source run, turn IDs, actual author, input references, policy, attempt and validation outcome for every result. Check references and structure programmatically. Neutrality, correctness and faithful paraphrase still require judgment.
6. Treat the authored set as one unit. An invalid section invalidates the attempted set. Keep attempts restricted and never mix sections from different retries. Stop when the budget is exhausted. Reuse committed exchange records on retry. Changing the synthesizer, view or instructions requires a new plan.
7. When grouping and prose are requested together, propose groups by claim reference in the same response. Comitia verifies coverage and severity, restores omitted claims and owns the tracking ledger. Prose may cite stable claim references. It cannot assign finding IDs or resolve findings.

## Why one synthesizer, and where it stops working

One synthesizer makes a recommendation and its action plan easier to keep consistent. A single request can avoid rereading the same material. Long outputs, coupled retries and competing objectives can erase that saving. One author cannot independently audit its own recommendation. A private record cannot become a public brief simply by asking for discretion.

The synthesizer should distinguish facts from proposals, retain stated constraints across sections and identify missing facts before recommending action. For plans and recommendations, Comitia warns the owner at approval and in the report when the synthesizer’s inputs omit a supplied goal or material. This check uses input categories. It cannot establish whether the responses repeat every relevant constraint. The warning never enters the synthesizer’s prompt.

For another synthesizer or narrower evidence, start a new approved run over a permitted projection of the **same sealed exchange**. Bind the parent and projection by digest. Give the new synthesizer no implicit access to the original workspace, private transcript, earlier authored outputs or live participants. Reject a view that cannot be constructed safely. A second session with the same model can share its biases. A human already exposed to private inputs cannot serve as a blind reviewer.

This costs an extra operation and gives the two outputs separate completion states. Reconsider multiple synthesizers inside a recipe if the common job becomes delivering two independently authored assessments together with coordinated success or failure. V2 omits per-output synthesizer overrides, output dependency graphs and a general approval workflow for documents.
