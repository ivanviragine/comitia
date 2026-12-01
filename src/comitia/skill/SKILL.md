---
name: discuss
description: >
  Run a Comitia consultation or panel when the user wants multiple AI participants
  to critique a draft, compare options, or debate a decision. Also use for following
  up on findings from an earlier Comitia run.
---

Comitia runs through the user's configured coding-agent CLIs, powered by Crossby.
`comitia` runs a recipe: read-only AI participants review the material, each on
its own (`answers`), or in a discussion where a lead questions one other
(`consultation`) or several (`panel`); a report gives every finding an ID that
lasts from run to run. Every command takes `--json`.

If `comitia` is unavailable in the host, tell the user to install it with
`uv tool install comitia`, make the executable available on the host's PATH,
and reload the session.

1. Pick the recipe. `comitia recipe list` shows the user's recipes and the
   starters. If none fits the request (other participants, another job), write
   one: `comitia recipe new NAME --from prd-review`, then edit
   `recipes/NAME.yml`. Set a `model` for cursor, copilot and opencode. For a
   lead questioning a critic start from `deep-review`; for advocates arguing a
   decision, `decision-debate`.
2. Run `comitia check RECIPE --material FILE` (for a code review, `--pr NUMBER`
   or `--diff main...HEAD` instead) and show the user the plan it prints, whole: who takes part, which companies the material reaches, what
   each can read. If the plan is refused, say why and stop or fix the recipe.
   Stop at the preview if the user has only requested a plan.
3. Start the run with the exact command `check` printed
   (`comitia run RECIPE --material FILE --plan ID`), using your own background
   tool; it returns when the run ends, so do not poll. The host's own permission
   flow approves it, as for any command you run; under `approval: strict` only
   the user's own prompt counts. Run it on its own, starting with `comitia`,
   never wrapped (`env`, `sh -c`, `uv run`, `python -m`) or with a variable set
   in front (`NAME=value comitia run`): the host asks only about the plain
   command. Never approve it yourself, never work around a refusal, and never
   change the command after the plan was shown.
   To check a revision again, add `--prior last` (or a run number) to both
   `check` and `run`.
4. When it ends, print what `run` printed: the findings with their IDs, the
   open disagreements, the verdicts on earlier findings, and any failure shown
   at the top. Give the `report.html` path. `comitia report` prints it again.
5. Asked to address findings, edit the material finding by finding. After each
   one, record what you did: `comitia note F3 --text "what changed"` (several
   findings with one note: `comitia note F3 F4 --text "..."`). A note
   is a claim, not proof: never say a finding is fixed. Only the next check
   decides, from evidence in the revised text.
6. Never dismiss a finding on your own. If the user rejects one, run
   `comitia dismiss F3 --note "their reason"`; the host's permission flow
   approves it, as a run. If they reject several for one reason, name them all
   in one command (`comitia dismiss F3 F4 F7 --note "their reason"`); for
   different reasons, write one `ID: reason` line each to a file and run
   `comitia dismiss --from-file FILE`. Either is approved once, for all of them.

7. Asked to post findings on the pull request that was reviewed, run
   `comitia post` (add `--finding F1 --finding F3` to send only some). It
   shows exactly what would be posted, and the host's permission flow approves
   it, as a run. Never post findings any other way, such as with `gh` yourself.
   `comitia post --markdown` only prints them.

8. If a run stopped or failed before its report, offer to resume it: run
   `comitia resume RUN --check` and show the user what it prints (what it
   keeps, what it runs, the most sessions), then run `comitia resume RUN` with
   your own background tool. It is approved as a run.

9. Asked to make a report of an earlier `crossby converse` consultation, run
   `comitia import-journal JOURNAL --material FILE --check` with the file it
   discussed, show the plan, then run the command it prints with your own
   background tool; it is approved as a run.

If `run` says nothing can ask the user (under `approval: strict`), tell them to
run `comitia setup` once in this project, or to run the command themselves in a
terminal.

If you run commands in a sandbox and comitia says it is not allowed to use a
file, or that it runs inside the sandbox, ask to run the same command outside
the sandbox, every comitia command, `check` too. Never point `COMITIA_HOME`
anywhere else to get around it: a plan checked that way cannot be run.

If the host turns a comitia command down without asking the user, pass on what
it said and stop. Under Codex, a conversation that turns down what its rules ask
about needs the user to type `/permissions` and choose "Ask for approval".
