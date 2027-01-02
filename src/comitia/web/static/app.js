/**
 * The comitia page. No framework and no build step: every element is made
 * with `h()`, so text from a model or a file is always a text node, never HTML.
 *
 * The access token arrives in the URL the terminal printed and goes back as a
 * header on every request.
 */
import {api, loadPage, TOKEN} from "./api.js";
import {setPage, setProject, setWaiting} from "./attention.js";
import {draft} from "./drafts.js";
import {fileBrowser, fileChips} from "./files.js";
import {mountChat} from "./chat.js";
import {newChat} from "./newchat.js";
import {h, ask, icon, list, materialLabel, page, head, toast, when} from "./ui.js";
import {faces} from "./faces.js";
import {editor} from "./editor.js";
import {EXCHANGES, planCard, produces} from "./plan.js";
import {mountRun} from "./run.js";
import {comparePage, runLink, runsPage} from "./runs.js";

const stage = document.getElementById("stage");
const ACTIVE = new Set(["starting", "running"]);

let project = null;
let workspaceRequest;
let paintStart = () => {}; // The open New run page's actions, once the project is known.
let recipeCatalog;
let recent = [];
/** Bumped on every navigation, so a slow answer never paints over a newer view. */
let view = 0;
let unmount;
let listTicket = 0;
let recentTimer = null;
/** The Runs page, while it is open. It follows the same readings as the sidebar. */
let runsOpen = null;
/** What "Check again" and "Use in a new run" hand to the new run form. */
let prefill = null;
/** What "Continue in a new chat" and "Chat about it" hand to the next one. */
let opening = null;
/** Chats seen working, and the ones that answered while the person was elsewhere. */
const working = new Set(), unread = new Set();

/* ---------------- helpers ---------------- */

function show(mine, node) {
  if (mine !== view) return false;
  stage.replaceChildren(node);
  return true;
}

/* ---------------- sidebar ---------------- */

async function refreshRecent(clear = false) {
  const ticket = ++listTicket;
  let unavailable = false;
  if (clear) {
    recent = [];
    document.getElementById("recent-runs").replaceChildren();
  }
  clearTimeout(recentTimer);
  try {
    const result = await loadPage("GET", "/api/runs");
    if (ticket !== listTicket) return;
    recent = result.runs;
  } catch {
    if (ticket !== listTicket) return;
    recent = [];
    unavailable = true;
  }
  const list = document.getElementById("recent-runs");
  const here = location.hash;
  for (const run of recent.filter((one) => one.chat)) {
    if (ACTIVE.has(run.status)) working.add(run.run);
    else if (working.delete(run.run) && here !== `#/chat/${run.run}`) unread.add(run.run);
  }
  // A chat always waits for its person, so only a new answer counts.
  const waiting = recent.filter((run) => run.chat ? unread.has(run.run) : run.status === "waiting").length;
  const badge = document.getElementById("waiting-count");
  badge.hidden = !waiting;
  badge.textContent = waiting;
  badge.title = `${waiting} ${waiting === 1 ? "needs" : "need"} your attention`;
  setWaiting(waiting); // A person working in another tab can see that a run needs them.
  runsOpen?.update(unavailable ? null : recent);
  list.replaceChildren(
    ...recent.slice(0, 10).map((run) =>
      h("li", {},
        h("a", { href: runLink(run), "aria-current": here === runLink(run) ? "page" : null },
          h("span", { class: `dot ${run.chat && run.status === "waiting" ? unread.has(run.run) ? "waiting" : "open" : run.status}`, title: unread.has(run.run) ? "new answers" : run.status }),
          h("span", { class: "what", title: run.recipe }, run.label),
          h("span", { class: "num" }, `#${run.run}`),
        ),
      ),
    ),
  );
  if (!recent.length) list.append(h("li", { class: "muted small" }, h("span", { class: "what" }, unavailable ? "Unavailable" : "None yet")));
  const busy = recent.some((run) => ACTIVE.has(run.status));
  recentTimer = setTimeout(refreshRecent, busy ? 3000 : 20000);
}

function markNav() {
  const section = location.hash.startsWith("#/recipe") ? "recipes" : location.hash.slice(2).split("/")[0];
  document.getElementById("new-chat").toggleAttribute("aria-current", location.hash === "#/chat");
  for (const link of document.querySelectorAll(".nav a")) {
    link.setAttribute("aria-current", link.dataset.nav === section ? "page" : "false");
  }
  for (const link of document.querySelectorAll("#recent-runs a")) {
    link.setAttribute("aria-current", link.getAttribute("href") === location.hash ? "page" : "false");
  }
}

/* ---------------- runs ---------------- */

async function viewRuns(mine) {
  const { runs } = await loadPage("GET", "/api/runs");
  const list = runsPage();
  list.update(runs);
  if (show(mine, list.node)) runsOpen = list;
}

async function viewCompare(mine, first, second) {
  show(mine, await comparePage(first, second));
}

function diffSlug(revisions) {
  return revisions.replace(/[^A-Za-z0-9_.~^@-]+/g, "_").slice(0, 60).replace(/^[_.]+|[_.]+$/g, "") || "range";
}

/* ---------------- new run ---------------- */

async function viewNew(mine) {
  const [{ recipes, warning }, { runs }] = await Promise.all([loadPage("GET", "/api/recipes"), loadPage("GET", "/api/runs")]);
  if (mine !== view) return;
  // Coming back to this page finds what was being written. "Check again" and "Use" start over.
  const unsaved = draft("new");
  const kept = prefill ? null : unsaved.read();
  const given = prefill || kept?.given || {};
  prefill = null;
  const starter = ["second-opinion", "plan-codex", "plan-antigravity", "plan-claude"]
    .map(name => recipes.find(r => r.name === name && r.source === "builtin" && !r.error && r.missing?.length === 0))
    .find(Boolean);
  const state = {
    recipe: given.recipe || starter?.name || recipes[0]?.name || "",
    source: given.pr ? "pr" : given.diff ? "diff" : "files",
    material: [...(given.material || [])],
    pr: given.pr ? String(given.pr) : "",
    diff: given.diff || "",
    goal: given.goal || "",
    prior: given.prior ? String(given.prior) : "", exchange: given.exchange || "",
    params: JSON.stringify(given.params || {}), standIn: "",
    ...kept?.state,
  };
  if (given.recipe && !recipes.some(r => r.name === given.recipe)) {
    recipes.push({name:given.recipe, error:"Recipe unavailable. Choose another recipe."});
  }
  const earlier = runs.filter((run) => run.counts && run.can_recheck);

  let epoch = 0, starting = false, shortcut = kept?.shortcut || "";
  const discussion = recipes.find(r => r.name === "discussion" && r.discussion);
  const chair = recipes.find(r => r.name === "human-council" && r.chair);
  const planBox = h("div", {});
  const problem = h("p", { class: "error", role: "alert", hidden: true });
  const recipeNote = h("div", { class: "recipe-note" });
  const chips = h("div", { class: "chips" });
  const suggestion = h("p", { class: "hint" });
  const browser = fileBrowser(() => state.material, toggleFile, () => project?.name);
  const showPlan = h("button", { type: "button", onclick: check }, "Show the plan");
  /** The one thing every run needs. Say so next to the field instead of after a round trip. */
  function empty() {
    if (state.goal.trim() || state.exchange || selectedMaterial()) return false;
    invalidate();
    problem.textContent = "Say what you need, or choose something to look at.";
    problem.hidden = false;
    form.querySelector("textarea").focus();
    return true;
  }
  const startRun = h("button", { class: "primary", type: "button", onclick: () => {
    if (empty()) return;
    try {
      const input = payload();
      if (!input.origin) throw Error("Reload and choose an available recipe.");
      invalidate();
      approve(undefined, startRun, input, epoch);
    } catch (error) {
      problem.textContent = error.message;
      problem.hidden = false;
    }
  }}, "Run now");
  const startHint = h("span", { class: "hint" });
  // The page opens before the project answers, and a failed request can be retried.
  paintStart = () => {
    const readOnly = project?.can_approve === false;
    startRun.disabled = starting || readOnly;
    startHint.textContent = `${readOnly ? "This page is read-only. " : ""}Showing the plan starts no models.`;
  };

  function remember() {
    if (["goal", "pr", "diff"].some((key) => state[key].trim()) || state.material.length) unsaved.save({ state, given, shortcut });
    else unsaved.clear();
  }

  function invalidate() {
    ++epoch;
    remember();
    planBox.replaceChildren();
    problem.hidden = true;
    paintStart();
    showPlan.disabled = false;
    showPlan.textContent = "Show the plan";
  }

  /** A recipe can ask for a tool this computer lacks. An installed one can take its place. */
  function standInField(item) {
    const other = item.missing.length ? item.stand_in : null;
    if (!other) return "";
    const box = h("input", { type: "checkbox", checked: state.standIn === other.tool,
      onchange: () => { state.standIn = box.checked ? other.tool : ""; invalidate(); } });
    return h("label", { class: "check stand-in" }, box,
      h("span", {}, `Use ${other.name} instead of ${list(item.missing_names)}. `,
        h("span", { class: "hint" }, "With fewer different tools, the answers are less independent.")));
  }

  /** The tool that could stand in for these inputs, unless they already use it. */
  function offered(input) {
    const chosen = recipes.find((item) => item.name === input.recipe);
    return chosen?.missing?.length && !input.stand_in ? chosen.stand_in : null;
  }

  /** Accept the offer next to the recipe, then show the plan it makes. */
  function useStandIn(other) {
    state.standIn = other.tool;
    paintRecipe();
    check();
  }

  function paintRecipe() {
    const found = recipes.find((item) => item.name === state.recipe);
    recipeNote.replaceChildren();
    recipeNote.hidden = !found;
    if (!found) return;
    if (found.error) {
      recipeNote.append(h("span", { class: "error" }, found.error));
      return;
    }
    recipeNote.append(...recipeAbout(found), standInField(found),
      h("p", {}, h("a", { href: `#/recipe/${encodeURIComponent(found.name)}` }, found.source === "builtin" ? "View built-in recipe" : "Edit this recipe")));
  }

  function paintMaterial() {
    chips.replaceChildren(...fileChips(state.material, toggleFile));
    chips.hidden = !state.material.length;
    browser.paint();
    paintSuggestion();
  }

  function paintSuggestion() {
    suggestion.replaceChildren();
    suggestion.hidden = true;
    const wanted = selectedMaterial();
    const same = earlier.find(
      (run) => run.recipe === state.recipe && run.material.map(materialLabel).join("\n") === wanted,
    );
    if (!same || String(same.run) === state.prior || !wanted) return;
    suggestion.hidden = false;
    suggestion.append(
      `Run ${same.run} used the same material and recipe. `,
      h("button", { type: "button", class: "tiny", onclick: () => { priorSelect.closest("details").open = true; priorSelect.value = String(same.run); state.prior = String(same.run); invalidate(); paintSuggestion(); } },
        `Use run ${same.run} as prior`),
    );
  }

  /** Selected material, named the way a run's material is. */
  function selectedMaterial() {
    if (state.source === "pr") return /^\d+$/.test(state.pr.trim()) ? `PR #${state.pr.trim()}` : "";
    if (state.source === "diff") return state.diff.trim() ? `diff ${diffSlug(state.diff.trim())}` : "";
    return state.material.join("\n");
  }

  function toggleFile(path) {
    const at = state.material.indexOf(path);
    if (at >= 0) state.material.splice(at, 1);
    else state.material.push(path);
    invalidate();
    paintMaterial();
  }

  function payload() {
    const what = state.source === "pr" ? { pr: state.pr.trim() }
      : state.source === "diff" ? { diff: state.diff.trim() }
      : { material: state.material };
    if (given.pr_run && what.pr === String(given.pr)) what.pr_run = given.pr_run;
    if (state.source !== "files" && given.material?.length && (given.pr || given.diff))
      what.material = state.material;
    const params = JSON.parse(state.params, (key, value) => {
      if (typeof value === "number" && (!Number.isFinite(value) || (Number.isInteger(value) && !Number.isSafeInteger(value)))) {
        throw Error("The browser cannot represent this number safely. Use the CLI for large integers.");
      }
      return value;
    });
    const found = recipes.find(r => r.name === state.recipe);
    if (found?.missing?.length && found.stand_in?.tool === state.standIn) what.stand_in = state.standIn;
    return { recipe: state.recipe, origin:found?.source, shortcut, ...what, goal: state.goal, prior: state.prior, source:state.exchange, params };
  }

  async function check() {
    if (starting || showPlan.disabled || empty()) return;
    invalidate();
    const ticket = epoch;
    problem.hidden = true;
    showPlan.disabled = true;
    showPlan.textContent = state.source === "files" ? "Checking the installed tools…" : "Fetching the diff and checking the tools…";
    try {
      const input = payload();
      if (!input.origin) throw Error("Reload and choose an available recipe.");
      const result = await api("POST", "/api/check", input);
      if (mine !== view || epoch !== ticket) return;
      const other = offered(input);
      planBox.replaceChildren(planCard(result, {origin:input.origin, onApprove:(id,b) => approve(id,b,input,ticket),
        standIn: other ? { name: other.name, use: () => useStandIn(other) } : null}));
      planBox.scrollIntoView({ behavior: "smooth", block: "nearest" });
      showPlan.textContent = "Show the plan again";
    } catch (error) {
      if (mine !== view || epoch !== ticket) return;
      problem.textContent = error.message;
      problem.hidden = false;
      showPlan.textContent = "Show the plan";
    }
    showPlan.disabled = false;
  }

  async function approve(planId, button, input, ticket) {
    if (starting || ticket !== epoch || mine !== view) return;
    starting = true;
    form.inert = true;
    button.disabled = true;
    try {
      const started = await api("POST", "/api/runs", { ...input, plan_id: planId });
      if (mine !== view) return;
      if (started.confirmation) {
        starting = form.inert = false;
        startRun.disabled = false;
        planBox.replaceChildren(planCard(started.confirmation, {
          origin:input.origin, onApprove:(id,b) => approve(id,b,input,ticket)
        }));
        planBox.scrollIntoView({behavior:"smooth", block:"nearest"});
        return;
      }
      unsaved.clear();
      refreshRecent();
      location.hash = `#/${started.chat ? "chat" : "run"}/${started.run}`;
    } catch (error) {
      if (mine !== view) return;
      starting = form.inert = false;
      invalidate();
      // The plan says why it is refused and offers the tool that is installed.
      if (offered(input)) return check();
      problem.textContent = error.message;
      problem.hidden = false;
      problem.scrollIntoView({ behavior: "smooth", block: "nearest" });
    }
  }

  const priorSelect = h("select", { value: state.prior, onchange: (e) => { state.prior = e.target.value; invalidate(); paintSuggestion(); } },
    h("option", { value: "" }, "No prior run"),
    earlier.map((run) =>
      h("option", { value: String(run.run) }, `Run ${run.run} · ${run.recipe} · ${run.label} · ${when(run.started)}`)),
  );

  const filesPart = h("div", { class: "stack" },
    chips,
    h("div", {},
      h("button", { type: "button", onclick: browser.open }, "Choose files…")),
    browser.node,
  );
  const prPart = h("div", { class: "stack" },
    given.pr_repo ? h("p", {class:"hint"}, `Repeating ${given.pr_repo}#${given.pr}. Changing the number uses the default repository.`) : null,
    h("input", { inputmode: "numeric", value: state.pr, placeholder: "Number, such as 553", "aria-label": "Pull request number", oninput: (e) => { state.pr = e.target.value; invalidate(); paintSuggestion(); } }),
    h("p", { class: "hint" }, "Its diff is fetched with gh when you show the plan. Participants may read other files from this folder, so check the pull request out first."),
  );
  const diffPart = h("div", { class: "stack" },
    h("input", { value: state.diff, placeholder: "main...HEAD", "aria-label": "Git range", oninput: (e) => { state.diff = e.target.value; invalidate(); paintSuggestion(); } }),
    h("p", { class: "hint" }, "Any range git diff takes, in this project."),
  );
  const kinds = [["files", "Files"], ["pr", "Pull request"], ["diff", "Git range"]].map(([key, text]) =>
    h("button", { type: "button", "data-source": key, onclick: () => { state.source = key; invalidate(); paintSource(); paintSuggestion(); } }, text));
  function paintSource() {
    for (const button of kinds) button.setAttribute("aria-pressed", String(button.dataset.source === state.source));
    filesPart.hidden = state.source !== "files" && !(given.material?.length && (given.pr || given.diff));
    prPart.hidden = state.source !== "pr";
    diffPart.hidden = state.source !== "diff";
  }

  function paintMode() {
    recipeField.hidden = !!shortcut;
    form.querySelectorAll("[data-mode]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.mode === shortcut)));
  }

  function choose(item, mode) {
    shortcut = mode;
    if (item) state.recipe = item.name;
    invalidate(); // This also keeps the form, so it has to see the new choice.
    recipeSelect.value = state.recipe;
    paintMode();
    paintRecipe();
    paintSuggestion();
    form.querySelector("textarea").focus();
  }
  const mode = (key, name, title, text, item) => h("button", { type: "button", "data-mode": key, "aria-pressed": String(!key),
    onclick: () => choose(item, key) }, icon(name), h("strong", {}, title), h("span", {}, text));
  const group = (label, items) => items.length
    ? h("optgroup", { label }, items.map((item) => h("option", { value: item.name }, item.name))) : null;
  const recipeSelect = h("select", { value: state.recipe, "aria-label": "Recipe", onchange: (e) => { state.recipe = e.target.value; invalidate(); paintRecipe(); paintSuggestion(); } },
    group("Your recipes", recipes.filter((item) => item.source !== "builtin")),
    group("Built-in recipes", recipes.filter((item) => item.source === "builtin" && !item.missing?.length)),
    group("Built-in, needs another tool", recipes.filter((item) => item.source === "builtin" && item.missing?.length)));
  const recipeField = h("label", { class: "field" }, h("span", {}, "Recipe"), recipeSelect);
  const modes = [
    chair ? mode("chair", "lead", "I’ll lead", "You ask the questions, they answer, you decide.", chair) : null,
    discussion ? mode("discussion", "exchange", "Let them discuss", "Two shared rounds, then a transcript.", discussion) : null,
  ].filter(Boolean);
  const form = h("div", { class: "card steps" },
    modes.length ? h("div", { class: "modes", role: "group", "aria-label": "How to run it" }, modes,
      mode("", "recipes", "Use a recipe", "Reviews, debates, estimates and your own.", null)) : null,
    h("div", { class: "field" }, recipeField, recipeNote),
    h("label", { class: "field" },
      h("span", {}, "Goal ", h("em", {}, "what you want to accomplish")),
      h("textarea", { rows: 3, value: state.goal, placeholder: "What should we decide or produce?", oninput: (e) => { state.goal = e.target.value; invalidate(); } }),
    ),
    h("div", { class: "field" },
      h("div", { class: "row spread" }, h("span", { id: "material-label" }, "Material ", h("em", {}, "files or changes to consider")),
        h("div", { class: "segments", role: "group", "aria-labelledby": "material-label" }, kinds)),
      filesPart, prPart, diffPart,
    ),
    suggestion,
    h("details",{class:"fold",open:!!(state.prior || state.exchange || Object.keys(given.params || {}).length)},
      h("summary", {}, "Prior runs and parameters"),
      h("div", { class: "stack inset" },
        h("label", { class: "field" },
          h("span", {}, "Prior run ", h("em", {}, "recheck findings from a prior run")),
          priorSelect,
        ),
        h("label",{class:"field"},h("span",{},"Reuse saved exchange ",h("em",{},"new outputs from saved turns")),
          h("select",{value:String(state.exchange),onchange:e=>{state.exchange=e.target.value;invalidate();}},
            h("option",{value:""},"Start fresh"),runs.filter(r=>r.reusable).map(r=>h("option",{value:String(r.run)},"Run "+r.run+" · "+r.recipe)))),
        h("label",{class:"field"},h("span",{},"Parameters · JSON"),
          h("input",{class:"mono",value:state.params,oninput:e=>{state.params=e.target.value;invalidate();}}))),
    ),
    problem,
    h("div", { class: "approve start" }, startRun, showPlan, startHint),
  );

  if (!show(mine, page(
    head("New run", "Choose who works on it, then say what you need."),
    warning ? h("p", { class: "notice" }, warning) : null,
    kept ? h("p", { class: "hint row kept" }, "Kept from before.", h("button", { type: "button", class: "ghost tiny", onclick: () => {
      unsaved.clear();
      route();
    } }, "Start over")) : null,
    form, planBox,
  ))) return;
  // A shortcut can lose its recipe while this page is closed.
  if (!form.querySelector(`[data-mode="${shortcut}"]`)) shortcut = "";
  paintMode();
  paintRecipe();
  paintSource();
  paintMaterial();
  paintStart();
}

/* ---------------- recipes ---------------- */

/** What a recipe does and who takes part, in the words the plan uses. */
function recipeAbout(item) {
  const {face} = faces(item.participants, item.lead);
  const uses = (p) => (p.model || (p.tool === "human" ? "person" : p.tool)) + (p.effort ? ` (${p.effort})` : "");
  const how = item.format === "independent" && item.participants.length === 1 ? "One participant answers"
    : EXCHANGES[item.format] || item.format;
  return [
    item.description ? h("p", { class: "when" }, item.description) : null,
    h("p", { class: item.description ? "hint" : null }, `${how}. Returns ${produces(item.primary_type)}.`),
    h("div", { class: "people-line" }, item.participants.map((p) =>
      h("span", { class: "by" }, face(p.id), p.id, h("span", { class: "hint" }, uses(p))))),
    item.missing.length ? h("p", { class: "missing" }, `Not installed here: ${list(item.missing_names)}`) : null,
  ].filter(Boolean);
}

async function viewRecipes(mine) {
  const { recipes, warning } = await loadPage("GET", "/api/recipes");
  const use = (item) => () => { prefill = { recipe: item.name }; location.hash = "#/new"; };
  const row = (item) => h("li", { class: "recipe-row" },
    h("div", {},
      h("h3", {}, h("a", { href: `#/recipe/${encodeURIComponent(item.name)}` }, item.name)),
      item.error ? h("p", { class: "error" }, item.error) : recipeAbout(item)),
    item.error ? null : h("button", { type: "button", "aria-label": `Use ${item.name} in a run`, onclick: use(item) }, "Use"));
  const section = (title, items) => items.length ? h("section", {},
    h("h2", { class: "group" }, title, " ", h("span", {}, items.length)),
    h("ul", { class: "card flush recipe-list" }, items.map(row))) : null;
  show(mine, page(
    head("Recipes", "A recipe defines who participates, how they interact and what they produce.",
      warning ? null : h("a", { class: "button primary", href: "#/recipe/+new" }, icon("plus"), "New recipe")),
    warning ? h("p", { class: "notice" }, warning) : null,
    section("Your recipes", recipes.filter((item) => item.source !== "builtin")),
    section("Built-in", recipes.filter((item) => item.source === "builtin" && !item.missing?.length)),
    section("Built-in, needs another tool", recipes.filter((item) => item.source === "builtin" && item.missing?.length)),
    warning ? null : h("p", { class: "hint" }, "Your recipes are plain YAML files in ", h("code", {}, "recipes/"), " of this project. Save a built-in recipe to make your own copy."),
  ));
}

async function viewRecipe(mine,rawName) {
  // Only the editor needs directory discovery and provider version probes.
  show(mine, page(h("p", { role: "status" }, "Loading recipe, tools, personas and skills…")));
  const catalog = recipeCatalog ?? await loadPage("GET", "/api/project");
  if (mine !== view) return;
  recipeCatalog = catalog;
  const node = await editor(rawName,recipeCatalog,() => mine === view,values => {
    prefill=values;
    location.hash="#/new";
  },planCard);
  show(mine,node);
}

/* ---------------- setup ---------------- */

function prerequisites() {
  const result = h("div", { class: "stack", role: "status" });
  const check = h("button", { type: "button" }, "Check prerequisites");
  check.addEventListener("click", async () => {
    check.disabled = true;
    result.replaceChildren("Checking local tools…");
    try {
      const { platform, python, git, github, features, tools } = await api("POST", "/api/setup/check", {});
      const colors = { available: "good", limited: "warn", blocked: "bad" };
      result.replaceChildren(
        h("h3", {}, `${platform} · Python ${python}`),
        h("p", { class: "small" }, git.version || `Git ${git.status.replaceAll("_", " ")}`,
          " · GitHub CLI ", github.replaceAll("_", " ")),
        h("dl", { class: "kv" }, Object.entries(features).map(([name, feature]) => [
          h("dt", {}, name[0].toUpperCase() + name.slice(1)),
          h("dd", {}, h("span", { class: `tag ${colors[feature.state] || ""}` }, feature.state), " ", feature.detail),
        ])),
        h("details", {}, h("summary", {}, "AI command versions and downloads"),
          h("dl", { class: "kv small inset" }, Object.values(tools).map(tool => [
            h("dt", {}, h("code", {}, tool.binary)),
            h("dd", {}, [tool.version, tool.status.replaceAll("_", " "),
              tool.minimum && `minimum ${tool.minimum}`].filter(Boolean).join(" · "),
              tool.install?.url?.startsWith("https://") && [" · ",
                h("a", { href: tool.install.url, target: "_blank", rel: "noopener noreferrer" },
                  `${tool.binary} installation guide`)],
              tool.install?.note && h("div", { class: "hint" }, tool.install.note)),
          ]))),
      );
    } catch (error) {
      result.replaceChildren(h("p", { class: "error" }, error.message));
    } finally {
      check.disabled = false;
    }
  });
  return h("section", { class: "card stack" },
    h("h2", {}, "What works here"),
    h("p", { class: "muted" }, "Check this platform and local commands without installing skills or starting a model."),
    check, result,
    h("p", { class: "hint" }, "For sign-in signals, run ", h("code", {}, "comitia setup --check --accounts"),
      " in a terminal. Use ", h("code", {}, "comitia recipe list --details"), " to check the tools each recipe needs."),
  );
}

async function viewSetup(mine) {
  const project = await loadPage("GET", "/api/project?tools=skip");
  if (mine !== view) return;
  const host = project.host;
  const strict = project.approval === "strict";
  const configured = host.skill_installed;
  const mark = (ok, yes, no) => h("p", { class: `mark-line ${ok ? "ok" : "todo"}` }, icon(ok ? "check" : "close"), h("span", {}, ok ? yes : no));
  const result = h("div", {});
  const button = h("button", { class: configured ? "" : "primary", type: "button" },
    configured ? "Check skill again" : "Install discuss for Claude Code");
  button.addEventListener("click", async () => {
    button.disabled = true;
    try {
      const plan = await api("POST", "/api/setup/preview", {});
      if (plan.changes.length && !await ask("Install discuss for Claude Code here?",
        { body: h("ul", { class: "small" }, plan.changes.map((change) => h("li", {}, change))), yes: "Apply" })) {
        button.disabled = false;
        return;
      }
      const { changes } = plan.changes.length ? await api("POST", "/api/setup", {}) : plan;
      if (changes.some(change => change.startsWith("kept existing"))) {
        result.replaceChildren(...changes.map(change => h("p", { class: "hint" }, change)));
        button.disabled = false;
        return;
      }
      toast(changes.length ? "Installed the discuss skill" : "The discuss skill is current");
      route();
    } catch (error) {
      button.disabled = false;
      result.replaceChildren(h("p", { class: "error" }, error.message));
    }
  });
  show(mine, page(
    head("Setup", project.root),
    prerequisites(),
    h("section", { class: "card stack" },
      h("h2", {}, "Use it from Claude Code"),
      h("p", { class: "muted" }, "Ask Claude Code to review a document or convene a panel. Check the plan before starting."),
      mark(host.skill_installed, "The current discuss skill is installed.", "Install or update the discuss skill in this project."),
      h("p", { class: "small" }, strict ? "Confirm once before starting a run." : "Runs start directly unless the recipe requests confirmation."),
      mark(host.on_path, "Comitia is on PATH.", host.install_help),
      h("div", {}, button),
      result,
    ),
    h("section", { class: "card stack" },
      h("h2", {}, "This page"),
      mark(project.can_approve, "You can request runs here. Each plan checks its tools.", "This page is read-only."),
      h("dl", { class: "kv" },
        h("dt", {}, "Project"), h("dd", {}, h("code", {}, project.root)),
        h("dt", {}, "Runs are kept in"), h("dd", {}, h("code", {}, project.store)),
        h("dt", {}, "Version"), h("dd", {}, `comitia ${project.version}`)),
      h("p", { class: "hint" }, "Runs live outside the project, so a participant reading your workspace does not come across earlier findings."),
    ),
  ));
}

/* ---------------- routing ---------------- */

const ROUTES = [
  [/^#\/chat$/, viewNewChat, () => "New chat"],
  [/^#\/chat\/(\d+)$/, viewChat, (id) => `Chat ${id}`],
  [/^#\/runs$/, viewRuns, () => "Runs"],
  [/^#\/new$/, viewNew, () => "New run"],
  [/^#\/run\/(\d+)$/, viewRun, (id) => `Run ${id}`],
  [/^#\/compare\/(\d+)\/(\d+)$/, viewCompare, (a, b) => `Run ${a} and run ${b}`],
  [/^#\/recipes$/, viewRecipes, () => "Recipes"],
  [/^#\/recipe\/(.+)$/, viewRecipe, (name) => name === "+new" ? "New recipe" : name],
  [/^#\/setup$/, viewSetup, () => "Setup"],
];

function startChat(values) {
  opening = values;
  if (location.hash === "#/chat") route(); else location.hash = "#/chat";
}

async function viewNewChat(mine) {
  const given = opening;
  opening = null;
  await newChat(given, {
    projectName: () => project?.name, show: (node) => show(mine, node), again: route,
    open: (run) => { refreshRecent(); if (mine === view) location.hash = `#/chat/${run}`; },
  });
}

async function viewChat(mine, id) {
  unread.delete(Number(id));
  const chat = mountChat(id, stage, { refreshRecent, again: startChat, named: (name) => { if (mine === view) setPage(name); } });
  unmount = chat.close;
  await chat.ready;
}

async function viewRun(mine, id) {
  // Drafts are scoped by the verified project root. Never use a placeholder.
  const workspace = await loadWorkspace();
  if (mine !== view) return;
  unmount = mountRun(id, stage, refreshRecent, values => {
    if (mine !== view) return;
    prefill = values;
    location.hash = "#/new";
  }, workspace.root, name => { if (mine === view) setPage(name); }, startChat);
}

async function route() {
  unmount?.();
  unmount = null;
  runsOpen = null;
  const mine = ++view;
  stage.scrollTop = 0;
  markNav();
  show(mine, page(h("p", { role: "status" }, "Loading…")));
  if (!location.hash) {
    location.replace("#/chat");
    return;
  }
  refreshRecent(true);
  for (const [pattern, render, title] of ROUTES) {
    const match = pattern.exec(location.hash);
    if (!match) continue;
    try {
      const parts = match.slice(1).map(decodeURIComponent);
      setPage(title(...parts));
      await render(mine, ...parts);
    } catch (error) {
      loadError(mine, error);
    }
    return;
  }
  location.hash = "#/runs";
}

function loadError(mine, error) {
  show(mine, page(head("Could not load this page"),
    h("p", { class: "error", role: "alert" }, error.message),
    h("div", {}, h("button", { class: "primary", onclick: route }, "Retry"))));
}

// Keep navigation independent of a slow project or host settings file.
function loadWorkspace() {
  if (workspaceRequest) return workspaceRequest;
  const label = document.getElementById("project-root");
  const note = document.getElementById("approve-note");
  label.textContent = "Loading project…";
  workspaceRequest = loadPage("GET", "/api/workspace").then(data => {
    project = data;
    setProject(data.name);
    // Two worktrees can share a folder name, so the parent folder stays visible.
    label.textContent = data.root.split(/[\\/]/).slice(-2).join("/");
    label.title = data.root;
    note.textContent = "This page is read-only.";
    note.hidden = data.can_approve;
    paintStart();
    return data;
  }).catch(error => {
    workspaceRequest = null;
    label.textContent = "Project unavailable";
    note.hidden = false;
    note.replaceChildren(error.message, " ", h("button", {
      onclick: () => loadWorkspace().catch(() => {}),
    }, "Retry project"));
    throw error;
  });
  return workspaceRequest;
}

function start() {
  if (!TOKEN) {
    stage.replaceChildren(page(head("comitia"), h("p", { class: "error" },
      "This address has no access token. Open the address `comitia ui` printed in your terminal.")));
    return;
  }
  for (const link of document.querySelectorAll(".nav a")) link.prepend(icon(link.dataset.nav));
  document.getElementById("new-chat").prepend(icon("exchange"));
  // The address after # names the page, so this cannot be a plain link.
  document.getElementById("skip").onclick = () => stage.focus();
  window.addEventListener("hashchange", route);
  loadWorkspace().catch(() => {}); // Failures are shown in the sidebar.
  route();
}

start();
