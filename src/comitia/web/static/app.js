/**
 * The comitia page. No framework and no build step: every element is made
 * with `h()`, so text from a model or a file is always a text node, never HTML.
 *
 * The access token arrives in the URL the terminal printed and goes back as a
 * header on every request.
 */
import {api, loadPage, TOKEN} from "./api.js";
import {h, page, head, toast, statusTag, when} from "./ui.js";
import {editor} from "./editor.js";
import {mountRun} from "./run.js";

const stage = document.getElementById("stage");
const ACTIVE = new Set(["starting", "running"]);

let project = null;
let workspaceRequest;
let recipeCatalog;
let recent = [];
/** Bumped on every navigation, so a slow answer never paints over a newer view. */
let view = 0;
let unmount;
let listTicket = 0;
let recentTimer = null;
/** What "Check again" and "Use in a new run" hand to the new run form. */
let prefill = null;

/* ---------------- helpers ---------------- */

const span = (seconds) =>
  seconds >= 60 ? `${Math.floor(seconds / 60)}m ${String(seconds % 60).padStart(2, "0")}s` : `${seconds}s`;
const size = (bytes) =>
  bytes < 1024 ? `${bytes} B` : bytes < 1048576 ? `${(bytes / 1024).toFixed(1)} KB` : `${(bytes / 1048576).toFixed(1)} MB`;
const timeout = (seconds) =>
  seconds >= 60 && seconds % 60 === 0 ? `${seconds / 60}m` : `${seconds}s`;
const seatModel = (seat) =>
  (seat.model || "the tool's default model") + (seat.effort ? ` (${seat.effort})` : "");

function countTags(counts) {
  if (!counts) return null;
  const tags = ["new", "open", "resolved", "dismissed"]
    .filter((key) => counts[key])
    .map((key) => h("span", { class: `tag ${key}` }, `${counts[key]} ${key}`));
  return tags.length ? h("span", { class: "counts" }, tags) : h("span", { class: "muted" }, "no findings");
}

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
  list.replaceChildren(
    ...recent.slice(0, 10).map((run) =>
      h("li", {},
        h("a", { href: `#/run/${run.run}`, "aria-current": here === `#/run/${run.run}` ? "page" : null },
          h("span", { class: `dot ${run.status}`, title: run.status }),
          h("span", { class: "what" }, run.label),
          h("span", { class: "num" }, `#${run.run}`),
        ),
      ),
    ),
  );
  if (!recent.length) list.append(h("li", { class: "muted small" }, h("span", { class: "what" }, unavailable ? "  Unavailable" : "  None yet")));
  const busy = recent.some((run) => ACTIVE.has(run.status));
  recentTimer = setTimeout(refreshRecent, busy ? 3000 : 20000);
}

function markNav() {
  const section = location.hash.startsWith("#/recipe") ? "recipes" : location.hash.slice(2).split("/")[0];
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
  if (!runs.length) {
    show(mine, page(
      head("Runs", "Choose a recipe and give the participants a goal or material."),
      h("div", { class: "card empty" },
        h("p", {}, "No runs in this project yet."),
        h("p", {}, h("a", { class: "button primary", href: "#/new" }, "Start your first run")),
      ),
    ));
    return;
  }
  // Two runs ticked can be compared side by side.
  const picked = new Set();
  const compare = h("button", { type: "button", disabled: true, onclick: () => {
    const [a, b] = [...picked].sort((x, y) => x - y);
    location.hash = `#/compare/${a}/${b}`;
  } }, "Compare two runs");
  const tick = (run) => {
    const box = h("input", { type: "checkbox", class: "pick", "aria-label": `Compare run ${run.run}`, onclick: (e) => {
      e.stopPropagation();
      if (e.target.checked) picked.add(run.run); else picked.delete(run.run);
      if (picked.size > 2) {
        const first = [...picked][0];
        picked.delete(first);
        for (const other of document.querySelectorAll(".pick")) if (Number(other.dataset.run) === first) other.checked = false;
      }
      compare.disabled = picked.size !== 2;
    } });
    box.dataset.run = String(run.run);
    return box;
  };
  const rows = runs.map((run) =>
    h("tr", { class: "link", onclick: () => { location.hash = `#/run/${run.run}`; } },
      h("td", { onclick: (e) => e.stopPropagation() }, tick(run)),
      h("td", { class: "num" }, `#${run.run}`),
      h("td", {},
        h("div", {}, h("a", { href: `#/run/${run.run}` }, run.label)),
        h("div", { class: "muted small" },
          run.recipe, run.prior !== null ? ` · checked against run ${run.prior}` : ""),
      ),
      h("td", {}, h("span", { class: "row" }, h("span", { class: `dot ${run.status}` }), run.status)),
      h("td", {}, countTags(run.counts) || h("span", { class: "muted" }, "—")),
      h("td", { class: "num" }, when(run.started)),
    ),
  );
  show(mine, page(
    head("Runs", `${runs.length} in this project`, compare),
    h("div", { class: "card flush" },
      h("table", {},
        h("thead", {}, h("tr", {},
          h("th", {}, ""), h("th", {}, "Run"), h("th", {}, "Material"), h("th", {}, "Status"),
          h("th", {}, "Findings"), h("th", {}, "Started"))),
        h("tbody", {}, rows),
      ),
    ),
  ));
}

async function viewCompare(mine, first, second) {
  const data = await loadPage("GET", `/api/compare/${first}/${second}`);
  const [a, b] = data.runs;
  const blocker = (item) => item.severity === "blocker" ? h("span", { class: "tag blocker" }, "blocker") : null;
  const side = (run) => h("div", { class: "card stack" },
    h("h3", {}, h("a", { href: `#/run/${run.run}` }, `Run ${run.run}`), " ", statusTag(run.status)),
    h("p", { class: "muted small" }, run.recipe, " · ", run.talk, " · ", run.label,
      run.prior !== null ? ` · against run ${run.prior}` : ""),
    run.participants.length ? h("p", { class: "small" }, run.participants.map((seat) => `${seat.id}: ${seat.model}`).join("  ·  ")) : null,
    run.sessions
      ? h("p", { class: "small muted" }, run.sessions.description)
      : null,
    run.counts ? countTags(run.counts) : h("p", { class: "muted" },
      run.outputs.map((out) => `${out.type} · ${out.status}`).join(" / ") || "No outputs yet."),
    data.related ? null : h("ul", { class: "small" }, run.findings.map((item) =>
      h("li", {}, h("b", {}, item.id), ` ${item.title} `, blocker(item)))),
  );
  const words = { resolved: "✓ resolved", open: "○ open", dismissed: "– dismissed", new: "+ new", absent: "—" };
  const table = data.related
    ? h("div", { class: "card flush" },
        h("table", {},
          h("thead", {}, h("tr", {}, h("th", {}, "Finding"), h("th", {}, ""), h("th", {}, `Run ${a.run}`), h("th", {}, `Run ${b.run}`))),
          h("tbody", {}, data.rows.map((row) => h("tr", {},
            h("td", { class: "num" }, row.id),
            h("td", {}, `${row.title} `, blocker(row)),
            h("td", {}, words[row.first] || row.first),
            h("td", {}, words[row.second] || row.second))))))
    : a.counts && b.counts
      ? h("p", { class: "hint" }, "These reviews are unrelated. Finding IDs apply only within each review.")
      : null;
  show(mine, page(
    head(`Run ${a.run} and run ${b.run}`, data.related ? `Run ${b.run} is a check again in a line that includes run ${a.run}, so each finding keeps its ID.` : "Side by side."),
    h("div", { class: "grid g2" }, side(a), side(b)),
    table,
  ));
}

/** A material path as people say it: a saved diff is named by where it came from. */
function materialLabel(path) {
  const pr = /\/diffs\/(?:[a-f0-9]{64}\/)?pr-(\d+)\.diff$/.exec(path);
  if (pr) return `PR #${pr[1]}`;
  const range = /\/diffs\/(?:[a-f0-9]{64}\/)?diff-(.+)\.diff$/.exec(path);
  return range ? `diff ${range[1]}` : path;
}

function diffSlug(revisions) {
  return revisions.replace(/[^A-Za-z0-9_.~^@-]+/g, "_").slice(0, 60).replace(/^[_.]+|[_.]+$/g, "") || "range";
}

/* ---------------- new run ---------------- */

async function viewNew(mine) {
  const [{ recipes, warning }, { runs }] = await Promise.all([loadPage("GET", "/api/recipes"), loadPage("GET", "/api/runs")]);
  if (mine !== view) return;
  const given = prefill || {};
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
    params: JSON.stringify(given.params || {}),
  };
  if (given.recipe && !recipes.some(r => r.name === given.recipe)) {
    recipes.push({name:given.recipe, error:"Recipe unavailable. Choose another recipe."});
  }
  const earlier = runs.filter((run) => run.counts && run.can_recheck);

  let epoch = 0, starting = false, shortcut = "";
  const discussion = recipes.find(r => r.name === "discussion" && r.discussion);
  const chair = recipes.find(r => r.name === "human-council" && r.chair);
  const planBox = h("div", {});
  const problem = h("p", { class: "error", hidden: true });
  const recipeNote = h("p", { class: "hint" });
  const importedNote = null;
  const chips = h("div", { class: "chips" });
  const suggestion = h("p", { class: "hint" });
  const browser = h("div", { class: "browser", hidden: true });
  const showPlan = h("button", { type: "button", onclick: check }, "Show the plan");
  const startRun = h("button", { class: "primary", type: "button", onclick: () => {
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

  function invalidate() {
    ++epoch;
    planBox.replaceChildren();
    problem.hidden = true;
    startRun.disabled = false;
    showPlan.disabled = false;
    showPlan.textContent = "Show the plan";
  }

  function paintRecipe() {
    const found = recipes.find((item) => item.name === state.recipe);
    recipeNote.replaceChildren();
    if (!found) return;
    if (found.error) {
      recipeNote.append(h("span", { class: "error" }, found.error));
      return;
    }
    if (found.missing?.length) {
      recipeNote.append(h("span", {class:"error"}, "Missing CLI · " + found.missing.join(", ") + ". "));
    }
    recipeNote.append(
      found.participants.map((p) => `${p.id}: ${p.model || (p.tool === "human" ? "human" : p.tool + " default")}${p.effort ? ` (${p.effort})` : ""}`).join("  ·  "),
      "  ",
      h("a", { href: `#/recipe/${encodeURIComponent(found.name)}` }, found.source === "builtin" ? "View built-in recipe" : "Edit"),
    );
  }

  function paintMaterial() {
    chips.replaceChildren(
      ...state.material.map((path) =>
        h("span", { class: "chip" }, path,
          h("button", { type: "button", "aria-label": `Remove ${path}`, onclick: () => toggleFile(path) }, "×")),
      ),
    );
    if (!state.material.length) chips.append(h("span", { class: "hint" }, "No file chosen yet."));
    for (const button of browser.querySelectorAll("button[data-file]")) {
      const chosen = state.material.includes(button.dataset.file);
      button.setAttribute("aria-pressed", String(chosen));
      button.querySelector(".pick").textContent = chosen ? "✓" : "＋";
    }
    paintSuggestion();
  }

  function paintSuggestion() {
    suggestion.replaceChildren();
    const wanted = selectedMaterial();
    const same = earlier.find(
      (run) => run.recipe === state.recipe && run.material.map(materialLabel).join("\n") === wanted,
    );
    if (!same || String(same.run) === state.prior || !wanted) return;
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

  async function browse(path) {
    let listing;
    try {
      listing = await api("GET", `/api/files?path=${encodeURIComponent(path)}`);
    } catch (error) {
      browser.replaceChildren(h("p", { class: "error" }, error.message));
      return;
    }
    browser.replaceChildren(
      h("div", { class: "browser-head" },
        h("button", { type: "button", class: "tiny", disabled: listing.parent === null, title: "Parent folder", onclick: () => browse(listing.parent || "") }, "↑"),
        h("span", {}, `${project?.name || "Project"}/${listing.path}`),
      ),
      h("ul", {},
        listing.entries.map((entry) =>
          h("li", {},
            entry.kind === "folder"
              ? h("button", { type: "button", onclick: () => browse(entry.path) }, h("span", { class: "pick" }, "▸"), entry.name + "/")
              : h("button", { type: "button", "data-file": entry.path, "aria-pressed": String(state.material.includes(entry.path)), onclick: () => toggleFile(entry.path) },
                  h("span", { class: "pick" }, state.material.includes(entry.path) ? "✓" : "＋"), entry.name, h("span", { class: "size" }, size(entry.bytes))),
          ),
        ),
        listing.entries.length ? null : h("li", { class: "empty small" }, "Nothing here."),
      ),
    );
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
    return { recipe: state.recipe, origin:recipes.find(r => r.name === state.recipe)?.source, shortcut, ...what, goal: state.goal, prior: state.prior, source:state.exchange, params };
  }

  async function check() {
    if (starting || showPlan.disabled) return;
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
      planBox.replaceChildren(planCard(result, {origin:input.origin, onApprove:(id,b) => approve(id,b,input,ticket)}));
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
      refreshRecent();
      location.hash = `#/run/${started.run}`;
    } catch (error) {
      if (mine !== view) return;
      starting = form.inert = false;
      invalidate();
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
      h("button", { type: "button", class: "tiny", onclick: () => { browser.hidden = !browser.hidden; if (!browser.hidden && !browser.childElementCount) browse(""); } }, "Choose files…")),
    browser,
  );
  const prPart = h("div", { class: "stack" },
    given.pr_repo ? h("p", {class:"hint"}, `Repeating ${given.pr_repo}#${given.pr}. Changing the number uses the default repository.`) : null,
    h("input", { class: "auto", inputmode: "numeric", value: state.pr, placeholder: "Number, such as 553", "aria-label": "Pull request number", oninput: (e) => { state.pr = e.target.value; invalidate(); paintSuggestion(); } }),
    h("p", { class: "hint" }, "Its diff is fetched with gh when you show the plan. Participants may read other files from this folder, so check the pull request out first."),
  );
  const diffPart = h("div", { class: "stack" },
    h("input", { class: "auto", value: state.diff, placeholder: "main...HEAD", "aria-label": "Git range", oninput: (e) => { state.diff = e.target.value; invalidate(); paintSuggestion(); } }),
    h("p", { class: "hint" }, "Any range git diff takes, in this project."),
  );
  function paintSource() {
    filesPart.hidden = state.source !== "files" && !(given.material?.length && (given.pr || given.diff));
    prPart.hidden = state.source !== "pr";
    diffPart.hidden = state.source !== "diff";
  }

  function choose(item, mode) {
    invalidate();
    shortcut = mode;
    if (item) state.recipe = item.name;
    const select = form.querySelector("select");
    select.value = state.recipe;
    select.disabled = !!mode;
    form.querySelectorAll("[data-mode]").forEach(b => b.setAttribute("aria-pressed",String(b.dataset.mode === mode)));
    paintRecipe();
    paintSuggestion();
    form.querySelector("textarea").focus();
  }
  const form = h("div", { class: "card steps" },
    h("div", {class:"row modes"},
      chair ? h("button", {"data-mode":"chair", "aria-pressed":"false",onclick:() => choose(chair,"chair")}, "I’ll lead") : null,
      discussion ? h("button", {"data-mode":"discussion","aria-pressed":"false",onclick:() => choose(discussion,"discussion")}, "Let them discuss") : null,
      h("button", {"data-mode":"", "aria-pressed":"true", onclick:() => choose(null,"")}, "Use a recipe")),
    h("label", { class: "field" },
      h("span", {}, "Recipe ", h("em", {}, "participants, exchange and outputs")),
      h("select", { value: state.recipe, onchange: (e) => { state.recipe = e.target.value; invalidate(); paintRecipe(); paintSuggestion(); } },
        recipes.map((item) => h("option", { value: item.name }, item.source === "builtin" ? `${item.name} (built-in recipe)` : item.name))),
      importedNote,
      recipeNote,
    ),
    h("div", { class: "field" },
      h("span", {}, "Material ", h("em", {}, "files or changes to consider")),
      h("select", { class: "auto", value: state.source, "aria-label": "Kind of material", onchange: (e) => { state.source = e.target.value; invalidate(); paintSource(); paintSuggestion(); } },
        h("option", { value: "files" }, "Files in the project"),
        h("option", { value: "pr" }, "A pull request"),
        h("option", { value: "diff" }, "A Git range")),
      filesPart, prPart, diffPart,
    ),
    h("label", { class: "field" },
      h("span", {}, "Goal ", h("em", {}, "what you want to accomplish")),
      h("textarea", { rows: 2, value: state.goal, placeholder: "What should we decide or produce?", oninput: (e) => { state.goal = e.target.value; invalidate(); } }),
    ),
    suggestion,
    h("details",{class:"stack advanced",open:!!(state.prior || state.exchange || Object.keys(given.params || {}).length)},
      h("summary", {}, "Prior runs and parameters"),
    h("label", { class: "field" },
      h("span", {}, "Prior run ", h("em", {}, "recheck findings from a prior run")),
      priorSelect,
    ),
    h("label",{class:"field"},h("span",{},"Reuse saved exchange · optional"),
      h("select",{value:String(state.exchange),onchange:e=>{state.exchange=e.target.value;invalidate();}},
        h("option",{value:""},"Start fresh"),runs.filter(r=>r.reusable).map(r=>h("option",{value:String(r.run)},"Run "+r.run+" · "+r.recipe)))),
    h("label",{class:"field"},h("span",{},"Parameters · JSON"),
      h("input",{value:state.params,oninput:e=>{state.params=e.target.value;invalidate();}})),
    ),
    h("div", { class: "row" }, startRun, showPlan),
    problem,
  );

  if (!show(mine, page(
    head("New run", "Choose a recipe and provide a goal or material. Preview the plan whenever you like."),
    warning ? h("p", { class: "notice" }, warning) : null,
    form, planBox,
  ))) return;
  paintRecipe();
  paintSource();
  paintMaterial();
}

function planCard(result, { onApprove, origin }) {
  const { plan, names } = result;
  const refused = plan.refusals.length > 0;
  const button = h("button", { class: "primary", type: "button", disabled: refused || !result.can_approve },
    "Approve and run");
  button.addEventListener("click", () => onApprove(plan.plan_id, button));
  return h("section", { class: "card stack" },
    h("div", { class: "row spread" }, h("h3", {}, "The plan"), h("code", { class: "muted", title: "This approval holds for exactly this plan" }, plan.plan_id)),
    (result.warnings || []).map((warning) => h("div", { class: "notice" }, warning)),
    h("p", {}, h("strong", {}, plan.recipe), " · ", origin === "project" ? "Project recipe" : "Built-in recipe",
      " · ",plan.format," · ",plan.max_sessions," sessions at most, including retries"),
    plan.goal ? h("p", {class:"prose"},plan.goal) : null,
    ["discussion","debate"].includes(plan.format) ? h("p", {}, plan.visibility, " · ", plan.max_rounds, " rounds") : null,
    plan.lead ? h("p", {}, "Lead · ",plan.lead," · ",plan.spec.lead.authority,
      plan.visibility ? " · " + plan.visibility : "",["panel","consultation"].includes(plan.format) ? " · up to " + plan.max_rounds + " questions" : "") : null,
    plan.seats.map(s => h("p", {}, h("strong", {},s.id)," · ",[s.tool,s.model,s.effort,s.tool === "human" ? null :
      s.companies.length ? s.companies.map(id => names[id] || id).join(", ") : "Provider unknown",s.reads].filter(Boolean).join(" · "))),
    Object.entries(plan.spec.outputs).map(([name,o]) => h("p", {}, h("strong", {},name), " · ",o.type," by ",o.source,o.primary || Object.keys(plan.spec.outputs).length === 1 ? " · primary" : "")),
    h("details", {}, h("summary", {}, "Full plan and limits"),h("pre",{class:"material"},result.description)),
    Object.entries(result.previews).map(([path,text])=>h("details",{},h("summary",{},path),h("pre",{class:"material"},text))),
    h("details",{},h("summary",{},"Resolved recipe and access"),h("pre",{class:"material"},JSON.stringify(plan,null,2))),
    plan.capacity_lines?.length
      ? h("section", {class:"stack"}, h("h3", {}, "Shared quota"),
          plan.capacity_lines.map(line => h("p", {}, line))) : null,
    (plan.warnings || []).length
      ? h("div", { class: "notice" }, "Warnings:",
          h("ul", {}, plan.warnings.map((warning) => h("li", {}, warning))))
      : null,
    refused
      ? h("div", { class: "error" }, "This plan is refused, and nothing will run:",
          h("ul", {}, plan.refusals.map((reason) => h("li", {}, reason))))
      : null,
    h("div", { class: "approve" },
      button,
      refused
        ? h("span", { class: "hint" }, "Change the recipe or the tools' setup, then show the plan again.")
        : result.can_approve
          ? h("span", { class: "hint" }, `Runs exactly this plan: at most ${plan.max_sessions} sessions on your own accounts. If anything changes first, it asks again.`)
          : h("span", { class: "hint" }, "This plan requires approval from a terminal. Start comitia ui in your terminal."),
    ),
  );
}

/* ---------------- recipes ---------------- */

async function viewRecipes(mine) {
  const { recipes, warning } = await loadPage("GET", "/api/recipes");
  const rows = recipes.map((item) =>
    h("tr", { class: "link recipe-row", onclick: () => { location.hash = `#/recipe/${encodeURIComponent(item.name)}`; } },
      h("td", {}, h("a", { href: `#/recipe/${encodeURIComponent(item.name)}` }, item.name)),
      h("td", {}, h("span", { class: `tag ${item.source === "builtin" ? "plain" : "new"}` }, item.source === "builtin" ? "built-in recipe" : "yours")),
      h("td", { class: "who" }, item.error
        ? h("span", { class: "error" }, item.error)
        : item.participants.map((p) => `${p.id}: ${p.model || p.tool}${p.effort ? ` (${p.effort})` : ""}`).join("  ·  ")),
    ),
  );
  show(mine, page(
    head("Recipes", "A recipe defines who participates, how they interact and what they produce.",
      warning ? null : h("a", { class: "button primary", href: "#/recipe/+new" }, "New recipe")),
    warning ? h("p", { class: "notice" }, warning) : null,
    h("div", { class: "card flush" },
      h("table", {},
        h("thead", {}, h("tr", {}, h("th", {}, "Name"), h("th", {}, ""), h("th", {}, "Participants"))),
        h("tbody", {}, rows))),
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

async function viewSetup(mine) {
  const project = await loadPage("GET", "/api/project?tools=skip");
  if (mine !== view) return;
  const host = project.host;
  const strict = project.approval === "strict";
  const configured = host.skill_installed && (!strict || host.asks_before_runs);
  const mark = (ok, yes, no) => h("p", { class: "row" }, h("span", { class: `dot ${ok ? "done" : "failed"}` }), ok ? yes : no);
  const result = h("div", {});
  const button = h("button", { class: configured ? "" : "primary", type: "button" },
    configured ? "Set up again" : "Set up Claude Code here");
  button.addEventListener("click", async () => {
    button.disabled = true;
    try {
      const plan = await api("POST", "/api/setup/preview", {});
      if (plan.changes.length && !confirm("Apply these Claude Code setup changes?\n\n" + plan.changes.join("\n"))) {
        button.disabled = false;
        return;
      }
      const { changes } = plan.changes.length ? await api("POST", "/api/setup", {}) : plan;
      if (changes.some(change => change.startsWith("kept existing"))) {
        result.replaceChildren(...changes.map(change => h("p", { class: "hint" }, change)));
        button.disabled = false;
        return;
      }
      toast(changes.length ? "Claude Code is set up" : "Already set up; nothing changed");
      route();
    } catch (error) {
      button.disabled = false;
      result.replaceChildren(h("p", { class: "error" }, error.message));
    }
  });
  show(mine, page(
    head("Setup", project.root),
    h("section", { class: "card stack" },
      h("h3", {}, "Use it from Claude Code"),
      h("p", { class: "muted" }, "Ask Claude Code to review a document or convene a panel. Check the plan before starting."),
      mark(host.skill_installed, "The current discuss skill is installed.", "Install or update the discuss skill in this project."),
      strict ? mark(host.asks_before_runs, "Claude Code prompts for approval and blocks wrapped commands.",
        "Set up the approval rules and hook before using strict mode from Claude Code.")
        : h("p", { class: "small" }, project.approval === "none"
          ? "This project allows unattended runs. Existing host rules still apply."
          : "Claude Code uses its own permission settings. A recipe can require strict approval."),
      mark(host.on_path, "Comitia is on PATH.", host.install_help),
      h("div", {}, button),
      result,
      h("p", { class: "hint" }, "Claude Code applies a project's rules only after you accept its trust dialog there, so open it in this project once."),
    ),
    h("section", { class: "card stack" },
      h("h3", {}, "This page"),
      mark(project.can_approve,
        project.from_terminal
          ? "You started this page in a terminal and can approve runs here."
          : "You can approve runs here unless the plan requires strict approval. Start comitia ui in your terminal for strict plans.",
        "Start comitia ui in your terminal to approve actions under the current policy."),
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
  [/^#\/runs$/, viewRuns],
  [/^#\/new$/, viewNew],
  [/^#\/run\/(\d+)$/, viewRun],
  [/^#\/compare\/(\d+)\/(\d+)$/, viewCompare],
  [/^#\/recipes$/, viewRecipes],
  [/^#\/recipe\/(.+)$/, viewRecipe],
  [/^#\/setup$/, viewSetup],
];

async function viewRun(mine, id) {
  // Drafts are scoped by the verified project root. Never use a placeholder.
  const workspace = await loadWorkspace();
  if (mine !== view) return;
  unmount = mountRun(id, stage, refreshRecent, values => {
    if (mine !== view) return;
    prefill = values;
    location.hash = "#/new";
  }, workspace.root);
}

async function route() {
  unmount?.();
  unmount = null;
  const mine = ++view;
  stage.scrollTop = 0;
  markNav();
  show(mine, page(h("p", { role: "status" }, "Loading…")));
  if (!location.hash) {
    try {
      const { runs } = await loadPage("GET", "/api/runs");
      if (mine === view && !location.hash) location.hash = runs.length ? "#/runs" : "#/new";
    } catch (error) {
      loadError(mine, error);
    }
    return;
  }
  refreshRecent(true);
  for (const [pattern, render] of ROUTES) {
    const match = pattern.exec(location.hash);
    if (!match) continue;
    try {
      await render(mine, ...match.slice(1).map(decodeURIComponent));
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
    document.title = `comitia · ${data.name}`;
    label.textContent = data.root;
    note.textContent = "Start comitia ui in your terminal to approve runs and dismiss findings under this policy.";
    note.hidden = data.can_approve;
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
  window.addEventListener("hashchange", route);
  loadWorkspace().catch(() => {}); // Failures are shown in the sidebar.
  route();
}

start();
