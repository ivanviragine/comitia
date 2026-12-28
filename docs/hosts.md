# Host setup and approvals

[Install Comitia](../README.md#first-run) and run commands in your project root.
The **host** is the tool that starts Comitia. The **participants** are the people
and tools named in the recipe. If Codex starts a review with Claude as a reviewer,
Codex is the host.

## Choose who approves

Set `approval: host`, `approval: strict` or `approval: none` in `.comitia.yml`.
A recipe can raise the requirement. Resuming a run or reusing its evidence
preserves any stricter approval already applied.

| Effective policy | Your interactive terminal | Command started by a coding agent |
| --- | --- | --- |
| `host` (default) | Comitia asks for confirmation. | Comitia accepts the host’s permission decision, which may be automatic. Grok Build is an exception. |
| `strict` | Comitia asks for confirmation. | Comitia verifies a supported host’s explicit approval path. If it cannot verify the path, it refuses the action. |
| `none` | Comitia skips its confirmation prompt. | Comitia allows unattended execution. The host can still block a command. |

These policies apply to starting and resuming runs, dismissing findings and
approving posts. A terminal run shows the checked plan again before asking for approval. The
prompt and preview use stderr when it is a terminal. If stderr is redirected,
text commands use the interactive stdout instead. Keep stderr on the terminal
for interactive `--json` approval. You can redirect stdout to a file and still
review and approve the command on stderr.

A plan preview starts no participants. A post preview sends
nothing. A noninteractive process outside a coding agent needs an approval
path to execute a checked plan under `host` or `strict`.

On native Windows, open Command Prompt or PowerShell from Explorer or the packaged
Windows Terminal (including Preview). Comitia checks the process chain and requires interactive input and
output before offering a terminal prompt. A coding agent marker, an unknown
launcher or a break in the chain prevents that prompt. Comitia applies this test when forecasting a strict run during `check`.
The local browser requires a terminal on stdout to grant interactive approval,
since that stream carries the private URL.

For agent-launched commands on native Windows, Comitia checks the process
tree for Antigravity CLI (`agy.exe`) or Cursor CLI (`cursor-agent.exe`) on
PATH. The executable must match the first installation on PATH and be
outside the project. Comitia also recognizes Cursor's launcher and JavaScript entry point in its
per-user installation. An open desktop editor or a generic Node process
does not identify a CLI host. Strict approval still requires the host's
hook, a plain `comitia` invocation and readable session settings. If the
host cannot be verified, use your own terminal.

If Comitia cannot read the parent process and finds no recognized agent or
Claude Code or Codex session marker, it cannot establish who approved a command.
A generic `AI_AGENT` flag alone cannot identify a permission flow.
Under `host`, the command stops before launch and a browser started
in that environment cannot approve a run. Use a terminal with readable
process information or a recognized coding host.

## Configure host approvals

For the skill alone, use `comitia setup --skill-only --host codex`, replacing
`codex` with your host, or omit `--host` for all hosts. This preserves existing
edits and leaves permissions and hooks alone. Use `--skill-only --force` to
replace an edited skill deliberately.

**Back up local edits before full setup.** `comitia setup` can replace the
Claude and shared skills without prompting. It configures Claude Code and
checks for the other installed hosts. Limit full setup to one host with
`--host`. Codex, Antigravity and Cursor share `.agents/skills/discuss/SKILL.md`,
so targeting one can update the skill for all three.

Full setup reads the **project** policy. If you need a host to approve a
strict recipe, set `approval: strict` in the project before running setup.
A later change of policy leaves installed rules and hooks in place. Under
`strict`, put `comitia` on PATH and run the printed command on its own.
A wrapper or an inline variable assignment can prevent a host rule from
recognizing the command.

## Browser approvals

Start `comitia ui` in a recognized interactive terminal to approve plans under
any policy. Keep the printed URL private. Anyone using that page can act
through your signed-in tools within the page’s permissions.

- **Host** allows approval on a page started by a coding agent, except under
  Grok Build. The host permits launching the page. It may never see a separate
  shell command for each run.
- **Strict** requires a page started from your own terminal, even if only the
  recipe or an earlier run requires it. A page started by an agent can show the
  plan but cannot approve it. Start a fresh page yourself and check the plan again.
- **None** permits approval from the page regardless of who started it.
  Selecting **Show the plan** still leaves execution to **Approve and run**.

## From Claude Code

`comitia setup --host claude` installs `.claude/skills/discuss/SKILL.md`.
Under every policy it updates `.claude/settings.json` to allow `check`,
`status`, `report`, `runs` and `note` and exclude Comitia from the Claude
Code sandbox. Claude Code may ask you to trust the project first.

For `strict`, full setup also adds ask rules for `run`, `dismiss`, `post`
and `resume` and a hook to stop wrapped commands.

## From Codex

With `host`, Comitia follows Codex’s permission settings. You can use the
CLI, IDE extension or desktop app. The verified hook and dedicated CLI
session below are specific to **strict** approval.

1. With `approval: strict` in the project, run `comitia setup --host codex`.
   Setup writes prompt rules for `run`, `dismiss`, `post` and `resume` in
   `~/.codex/rules/comitia.rules` and a hook in `~/.codex/hooks.json`.
   If you set `CODEX_HOME`, setup uses that directory instead.
2. Start `codex --no-daemon`. Open `/hooks` and trust Comitia’s hook.
   Comitia cannot verify how a session under the shared background server
   was started. This includes IDE and desktop sessions. For those sessions,
   use your own terminal to run the printed command or start the browser.
3. Use the exact checked command. Comitia checks the loaded rules with
   `codex execpolicy check` and checks that Codex would run the trusted hook.
   A prompt rule takes precedence over an allow rule. Codex may send approval
   to its automatic reviewer if you configured `approvals_reviewer = "auto_review"`.
   The run records approval through Codex.

Avoid command-line overrides in a strict session. Comitia refuses configuration
flags such as `-c`, `--enable`, `--disable`, `--ignore-rules`, `--ignore-user-config`,
`-a`, profiles that change approval settings, and permission bypasses.
A resumed conversation can retain an earlier approval setting. If
`codex resume --no-daemon` turns down commands without asking, check
`/permissions` and choose **Ask for approval**.

A sandbox can prevent writing run records or reaching a provider. Use the
host’s approval path for the exact command if it permits access, or run
the checked plan in your own terminal. A blocked participant can leave a
partial result.

## From Antigravity

`comitia setup --host antigravity` targets the Antigravity CLI (`agy`).
For `strict` it adds a hook to `~/.gemini/config/hooks.json` so the first
command is covered when Antigravity starts. The hook requests approval for
`run`, `dismiss`, `post` and `resume` and stops wrapped commands.
Comitia checks that the hook is active for each shell tool and that no other
hook uses its name. It refuses strict approval under `--dangerously-skip-permissions`
or `--settings`.

## From Cursor

`comitia setup --host cursor` targets Cursor CLI. For `strict` it adds a hook
in `~/.cursor/hooks.json` to request approval for `run`, `dismiss`, `post`
and `resume` and stop wrapped commands. Cursor can route that prompt to you or
its automatic reviewer. Comitia refuses strict approval with `--force`,
`--yolo`, Run Everything (`approvalMode: unrestricted`), or matching allow
rules in `~/.cursor/cli-config.json` or the project’s `.cursor/cli.json`.

## From Grok Build

`comitia setup --host grok` installs `.grok/skills/discuss/SKILL.md` and keeps
a differing copy. Grok Build can participate in recipes. For `host` or `strict`
approval, run the checked command or start the browser in your own terminal.
