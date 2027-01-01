# Set up the discuss skill

Run `comitia setup --preview` to see the skill files Comitia would write. Run `comitia setup` to install them. An existing customized copy stays in place unless you add `--force`. Use `--host NAME` to choose one tool.

| Host | Project skill |
| --- | --- |
| `claude` | `.claude/skills/discuss/SKILL.md` |
| `codex`, `antigravity`, `cursor` | `.agents/skills/discuss/SKILL.md` |
| `grok` | `.grok/skills/discuss/SKILL.md` |

Skill installation is optional. You can start with `comitia run second-opinion --goal "Which assumption matters?"`. Use `comitia check` with the same arguments if you want to preview the plan first.

## Browser approvals

Start `comitia ui` from the project and keep the printed address private. Sending a message or choosing **Run now** starts the agents directly. To ask once before each run, resume or chat message, put `approval: strict` in `.comitia.yml` or the recipe. Use the page or a terminal for that confirmation. For JSON output, keep stderr connected to the terminal.

By default, `approval: none` runs directly. Older `approval: host` settings work the same way. Comitia leaves each tool’s own permissions in effect.

## Retire old rules

Earlier versions of setup could add rules and hooks. Check what remains with `comitia setup --remove-rules --preview`. Then use `comitia setup --remove-rules` to remove matching entries. Add `--host claude` or another host to limit the changes.

Claude Code settings are project-local. Codex, Antigravity and Cursor hooks and Codex rules are user-wide. Customized rules and unrelated entries stay in place. The old `comitia hook` command continues to accept calls during migration.
