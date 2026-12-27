# Host setup and approvals

[Install Comitia](../README.md#first-run) first. Run commands in your project root.

## Configure host approvals

Run `comitia setup --host claude` to configure Claude Code’s read-only commands
and sandbox exclusion as well as installing the skill. If you choose
`approval: strict`, run `comitia setup --host YOUR_HOST` to add the approval
rules or hooks for that host. Strict mode expects the plain `comitia run`
command on PATH. Claude Code may ask you to trust the project before it loads
its settings.

## From Codex

`comitia setup` installs the `discuss` skill for Codex in `.agents/skills`.
Under `approval: strict`, it adds a rule in `~/.codex/rules/comitia.rules` that makes Codex ask
before every `comitia run`, `dismiss`, `post` and `resume`
(a `prompt` rule wins over any `allow`), and comitia's hook in
`~/.codex/hooks.json`, which stops a wrapped one. Codex runs a new hook only once
you trust it, so open `/hooks` in Codex and trust comitia's.

Under Codex, a run counts as approved when it passes through Codex's own
approval path, whoever your Codex settings send that to: you, or Codex's
automatic reviewer if you set `approvals_reviewer = "auto_review"`. That is a
choice you made in Codex, so comitia follows it, and the run records that it
was approved through Codex. Before counting on it, comitia asks Codex itself
(`codex execpolicy check`) whether the rules Codex loads (yours, and a trusted
project's) make it ask for the command as you gave it, and asks Codex's app
server whether it would run the hook, enabled and trusted. comitia counts on
your Codex configuration as written, so a Codex started with configuration on
its command line (`-c`, `--enable`, `--disable`, `--ignore-rules`,
`--ignore-user-config`, `-a`, or a profile that changes its rules, hooks or
approvals) is refused, as is one started with
`--dangerously-bypass-approvals-and-sandbox`, which skips its approvals.

comitia reads those from the command line of the Codex session it runs
under, so start that session with `codex --no-daemon`. A plain `codex` runs
its sessions in Codex's shared background server (`codex app-server`), which
also runs the sessions of Codex's IDE extension and desktop app. Under that
server, comitia cannot see how a session was started, so it refuses.

Codex keeps each conversation's approval setting with the conversation. With
the automatic reviewer on, the background server can give a conversation a
setting that turns down every command a rule asks about, without asking anyone,
and `codex resume --no-daemon` carries that setting over. comitia reads the
setting from the conversation's log and says so before the run. To change it,
type `/permissions` in Codex and choose "Ask for approval".

Inside Codex's sandbox comitia cannot write its records, and the tools it
starts cannot reach their companies, so Codex asks to run it outside the
sandbox, and that request takes the same approval path. A command with a
variable set in front (`COMITIA_HOME=... comitia run`) is refused like a
wrapped one: Codex's rules may not see the start of it.

If the host keeps the command in a sandbox that blocks a child Codex process,
that participant can fail and the report shows the partial result. Use Codex’s
normal approval prompt for the exact previewed command, or start the same
recipe from Claude Code or your terminal if your host policy permits it.

## From Antigravity

`comitia setup` installs the `discuss` skill for Antigravity CLI (`agy`) in
`.agents/skills`. Under `approval: strict`, it adds a hook in
`~/.gemini/config/hooks.json`, the hooks file Antigravity reads as it starts (a
project's `.agents/hooks.json` loads only once a session is under way, too late
for its first command). The hook makes Antigravity always ask you before every
`comitia run`, `dismiss`, `post` and `resume`, in any mode
and whatever you answered "always allow" to before, and it stops a wrapped one.
Before counting on that prompt, comitia checks that the hook is there and on,
for each tool Antigravity runs a shell command with, and that nothing else
names a hook `comitia`. An Antigravity started with
`--dangerously-skip-permissions` (which runs every command unasked, past the
hook's question) or with `--settings` is refused.

## From legacy Cursor

`comitia setup` installs the `discuss` skill for Cursor CLI in
`.agents/skills`. Under `approval: strict`, it adds a hook in
`~/.cursor/hooks.json`, which makes Cursor ask before every `comitia run`,
`dismiss`, `post` and `resume` and stops a wrapped one. As
for Cursor, the question goes down the approval path you set: you, or Cursor's
auto-review. A Cursor started with `--force` or `--yolo`, or set to Run
Everything (`approvalMode: unrestricted`), runs every command not refused
outright, past the hook's question, and is refused; so is one whose settings
(`~/.cursor/cli-config.json`, a project's `.cursor/cli.json`) allow `comitia`
commands.

## From Grok Build

`comitia setup --host grok` installs the discussion skill in `.grok/skills`.
Grok Build can participate in recipes. For actions that require host approval,
use a terminal or approve them from a Comitia page started in your own terminal.
