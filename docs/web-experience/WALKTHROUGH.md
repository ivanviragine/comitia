# Use Comitia in a browser

Run `comitia ui` from your project. Keep the terminal running and keep the printed address private. The page can use your signed-in tools. Choose **Run now** to start directly. A project or recipe using `approval: strict` asks for one confirmation. See [browser approvals](../hosts.md#browser-approvals).

## Chat with agents

1. The page opens on **New chat**. Choose who takes part, write your message and press Enter. Shift+Enter starts a new line. On a phone, use the send button.
2. Each agent answers in its own place. Everyone reads what was said before, so you can ask them to respond to each other. They can read this project and never change your files.
3. Write the next message. It goes to **Everyone** until you pick names in **To**, start with `@name`, or choose **Reply** on an answer. Only the agents you picked answer.

![Two agents answering a question in one chat](chat.png)

You can write while the agents work. Comitia holds that message, shows it under the running answers and sends it when they are done. Choose **Edit** to take it back. **Stop** ends the current answers. If an agent fails or stops, **Ask again** sends it the same message as a new one.

Open **Attach** to add files, a pull request or a Git range before the first message. Open **Models, icons and more agents** to set a model or effort, choose another icon, add the same tool twice, or use a panel saved in this project. The next chat starts with the agents you used last.

**Side by side** puts the answers of each message in columns. **Copy chat** copies all of it as Markdown. A chat has up to 30 messages and each one can start every agent you ask once, or twice if the first attempt fails. Choose **Finish** to record what came out of it. Then **Continue in a new chat** hands over the conversation. On a finished run, **Chat about it** hands over its report. An anonymous estimate cannot be handed over.

Every chat is a saved run. It keeps its place under **Runs**, in the terminal and after a restart. With `approval: strict`, Comitia shows the plan before the first message and asks before each later one.

## Find a run

**Runs** lists the runs that need your reply first, then the ones in progress, then the rest. The number beside **Runs** and in the browser tab counts those and the chats with answers you have not seen. Filter by goal, file, recipe or number, or show only chats, runs with open findings or runs that did not finish. While a run waits for a private reply, the list shows its recipe instead of its goal. A chat that you lead alone keeps its name.

Choose **Compare runs** and select two to see them side by side. If one checks the other again, each finding shows its status in both. Otherwise you can read the two results next to each other.

You can leave a run and come back. The browser tab shows a dot when a run ends or needs you while you are elsewhere. Choose **Notify me** beside a run’s progress to get a desktop notification too. It names the run number and never its content.

What you type stays in the browser tab until you use it: a message, a new run’s goal and files, recipe edits and a note on a finding. Closing the tab discards it. If Comitia stops, the page stays as it was and says how to start it again.

## If a project folder is slow

You can browse recipes and runs without waiting for the recipe editor to discover tools, personas, skills and MCP servers. Discovery skips dot-prefixed directories except for the supported `.claude/skills` and `.agents/skills` locations.

If the editor takes longer than 15 seconds, you can still use the sidebar. Make cloud-only folders available locally and choose **Retry**. If a scan is still running, wait for it to finish before retrying. **Retry project** reloads the project details in the sidebar. Neither button resubmits a run or saves a recipe.

## Chair a panel

A chat covers one person and their agents. Use a panel recipe when the roles, the limits or a second person matter.

1. Choose **New run → I’ll lead**. Give the panel a goal and optionally select files, a pull request or a Git range. A compatible project copy of `human-council` takes precedence over the built-in.
2. Choose **Show the plan**. Review the source, roles, access and limits. A check starts no models. **Approve and run** starts that plan. A change to checked inputs requires a new check. If you are the only person in it, the panel opens as a chat.
3. With more than one person, the run page hands each turn to the person it is for. Select people in **To**. Typing a leading `@` offers completions. Press Enter on a unique match or choose a suggestion. Remove a selection by activating it again. **Approve and ask**, or Ctrl+Enter (⌘+Enter on a Mac), spends one question for the selected set. A mention in the body does not invite someone.
4. Choose **Close panel** to finish early. At the question limit, enter only a closing answer or decision. Approve it and reopen the run under **Runs** to see the primary result and its author.

Shared replies reach peers on later turns. Directed replies remain private to their intended audience during the exchange. A published transcript can include them for the owner. A human turn shows the goal, instructions and evidence for that role. Open **Exact request** to read the unedited text. Use only the permitted evidence.

A chair draft may survive reload in the same tab for the same live request. Storage can be disabled. Refresh after a lost connection. If a reply is queued, wait for the worker or resume when prompted. For an uncertain call, retrying can duplicate work and skipping can leave a missing result. No automatic resubmission occurs.

If a worker cannot start, open the failed run, check the run folder permissions and process limits, then choose **Resume**. If the page says a reader is blocking the handoff, close the stalled reader first. A queued reply stays saved.

Automatic progress refreshes reuse verification of unchanged captures for up to a minute. Changes in file metadata trigger another check. Reload the page to force full verification. Approval and execution always verify the inputs again.

## Choose an exchange

| Exchange | What to expect |
| --- | --- |
| Independent | Compare published answers or filter findings. Open evidence and history before adding a note or dismissing a finding. Review Markdown or a verified PR preview before posting. |
| Consultation | A lead asks one expert and can close early. A moderator’s answer is nonbinding. |
| Panel | A chair chooses one or more recipients per question. Only a deciding lead can issue a decision. |
| Discussion | **Let them discuss** starts a checked two-speaker, two-round recipe. Same-round contributions are independent. |
| Debate | Follow opening, rebuttal and closing positions, then the lead’s conclusion if requested. |
| Critique | Review the current version. A reviser submits the full replacement and reason, even on early closure. Compare versions when the recipe publishes them. |
| Delphi | Enter a finite private estimate. Only qualifying aggregates appear. Small groups can reveal information about individuals. |

**Run it again** starts a fresh check. **Check again** carries the prior review’s finding IDs. **Reuse this exchange** can produce new results from allowed saved evidence. It does not append to the original run. An incomplete run can have missing outputs even when no findings are visible.

## Work through findings

A written summary comes before the findings it covers. Choose a count at the top, or the filters above the list, to see only blockers or only open findings. Open blockers come first and the first one starts open. Each finding shows its explanation, the quoted passage and who raised it. **Full answer** opens the participant’s complete reply.

1. Write in **Note or reason** if you want to record why.
2. Choose **Close** when you fixed the problem or it no longer applies. Choose **Dismiss** when it is not a problem, and later checks keep it dismissed. **Add note** leaves the finding open.
3. Changed your mind? Choose **Undo** in the message, or **Reopen** on the finding at any later time.
4. The next open finding opens by itself. Use **Copy finding** to paste one into an issue or a coding agent.

![A blocker with its explanation, quoted passage and actions, above two suggestions](findings.png)

Answers written in Markdown appear formatted. Choose **Source** on a result to see the exact text. A long discussion has links to each round, and **Collapse all** folds them. The page never runs HTML from an answer, and a link shows the site it opens.

## Build a recipe

**Recipes** lists yours first, then the built-in ones, with when to use each, who takes part and any tool that is not installed. Choose **Use** to start a run with one.

Open **Recipes → human-council**, name your copy and use the draft flow to jump to each section. The first editor visit checks installed tools. Reload the page to refresh the list after changing tools. Choose **List view** for a single column. Check the synthesis step for requested inputs the exchange cannot supply. The [private panel example](../examples/chair-summary.yml) asks up to two questions. The lead owns the decision. A single synthesizer sees only the goal and verdict and writes a separate summary. Keep **decision** primary.

![A draft of a project copy with selectable steps and a two-question limit](builder.png)

If `recipes/` is a symbolic link or Windows junction, the browser lists only built-in recipes and explains why. Use **New run** to check a built-in. To edit project recipes in the browser, use a regular project directory. On a filesystem without atomic replacement, choose a new name and save a copy. The original stays in place.

New copies start with owner-only permissions on POSIX and inherit folder permissions on Windows. Saving over an existing file keeps its POSIX mode or Windows access control list. If a concurrent edit prevents automatic recovery, the editor identifies a hidden `.saved` file in `recipes/`. Compare its contents before saving again. Use **YAML** to review the recipe. The form preserves unchanged text and shows a diff when it needs to rewrite YAML. Edits you have not saved are still there when you come back to the recipe. Review changes to comments and formatting before accepting. If another tab edits the file, reload or change the name to save a separate copy.

Enter run-only inputs under **Check a run**. **Save and check** saves the recipe and checks that revision against the project. Resolve any tool or policy refusals and check again. Only **Approve and run** launches sessions. A failed writer leaves the direct record and decision available. Use `comitia report RUN --json` to verify the same saved result.

## More about chats and panels

Run `comitia ui` or `comitia ui --no-open` and open the private URL in a browser
that can reach the local server. The CLI and browser work without the skill.
Sending a chat message can start model calls.

Each agent shows the icon of its tool. Choose another icon under **Models, icons and more agents**, or for any participant in the recipe form. An icon only changes the picture.

For a panel with fixed roles, choose **New run → I’ll lead**, enter a goal, and choose **Run now**. Mentions inside a question do not change who answers. Each question uses one round. **Finish** records your exact decision above the published record.

Choose **Let them discuss** for two shared rounds and a transcript. Speakers see earlier rounds. Watch committed turns as they arrive. A scheduled speaker can answer only when called. Start a new run for a new question. Reusing an exchange only produces new outputs from permitted saved evidence.

Independent reviews let you filter findings, inspect evidence, add notes and preview Markdown or a verified pull request review. A partial review with zero claims can still be missing responses. Critiques show the accepted draft, with comparisons when earlier versions are published. Delphi displays published aggregates only. A small group can still make estimates identifiable.

An eligible chair draft can survive a refresh in this tab until the request changes. After an interruption, refresh and check the active request. A queued reply needs no resubmission. If the worker cannot start, check the run folder permissions and process limits, then resume the same run. If the previous call’s outcome is unknown, retrying can duplicate work. Check the run before approving a retry or skip.

## Evidence and saved pages

Open a finding’s source turns to inspect committed answers, including the run number for earlier evidence. **Captured material** shows the original files as reviewed. The saved HTML includes expandable cited turns for offline reading. Treat that file as sensitive. Anonymous estimates and unpublished private replies stay hidden. Independent replies stay private until published, including in a shared exchange. Publish a transcript to inspect individual revision reasons. Older HTML files may still contain unpublished replies. Keep those copies private.
