# Comitia

**Get your AI tools to discuss it before you decide.**

https://github.com/user-attachments/assets/b8b76e97-05fe-4b5e-aaf3-c0b3f549b02b

<p align="center"><sub>The real app and commands on a sample project. The AI answers are scripted, and waiting time and output are shortened.</sub></p>

Ask one AI a hard question and you get one confident answer. Ask a second one and it may say the opposite. Then you're copying answers from window to window to find out why.

Comitia puts them in one conversation. They answer side by side, read each other's answers and tell you where they disagree. You can step in at any point, and the decision stays yours.

Claude Code · Codex CLI · Antigravity CLI · Cursor · Grok Build

## How it works

1. **Ask.** Write one question and pick who answers. Attach files, a pull request or a Git range if they need to see them.
2. **Discuss.** Press **Reply to each other**, **Where do you disagree?** or **Sum up**, or write your own message. Send it to everyone or to one of them.
3. **Decide.** Write down what you decided. Comitia saves it with the whole conversation, so you can come back to why.

The agents can read your project. Comitia blocks them from editing files or changing them through a shell. [Access and providers](https://github.com/ivanviragine/comitia/blob/main/docs/running.md#access-and-providers)

## First run

[Install all four tools](https://github.com/ivanviragine/crossby/blob/main/docs/install.md#install-the-four-commands-together) · [Copy the suite install prompt](https://github.com/ivanviragine/crossby/blob/main/docs/install.md#install-with-an-assistant) · [AI CLI downloads and sign-in](https://github.com/ivanviragine/crossby/blob/main/docs/install.md#choose-an-ai-cli)

For Comitia alone, use **Python 3.11+** and [uv](https://docs.astral.sh/uv/getting-started/installation/). Start in your project folder.

```sh
uv tool install comitia
comitia setup --check
comitia ui
```

**Before signing in**, you can open the browser, edit recipes, read saved reports, install the `discuss` skill and [run a human-only discussion](https://github.com/ivanviragine/comitia/blob/main/docs/setup.md#choose-a-recipe-you-can-run).

**For AI chat**, sign in to one supported CLI. **For a recipe**, sign in to every tool it uses. Run `comitia recipe list --details` to see what's missing. For example, `plan-codex` uses only Codex, while `prd-review` needs both Claude Code and Antigravity CLI.

Preview a document review with Codex by replacing `docs/prd.md` with a file in your project. The check sends nothing to a model. Run the review only when you're ready to use your quota.

```sh
comitia check plan-codex --material docs/prd.md
comitia run plan-codex --material docs/prd.md
```

[Sign-in, requirements and platforms](https://github.com/ivanviragine/comitia/blob/main/docs/setup.md) · [Upgrading from 0.x](#upgrading-from-0x)

To install from a checkout instead, run `uv tool install .` in it.

<details>
<summary>Ask a coding assistant to install Comitia</summary>

```text
Set up Comitia for this project. Check my OS, uv, PATH and existing installs.
Show the plan and ask before changes. If Comitia is missing, install it
with uv tool install comitia after approval.
Run comitia --version, comitia setup --check and comitia recipe list --details.
Explain which features work now. Ask which recipe I want, then show official
install and sign-in steps for each missing CLI. Let me sign in privately.
If I want the discuss skill, replace codex with my chosen host and run
comitia setup --host codex --preview. Get my approval before removing --preview.
Ask separately before querying accounts, sending material or calling models.
```

</details>

## What you can do with it

| You want to | Run |
| --- | --- |
| Chat with several AI tools at once | `comitia ui` |
| Find the gaps in a PRD, spec or plan | `comitia run prd-review --material docs/prd.md` |
| Check that your edits fixed them | `comitia run prd-review --material docs/prd.md --prior last` |
| Hear both sides of a proposal, then a verdict | `comitia run decision-debate --goal "Move our job queue to Postgres"` |
| Get one second opinion | `comitia run second-opinion --goal "What assumption should we test first?"` |
| Turn two views into one short document | `comitia run brief --goal "Our options for offline access"` |
| Review a pull request | `comitia run pr-review --pr 123` |
| Preview findings as a PR review, then post it | `comitia post last` |
| See who takes part and what they can read, before any AI is called | `comitia check prd-review --material docs/prd.md` |
| Read the last result | `comitia report last` |
| Pick up a run that stopped | `comitia resume 7` |

For code review where every finding is challenged before you see it, try [Magoo](https://github.com/ivanviragine/magoo-pr).

## Check a PRD before anyone builds it

<p align="center">
  <img src="https://raw.githubusercontent.com/ivanviragine/comitia/main/docs/web-experience/findings.png" alt="Three findings on a plan in Comitia. The first is a blocker, with its explanation, the quoted passage, and buttons to add a note, close or dismiss it." width="720" />
</p>

`prd-review` gives your document to two AI tools that can't see each other's answers. You get one list, blockers first, with the sentence each finding is about.

Fix the document and check it again. Findings keep their number, so you can see that F1 is resolved and F2 is still open. Dismiss one and it stays dismissed. [Work with findings](https://github.com/ivanviragine/comitia/blob/main/docs/web-experience/WALKTHROUGH.md#work-through-findings)

## Pick the kind of discussion

| Kind | Good for |
| --- | --- |
| Independent | Separate opinions that don't influence each other |
| Consultation | Follow-up questions to one expert |
| Panel | A chair who picks who to ask next |
| Discussion | Building on each other's ideas over a few rounds |
| Debate | Two sides with assigned positions: opening, rebuttal and closing |
| Critique | Improving one draft, version by version |
| Delphi | Private estimates, where only the average or median is shared |

People can take any seat. Chair a panel yourself, add a colleague's estimate to two from AI, or run a discussion with no AI at all. [How each kind works](https://github.com/ivanviragine/comitia/blob/main/docs/recipes.md#exchange-types)

**Nobody decides by accident.** A summary is never passed off as a verdict. Only a person or agent you name as the deciding lead can make the decision, and Comitia keeps their exact words.

## Ask inside your coding agent

```sh
comitia setup
```

This adds a `discuss` skill for all supported hosts in your project. Then type `/discuss` in Claude Code or Antigravity CLI, or `$discuss` in Codex, and say what you need:

```text
/discuss Debate it: should we ship on Friday?
```

Add `--host claude` to set up one tool, or `--preview` to see the files first. [Skill setup](https://github.com/ivanviragine/comitia/blob/main/docs/hosts.md)

## Save how you like to decide

Start from one of the 13 built-in recipes, or write your own in the browser or in YAML. Save this one as `recipes/advice.yml`. One analyst answers, then a fresh session writes a recommendation and a plan.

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

```sh
comitia run advice --goal "Where should we test first?"
```

[Built-in recipes](https://github.com/ivanviragine/comitia/blob/main/docs/recipes.md#choose-a-built-in-recipe) · [Write your own](https://github.com/ivanviragine/comitia/blob/main/docs/recipes.md#write-your-own-recipe) · [YAML reference](https://github.com/ivanviragine/comitia/blob/main/docs/recipes.md#yaml-reference)

## Before a run starts

`comitia run` starts right away and uses your accounts. To see the plan first, use `comitia check` with the same options. It shows who takes part, which companies receive your material, what each one can read and the most sessions it can use. To be asked every time, put `approval: strict` in `.comitia.yml`.

Runs are saved in `~/.comitia` on your computer. They include what you attached, so treat that folder as private.

## Documentation

| Guide | What's in it |
| --- | --- |
| [Setup](https://github.com/ivanviragine/comitia/blob/main/docs/setup.md) | Requirements, sign-in, which tools each recipe needs, platforms |
| [Browser](https://github.com/ivanviragine/comitia/blob/main/docs/web-experience/WALKTHROUGH.md) | Chats, panels, findings and the recipe builder |
| [Running and following up](https://github.com/ivanviragine/comitia/blob/main/docs/running.md) | Commands, access, resuming, rechecks, findings and posting |
| [Recipes](https://github.com/ivanviragine/comitia/blob/main/docs/recipes.md) | Built-in recipes, writing your own and the YAML reference |
| [Coding agents](https://github.com/ivanviragine/comitia/blob/main/docs/hosts.md) | The `discuss` skill and approvals |
| [Quota and usage](https://github.com/ivanviragine/comitia/blob/main/docs/usage.md) | Choosing models by quota, tokens and costs |
| [Python and integrations](https://github.com/ivanviragine/comitia/blob/main/docs/integrations.md) | Using Comitia from your own code |
| [Releases](https://github.com/ivanviragine/comitia/blob/main/docs/releases.md) | Versions and compatibility |

Comitia works with [Crossby](https://github.com/ivanviragine/crossby), which runs the AI tools, [Magoo](https://github.com/ivanviragine/magoo-pr) for code review and [WADE](https://github.com/ivanviragine/wade) for taking a task to a pull request. [Set up all four](https://github.com/ivanviragine/crossby#set-up-all-four-tools)

## Upgrading from 0.x

Back up your recipes, settings and skills before you upgrade. Version 2 uses a new recipe format, and a leftover `panels:` block in `.comitia.yml` now causes an error. Your old runs stay on disk. [Upgrade steps](https://github.com/ivanviragine/comitia/blob/main/docs/upgrading.md)

## Contributing

See [Contributing](https://github.com/ivanviragine/comitia/blob/main/CONTRIBUTING.md) for the checks and tests. Comitia is [MIT licensed](https://github.com/ivanviragine/comitia/blob/main/LICENSE).
