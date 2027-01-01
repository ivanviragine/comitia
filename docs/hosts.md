# Set up the discuss skill

Run `comitia setup --preview` to see the skill files Comitia would write. Run `comitia setup` to install them. An existing customized copy stays in place unless you add `--force`. Use `--host NAME` to choose one tool.

Both commands include Crossby's local prerequisite checks. Choose **Setup → Check prerequisites** in the browser for a read-only check, or use `comitia setup --check` in a terminal. Add `--accounts` to the terminal check to query sign-in signals. Using `--accounts` alone with `setup` also installs the skills. A missing tool, login or compatible Crossby checker leaves skill installation available. The browser installs only the Claude Code skill.

For automation, `comitia setup --check --json` prints the report directly. A completed inspection returns zero even when individual features are blocked. Inspect each entry under `features` for its `state` and `detail`. When the check itself fails, the command returns 1 and the JSON has an `error`. Preview and installation add a `prerequisites` field to their existing JSON. Legacy rule removal skips diagnostics.

| Host | Project skill |
| --- | --- |
| `claude` | `.claude/skills/discuss/SKILL.md` |
| `codex`, `antigravity`, `cursor` | `.agents/skills/discuss/SKILL.md` |
| `grok` | `.grok/skills/discuss/SKILL.md` |

Skill installation is optional. You can start with `comitia run second-opinion --goal "Which assumption matters?"`. Use `comitia check` with the same arguments if you want to preview the plan first.

## Use the skill

The host that runs `discuss` can differ from the participants. For example,
a Codex session can run a Claude recipe if the host can execute `comitia` and
`claude` has access. Preview project writes with `comitia setup --preview`.
Use `comitia setup --host codex` for just that host or omit `--host` for all.
Edited copies stay in place unless you use `--force`. The browser's Setup
action targets Claude Code only.

Reload the host. In Codex use `$discuss`. In Claude Code or Antigravity CLI use
`/discuss`. Try “Have two people challenge the rollout plan in decision.md.
Show me the plan before running it.”

## Browser approvals

Start `comitia ui` from the project and keep the printed address private. Sending a message or choosing **Run now** starts the agents directly. To ask once before each run, resume or chat message, put `approval: strict` in `.comitia.yml` or the recipe. Use the page or a terminal for that confirmation. For JSON output, keep stderr connected to the terminal.

By default, `approval: none` runs directly. Older `approval: host` settings work the same way. Comitia leaves each tool’s own permissions in effect.

## Retire old rules

Earlier versions of setup could add rules and hooks. Check what remains with `comitia setup --remove-rules --preview`. Then use `comitia setup --remove-rules` to remove matching entries. Add `--host claude` or another host to limit the changes.

Claude Code settings are project-local. Codex, Antigravity and Cursor hooks and Codex rules are user-wide. Customized rules and unrelated entries stay in place. The old `comitia hook` command continues to accept calls during migration.
