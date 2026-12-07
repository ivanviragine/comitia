/**
 * The comitia page. No framework and no build step: every element is made
 * with `h()`, so text from a model or a file is always a text node, never HTML.
 *
 * The access token arrives in the URL the terminal printed and goes back as a
 * header on every request.
 */
"use strict";

const TOKEN = new URLSearchParams(location.search).get("token") || "";
const stage = document.getElementById("stage");
const ACTIVE = new Set(["starting", "running"]);

let project = null;
let recent = [];
/** Bumped on every navigation, so a slow answer never paints over a newer view. */
let view = 0;
let pollTimer = null;
let recentTimer = null;
/** What "Check again" and "Use in a new review" hand to the new-review form. */
let prefill = null;

/* ---------------- helpers ---------------- */

const PROPS = new Set(["value", "checked", "disabled", "hidden", "selected", "open", "rows"]);

function h(tag, attrs, ...kids) {
  const node = document.createElement(tag);
  const later = {};
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "class") node.className = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (PROPS.has(key)) later[key] = value;
    else node.setAttribute(key, value === true ? "" : value);
  }
  for (const kid of kids.flat(Infinity)) {
    if (kid === null || kid === undefined || kid === false) continue;
    node.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  }
  // After the children, so a <select> already has the option its value names.
  for (const [key, value] of Object.entries(later)) node[key] = value;
  return node;
}

async function api(method, path, body) {
  const response = await fetch(path, {
    method,
    headers: {
      "X-Comitia-Token": TOKEN,
      ...(body === undefined ? {} : { "Content-Type": "application/json" }),
    },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const payload = await response.json().catch(() => ({}));
  if (response.status === 401) {
    throw new Error(
      "This page's access token is no longer valid. comitia was most likely restarted: " +
        "open the address it printed most recently.",
    );
  }
  if (!response.ok) throw new Error(payload.error || `${method} ${path} failed (${response.status})`);
  return payload;
}

function toast(text) {
  const el = document.getElementById("toast");
  el.textContent = text;
  el.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => { el.hidden = true; }, 2600);
}

const when = (iso) =>
  iso
    ? new Date(iso).toLocaleString(undefined, {
        month: "short", day: "numeric", hour: "2-digit", minute: "2-digit",
      })
    : "";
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

function statusTag(status) {
  const kind = { done: "resolved", partial: "open", running: "new", starting: "new" }[status] || "blocker";
  return h("span", { class: `tag ${kind}` }, status);
}

function page(...kids) {
  return h("div", { class: "page" }, kids);
}

function head(title, sub, ...actions) {
  return h("header", { class: "head" },
    h("div", {}, h("h1", {}, title), sub ? h("p", { class: "sub" }, sub) : null),
    h("div", { class: "actions" }, actions),
  );
}

function show(mine, node) {
  if (mine !== view) return false;
  stage.replaceChildren(node);
  return true;
}

/* ---------------- sidebar ---------------- */

async function refreshRecent() {
  clearTimeout(recentTimer);
  try {
    recent = (await api("GET", "/api/runs")).runs;
  } catch {
    recent = [];
  }
  const list = document.getElementById("recent-runs");
  const here = location.hash;
  list.replaceChildren(
    ...recent.slice(0, 10).map((run) =>
      h("li", {},
        h("a", { href: `#/run/${run.run}`, "aria-current": here === `#/run/${run.run}` ? "page" : null },
          h("span", { class: `dot ${run.status}`, title: run.status }),
          h("span", { class: "what" }, run.material.map(materialLabel).join(", ")),
          h("span", { class: "num" }, `#${run.run}`),
        ),
      ),
    ),
  );
  if (!recent.length) list.append(h("li", { class: "muted small" }, h("span", { class: "what" }, "  None yet")));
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
  const { runs } = await api("GET", "/api/runs");
  if (!runs.length) {
    show(mine, page(
      head("Runs", "Several models review a document; every finding keeps its ID from run to run."),
      h("div", { class: "card empty" },
        h("p", {}, "No reviews in this project yet."),
        h("p", {}, h("a", { class: "button primary", href: "#/new" }, "Start the first review")),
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
        h("div", {}, h("a", { href: `#/run/${run.run}` }, run.material.map(materialLabel).join(", "))),
        h("div", { class: "muted small" },
          run.recipe, run.prior !== null ? ` · checked against run ${run.prior}` : " · first review"),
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
  const data = await api("GET", `/api/compare/${first}/${second}`);
  const [a, b] = data.runs;
  const blocker = (item) => item.severity === "blocker" ? h("span", { class: "tag blocker" }, "blocker") : null;
  const side = (run) => h("div", { class: "card stack" },
    h("h3", {}, h("a", { href: `#/run/${run.run}` }, `Run ${run.run}`), " ", statusTag(run.status)),
    h("p", { class: "muted small" }, run.recipe, " · ", run.talk, " · ", run.material.map(materialLabel).join(", "),
      run.prior !== null ? ` · against run ${run.prior}` : ""),
    h("p", { class: "small" }, run.participants.map((seat) => `${seat.id}: ${seat.model}`).join("  ·  ")),
    run.sessions
      ? h("p", { class: "small muted" }, `${run.sessions.count} sessions, ${span(run.sessions.session_seconds)} of model time`,
          run.sessions.reported_cost_usd !== null ? `, $${run.sessions.reported_cost_usd.toFixed(2)} as reported` : "")
      : null,
    run.counts ? countTags(run.counts) : h("p", { class: "muted" }, "No report."),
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
    : h("p", { class: "hint" }, "These runs are not checks of one another, so a finding's ID means a different point in each: their findings are listed side by side, not matched.");
  show(mine, page(
    head(`Run ${a.run} and run ${b.run}`, data.related ? `Run ${b.run} is a check again in a line that includes run ${a.run}, so each finding keeps its ID.` : "Side by side."),
    h("div", { class: "grid g2" }, side(a), side(b)),
    table,
  ));
}

/** A material path as people say it: a saved diff is named by where it came from. */
function materialLabel(path) {
  const pr = /\/diffs\/pr-(\d+)\.diff$/.exec(path);
  if (pr) return `PR #${pr[1]}`;
  const range = /\/diffs\/diff-(.+)\.diff$/.exec(path);
  return range ? `diff ${range[1]}` : path;
}

function diffSlug(revisions) {
  return revisions.replace(/[^A-Za-z0-9_.~^@-]+/g, "_").slice(0, 60).replace(/^[_.]+|[_.]+$/g, "") || "range";
}

/* ---------------- new review ---------------- */

async function viewNew(mine) {
  const [{ recipes }, { runs }] = await Promise.all([api("GET", "/api/recipes"), api("GET", "/api/runs")]);
  const given = prefill || {};
  prefill = null;
  const state = {
    recipe: given.recipe || (recipes[0] && recipes[0].name) || "",
    source: given.pr ? "pr" : given.diff ? "diff" : "files",
    material: [...(given.material || [])],
    pr: given.pr ? String(given.pr) : "",
    diff: given.diff || "",
    goal: given.goal || "",
    prior: given.prior || "",
  };
  const earlier = runs.filter((run) => run.counts);

  const planBox = h("div", {});
  const problem = h("p", { class: "error", hidden: true });
  const recipeNote = h("p", { class: "hint" });
  const importedNote = given.pickRecipe
    ? h("p", { class: "notice" }, "The run you are checking again was imported from a crossby converse journal, so it has no recipe of its own: choose the recipe for this check.")
    : null;
  const chips = h("div", { class: "chips" });
  const suggestion = h("p", { class: "hint" });
  const browser = h("div", { class: "browser", hidden: true });
  const showPlan = h("button", { class: "primary", type: "button", onclick: check }, "Show the plan");

  function invalidate() {
    planBox.replaceChildren();
    problem.hidden = true;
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
    recipeNote.append(
      found.participants.map((p) => `${p.id}: ${p.model || p.tool + " default"}${p.effort ? ` (${p.effort})` : ""}`).join("  ·  "),
      "  ",
      h("a", { href: `#/recipe/${encodeURIComponent(found.name)}` }, found.source === "starter" ? "View starter" : "Edit"),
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
    const wanted = reviewed();
    const same = earlier.find(
      (run) => run.recipe === state.recipe && run.material.map(materialLabel).join("\n") === wanted,
    );
    if (!same || String(same.run) === state.prior || !wanted) return;
    suggestion.append(
      `Run ${same.run} reviewed this with the same recipe. `,
      h("button", { type: "button", class: "tiny", onclick: () => { priorSelect.value = String(same.run); state.prior = String(same.run); invalidate(); paintSuggestion(); } },
        `Check against run ${same.run}`),
    );
  }

  /** What this form would review, named the way a run's material is. */
  function reviewed() {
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
        h("span", {}, `${project.name}/${listing.path}`),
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
    return { recipe: state.recipe, ...what, goal: state.goal, prior: state.prior };
  }

  async function check() {
    problem.hidden = true;
    showPlan.disabled = true;
    showPlan.textContent = state.source === "files" ? "Checking the installed tools…" : "Fetching the diff and checking the tools…";
    try {
      const result = await api("POST", "/api/check", payload());
      if (mine !== view) return;
      planBox.replaceChildren(planCard(result, { onApprove: approve }));
      planBox.scrollIntoView({ behavior: "smooth", block: "nearest" });
      showPlan.textContent = "Show the plan again";
    } catch (error) {
      problem.textContent = error.message;
      problem.hidden = false;
      showPlan.textContent = "Show the plan";
    }
    showPlan.disabled = false;
  }

  async function approve(planId, button) {
    button.disabled = true;
    try {
      const started = await api("POST", "/api/runs", { ...payload(), plan_id: planId });
      refreshRecent();
      location.hash = `#/run/${started.run}`;
    } catch (error) {
      button.disabled = false;
      problem.textContent = error.message;
      problem.hidden = false;
      problem.scrollIntoView({ behavior: "smooth", block: "nearest" });
    }
  }

  const priorSelect = h("select", { value: state.prior, onchange: (e) => { state.prior = e.target.value; invalidate(); paintSuggestion(); } },
    h("option", { value: "" }, "First review: no earlier run"),
    earlier.map((run) =>
      h("option", { value: String(run.run) }, `Run ${run.run} · ${run.recipe} · ${run.material.map(materialLabel).join(", ")} · ${when(run.started)}`)),
  );

  const filesPart = h("div", { class: "stack" },
    chips,
    h("div", {},
      h("button", { type: "button", class: "tiny", onclick: () => { browser.hidden = !browser.hidden; if (!browser.hidden && !browser.childElementCount) browse(""); } }, "Choose files…")),
    browser,
  );
  const prPart = h("div", { class: "stack" },
    h("input", { class: "auto", inputmode: "numeric", value: state.pr, placeholder: "Number, such as 553", "aria-label": "Pull request number", oninput: (e) => { state.pr = e.target.value; invalidate(); paintSuggestion(); } }),
    h("p", { class: "hint" }, "Its diff is fetched with gh when you show the plan. Reviewers read other files from this folder, so check the pull request out first."),
  );
  const diffPart = h("div", { class: "stack" },
    h("input", { class: "auto", value: state.diff, placeholder: "main...HEAD", "aria-label": "Git range", oninput: (e) => { state.diff = e.target.value; invalidate(); paintSuggestion(); } }),
    h("p", { class: "hint" }, "Any range git diff takes, in this project."),
  );
  function paintSource() {
    filesPart.hidden = state.source !== "files";
    prPart.hidden = state.source !== "pr";
    diffPart.hidden = state.source !== "diff";
  }

  const form = h("div", { class: "card steps" },
    h("label", { class: "field" },
      h("span", {}, "Recipe ", h("em", {}, "who reviews, and how")),
      h("select", { value: state.recipe, onchange: (e) => { state.recipe = e.target.value; invalidate(); paintRecipe(); paintSuggestion(); } },
        recipes.map((item) => h("option", { value: item.name }, item.source === "starter" ? `${item.name} (starter)` : item.name))),
      importedNote,
      recipeNote,
    ),
    h("div", { class: "field" },
      h("span", {}, "Material ", h("em", {}, "what to review")),
      h("select", { class: "auto", value: state.source, "aria-label": "Kind of material", onchange: (e) => { state.source = e.target.value; invalidate(); paintSource(); paintSuggestion(); } },
        h("option", { value: "files" }, "Files in the project"),
        h("option", { value: "pr" }, "A pull request"),
        h("option", { value: "diff" }, "A Git range")),
      filesPart, prPart, diffPart,
    ),
    h("label", { class: "field" },
      h("span", {}, "Goal ", h("em", {}, "optional: the question every reviewer gets")),
      h("textarea", { rows: 2, value: state.goal, placeholder: "What would stop an engineer from building this as written?", oninput: (e) => { state.goal = e.target.value; invalidate(); } }),
    ),
    h("label", { class: "field" },
      h("span", {}, "Check against ", h("em", {}, "every finding of that run gets a verdict: resolved, still open, or dismissed")),
      priorSelect,
      suggestion,
    ),
    h("div", { class: "row" }, showPlan, h("span", { class: "hint" }, "Starts no model. You approve the plan before anything runs.")),
    problem,
  );

  if (!show(mine, page(head("New review", "Choose who reviews what. Nothing runs until you approve the plan."), form, planBox))) return;
  paintRecipe();
  paintSource();
  paintMaterial();
}

function planDetails(plan, names, instructions = {}, previews = {}) {
  const company = (key) => names[key] || key;
  return [
    h("dl", { class: "kv" },
      h("dt", {}, "Material"),
      h("dd", {}, plan.material.map((item) =>
        h("div", {}, h("code", { title: item.path }, materialLabel(item.path)), h("span", { class: "muted" }, ` · ${size(item.bytes)} · sha256 ${item.sha256.slice(0, 12)}`),
          previews[item.path]
            ? h("details", { class: "more told" }, h("summary", {}, "Show the diff"), h("pre", { class: "material" }, previews[item.path]))
            : null))),
      plan.goal ? [h("dt", {}, "Goal"), h("dd", {}, plan.goal)] : null,
      plan.prior !== null ? [h("dt", {}, "Against"), h("dd", {}, `Run ${plan.prior}: every earlier finding gets a verdict`)] : null,
      h("dt", {}, "Material reaches"),
      h("dd", {},
        plan.companies.map(company).join(", ") || "could not be determined",
        h("span", { class: "muted" },
          plan.providers ? ` · the recipe allows: ${plan.providers.map(company).join(", ")}` : " · the recipe lists no providers")),
      h("dt", {}, "Sessions"),
      h("dd", {}, `At most ${plan.max_sessions}, each up to ${timeout(plan.turn_timeout)}`),
    ),
    h("div", {},
      plan.seats.map((seat) =>
        h("div", { class: "plan-seat" },
          h("div", { class: "who" }, h("b", {}, seat.id), h("span", { class: "muted small" }, seat.role)),
          h("dl", { class: "kv" },
            h("dt", {}, "Runs on"),
            h("dd", {}, `${seat.tool}${seat.version ? " " + seat.version : ""} · ${seatModel(seat)}`),
            h("dt", {}, "Sends material to"),
            h("dd", {},
              seat.companies.length ? seat.companies.map(company).join(", ") : "could not be determined",
              seat.route_source ? h("span", { class: "muted" }, ` · ${seat.route_source}`) : null),
            instructions[seat.id] ? h("dt", {}, "Is told") : null,
            instructions[seat.id]
              ? h("dd", {}, h("details", { class: "more told" },
                  h("summary", {}, firstLine(instructions[seat.id])),
                  h("pre", { class: "material" }, instructions[seat.id])))
              : null,
            h("dt", {}, "Can read"),
            h("dd", {}, seat.reads),
            (seat.skills || []).length ? h("dt", {}, "Skills") : null,
            (seat.skills || []).length
              ? h("dd", {}, seat.skills.map((skill) => `${skill.name} (${skill.path}, ${skill.files} files)`).join(", "))
              : null,
            (seat.mcp || []).length ? h("dt", {}, "MCP servers") : null,
            (seat.mcp || []).length
              ? h("dd", {}, seat.mcp.map((server) => h("div", {}, h("code", {}, server.name), ` ${server.summary}`)),
                  h("strong", {}, "Their tools run without asking and can do whatever the server does."))
              : null,
            seat.commands ? h("dt", {}, "Can run") : null,
            seat.commands ? h("dd", {}, "search and read commands. ", h("strong", {}, "A command that also writes is not blocked.")) : null,
            h("dt", {}, "Cannot"),
            h("dd", {}, seat.commands ? "edit files with its edit tools" : "edit files, or change them through a shell"),
          ),
        ),
      ),
    ),
  ];
}

function firstLine(text) {
  const flat = text.trim().split(/\s+/).join(" ");
  return flat.length > 90 ? `${flat.slice(0, 90).trimEnd()}… (show all)` : flat;
}

function planCard(result, { onApprove }) {
  const { plan, names } = result;
  const refused = plan.refusals.length > 0;
  const button = h("button", { class: "primary", type: "button", disabled: refused || !result.can_approve },
    "Approve and run");
  button.addEventListener("click", () => onApprove(plan.plan_id, button));
  return h("section", { class: "card stack" },
    h("div", { class: "row spread" }, h("h3", {}, "The plan"), h("code", { class: "muted", title: "This approval holds for exactly this plan" }, plan.plan_id)),
    (result.warnings || []).map((warning) => h("div", { class: "notice" }, warning)),
    planDetails(plan, names, result.instructions, result.previews),
    (plan.capacity_lines || []).length
      ? h("section", { class: "stack" }, h("h4", {}, "Panel capacity"),
          h("ul", {}, plan.capacity_lines.map((line) => h("li", {}, line))))
      : null,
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
          : h("span", { class: "hint" }, "This page was not started from a terminal, so it cannot approve a run. Run `comitia ui` in your own terminal."),
    ),
  );
}

/* ---------------- one run ---------------- */

async function viewRun(mine, id) {
  /** What survives a repaint: which findings are open, and the filter. */
  const ui = { open: new Set(), filter: "all", loaded: false };

  async function load() {
    const data = await api("GET", `/api/runs/${id}`);
    if (mine !== view) return;
    const scroll = stage.scrollTop;
    stage.replaceChildren(runPage(data, ui, load));
    if (ui.loaded) stage.scrollTop = scroll;
    ui.loaded = true;
    if (ACTIVE.has(data.status)) pollTimer = setTimeout(() => load().catch(() => {}), 1500);
    else refreshRecent();
  }
  await load();
}

function runPage(data, ui, reload) {
  const plan = data.plan;
  const active = ACTIVE.has(data.status);
  const stop = h("button", { class: "danger", type: "button", hidden: data.status !== "running" }, "Stop");
  stop.addEventListener("click", async () => {
    stop.disabled = true;
    try { await api("POST", `/api/runs/${data.run}/stop`, {}); toast("Stopping…"); } catch (error) { toast(error.message); }
  });
  const again = h("button", { class: data.report ? "primary" : "", type: "button", hidden: active, onclick: () => {
    const origins = Object.values(data.sources || {});
    prefill = {
      // An imported consultation has no recipe of its own: the user picks one.
      recipe: plan.imported ? "" : plan.recipe,
      pickRecipe: Boolean(plan.imported),
      material: plan.material.map((item) => item.path).filter((path) => !(data.sources || {})[path]),
      pr: (origins.find((origin) => origin.pr) || {}).pr,
      diff: (origins.find((origin) => origin.diff) || {}).diff,
      goal: plan.goal || "", prior: data.report ? String(data.run) : "",
    };
    location.hash = "#/new";
  } }, data.report ? "Check again" : "Run it again");
  // A run that ended without its report can take up from where it stopped.
  const resumable = ["stopped", "failed", "interrupted"].includes(data.status);
  const resumeBox = h("div", { class: "card stack", hidden: true });
  const resume = h("button", { class: "primary", type: "button", hidden: !resumable, onclick: async () => {
    resume.disabled = true;
    try {
      const left = await api("GET", `/api/runs/${data.run}/resume`);
      const go = h("button", { class: "primary", type: "button", disabled: !left.can_approve || left.refusals.length > 0, onclick: async () => {
        go.disabled = true;
        try { await api("POST", `/api/runs/${data.run}/resume`, {}); toast("Resuming…"); reload(); }
        catch (error) { toast(error.message); go.disabled = false; }
      } }, `Resume (${left.max_sessions} sessions at most)`);
      resumeBox.replaceChildren(
        h("h3", {}, "Resume this run"),
        h("p", {}, h("b", {}, "Keeps: "), left.kept.join("; ") || "nothing"),
        h("p", {}, h("b", {}, "Runs: "), left.todo.join("; ")),
        left.refusals.length
          ? h("div", { class: "fail" }, h("b", {}, "The plan no longer holds: "), left.refusals.join(" "))
          : left.changes.length
            ? h("p", { class: "notice" }, "A tool has updated since the plan, and resuming uses it: ", left.changes.join("; "))
            : h("p", { class: "hint" }, "Every participant was checked again just now and is as the plan shows."),
        left.can_approve ? null : h("p", { class: "hint" }, "This page was not opened from your terminal, so it cannot approve. Run `comitia resume " + data.run + "` there."),
        h("div", { class: "row" }, go),
      );
      resumeBox.hidden = false;
    } catch (error) {
      toast(error.message);
    } finally {
      resume.disabled = false;
    }
  } }, "Resume…");

  const sub = [
    plan.recipe,
    plan.lead ? ` · a ${plan.format} led by ${plan.lead}` : "",
    " · ", plan.material.map((item) => materialLabel(item.path)).join(", "),
    plan.prior !== null ? [" · checked against ", h("a", { href: `#/run/${plan.prior}` }, `run ${plan.prior}`)] : " · first review",
    data.started ? ` · ${when(data.started)}` : "",
  ];
  const parts = [head(h("span", { class: "row" }, `Run ${data.run}`, statusTag(data.status)), sub, stop, resume, again), resumeBox];

  if (plan.goal) parts.push(h("p", { class: "muted" }, "Goal: ", plan.goal));
  if (data.reason) parts.push(h("p", { class: data.status === "partial" ? "notice" : "error" }, data.reason));
  if (data.status === "interrupted") parts.push(h("p", { class: "error" }, "The process running this review ended before the review did. There is no report."));

  if (active || !data.report) {
    parts.push(h("section", { class: "section" }, h("h2", {}, active ? "Who is writing" : "Participants"), seatCards(data.seats)));
  }
  if (data.report) parts.push(reportView(data, ui, reload));
  if (data.report && (data.report.discussion || []).length) {
    parts.push(h("section", { class: "section stack" },
      h("h2", {}, "The discussion"),
      data.report.discussion.map((ref) => h("div", {},
        h("p", { class: "small muted" }, `@${ref.participant} → `,
          ref.final ? "final answer" : ref.recipients.map((who) => `@${who}`).join(", ")),
        turnLink(ref)))));
  }
  if (data.report) parts.push(postSection(data, reload));
  parts.push(runExtras(data));
  return page(parts);
}

function seatCards(seats) {
  const words = { waiting: "Waiting", writing: "Writing", answered: "Answered", stopped: "Stopped", failed: "Failed" };
  return h("div", { class: "seats" },
    seats.map((seat) =>
      h("div", { class: "seat" },
        h("div", { class: "top" }, h("span", { class: `dot ${seat.state}` }), h("b", {}, seat.participant)),
        h("div", { class: "model" }, seat.model),
        h("div", { class: "state" },
          words[seat.state] || seat.state,
          seat.phase ? h("span", { class: "muted" }, ` · ${seat.phase}`) : null,
          "seconds" in seat ? h("span", { class: "time" }, ` · ${span(seat.seconds)}`) : null,
        ),
        seat.state === "failed" && seat.error ? h("p", { class: "small muted" }, seat.error) : null,
      ),
    ),
  );
}

function turnLink(ref) {
  const pre = h("pre", {}, "Loading…");
  const box = h("details", { class: "turn" },
    h("summary", {}, h("b", {}, ref.participant), ` · run ${ref.run} · turn ${ref.turn}`),
    pre,
  );
  let asked = false;
  box.addEventListener("toggle", async () => {
    if (!box.open || asked) return;
    asked = true;
    try {
      const turn = await api("GET", `/api/runs/${ref.run}/turns/${encodeURIComponent(ref.turn)}`);
      pre.textContent = turn.text || "(empty)";
    } catch (error) {
      pre.textContent = error.message;
    }
  });
  return box;
}

function reportView(data, ui, reload) {
  const report = data.report;
  const names = data.names;
  const checked = report.prior !== null;
  const kindOf = (f) => (f.status === "open" && f.new && checked ? "new" : f.status);
  const findings = report.findings;
  const total = findings.length;
  const blockers = findings.filter((f) => f.severity === "blocker" && f.status === "open").length;

  const filters = [["all", "All", total]].concat(
    ["new", "open", "resolved", "dismissed"]
      .filter((key) => key in report.counts)
      .map((key) => [key, key[0].toUpperCase() + key.slice(1), report.counts[key]]),
  );
  if (blockers) filters.push(["blocker", "Open blockers", blockers]);
  const matches = (f) =>
    ui.filter === "all" ||
    (ui.filter === "blocker" ? f.severity === "blocker" && f.status === "open" : kindOf(f) === ui.filter);

  const lists = h("div", { class: "section" });
  const bar = h("div", { class: "summary" });

  function paint() {
    bar.replaceChildren(
      ...filters.map(([key, label, count]) =>
        h("button", { type: "button", class: "filter", "aria-pressed": String(ui.filter === key), onclick: () => { ui.filter = key; paint(); } },
          label, " ", h("b", {}, count)),
      ),
    );
    const shown = findings.filter(matches);
    const card = (f) => findingCard(f, { data, ui, names, kind: kindOf(f), reload });
    const group = (title, items) =>
      h("section", { class: "section" }, h("h2", {}, title),
        items.length ? h("div", {}, items.map(card)) : h("p", { class: "muted" }, "None."));
    if (checked) {
      const order = { resolved: 0, open: 1, dismissed: 2 };
      const earlier = shown.filter((f) => !f.new).sort((a, b) => order[a.status] - order[b.status]);
      lists.replaceChildren(
        group(`Earlier findings, from run ${report.prior}`, earlier),
        group("New in this run", shown.filter((f) => f.new)),
      );
    } else {
      lists.replaceChildren(group("Findings, most important first", shown));
    }
  }
  paint();

  const writer = report.written_by;
  const about = h("p", { class: "muted small" },
    report.participants.map((seat) =>
      `${seat.id}: ${seat.model || seat.tool + " default"}${seat.effort ? ` (${seat.effort})` : ""}, ${names[seat.family] || seat.family || "family unknown"}`).join("  ·  "),
    h("br"),
    report.participants.some((seat) => seat.stated !== null && seat.stated !== undefined)
      ? ["Stated in this run: ", report.participants
          .filter((seat) => seat.stated !== null && seat.stated !== undefined)
          .map((seat) => `${seat.id} ${seat.stated === 0 ? "nothing" : seat.stated}`).join("  ·  "), h("br")]
      : null,
    report.participants.some((seat) => seat.tool_steps !== null && seat.tool_steps !== undefined)
      ? ["Used tools before answering: ", report.participants
          .filter((seat) => seat.tool_steps !== null && seat.tool_steps !== undefined)
          .map((seat) => `${seat.id} ${seat.tool_steps === 0 ? "not at all" : seat.tool_steps}`).join("  ·  "), h("br")]
      : null,
    report.failures.some((f) => f.who === "the report writer" && f.phase === "report")
      ? "Report writer failed; findings are listed unmerged"
      : writer.ran
        ? `Report written by ${writer.model || writer.tool + "'s default model"} (${names[writer.family] || writer.family || "family unknown"}${writer.family_also_participates ? ", also a participant's family" : ""})`
        : "No new findings to merge, so no report writer ran",
    ` · ${report.sessions.count} sessions, ${span(report.sessions.session_seconds)} of model time`,
    report.sessions.reported_cost_usd !== null
      ? `, $${report.sessions.reported_cost_usd.toFixed(2)} as reported by ${report.sessions.cost_reported_by.join(", ")}`
      : "",
  );

  return h("div", { class: "stack" },
    report.failures.map((f) => h("div", { class: "fail" }, h("b", {}, `${f.who} failed`), ` (${f.phase}): ${f.cause}`)),
    bar,
    about,
    Object.entries(report.sessions.tokens_by_tool || {}).map(([tool, group]) =>
      h("p", { class: "small muted" }, `Reported tokens · ${tool} · `,
        Object.entries({ input_tokens: "input", output_tokens: "output", cached_tokens: "cached", total_tokens: "total" })
          .map(([field, label]) => `${label} ${group[field] == null ? "unavailable" : `${group[field].toLocaleString()} (${group.reported_turns[field]}/${group.turns} turns)`}`)
          .join(", "))),
    lists,
    h("section", { class: "section" },
      h("h2", {}, "Open disagreements"),
      report.disagreements.length
        ? h("div", {}, report.disagreements.map((item) =>
            h("div", { class: "disagreement" },
              h("b", {}, item.topic),
              item.positions.map((position) =>
                h("div", { class: "position" },
                  h("p", {}, h("b", {}, position.participant), ": ", position.position),
                  h("div", { class: "turns" }, position.turns.map(turnLink)))),
            )))
        : h("p", { class: "muted" }, "None."),
    ),
  );
}

function findingCard(f, { data, ui, names, kind, reload }) {
  const run = data.run;
  const families = f.families.map((key) => names[key] || key).join(", ");
  const meta = [
    f.raised_by.join(", ") || "no participant",
    families,
    !f.new ? `first raised in run ${f.first_run}` : null,
  ].filter(Boolean).join(" · ");

  const body = h("div", { class: "body" });
  const actions = h("div", { class: "row" });
  const formBox = h("div", {});

  function ask(label, placeholder, submit) {
    const text = h("textarea", { rows: 2, placeholder });
    const problem = h("p", { class: "error", hidden: true });
    const save = h("button", { class: "primary tiny", type: "button" }, label);
    save.addEventListener("click", async () => {
      save.disabled = true;
      try {
        await submit(text.value);
        await reload();
      } catch (error) {
        save.disabled = false;
        problem.textContent = error.message;
        problem.hidden = false;
      }
    });
    formBox.replaceChildren(
      h("div", { class: "inline-form" }, text, save,
        h("button", { class: "ghost tiny", type: "button", onclick: () => formBox.replaceChildren() }, "Cancel")),
      problem,
    );
    text.focus();
  }

  const base = `/api/runs/${run}/findings/${f.id}`;
  actions.append(
    h("button", { class: "tiny", type: "button", onclick: () =>
      ask("Save note", "What was done about it. A note is a claim: only a check with evidence resolves a finding.",
        (text) => api("POST", `${base}/note`, { text })) }, "Add a note"),
  );
  if (f.status === "open") {
    actions.append(
      h("button", { class: "tiny danger", type: "button", disabled: !data.can_approve,
        title: data.can_approve ? "Reject this finding; later runs keep it dismissed and still show it" : "This page was not started from a terminal, so it cannot dismiss",
        onclick: () => ask("Dismiss", "Why you reject it. Later runs keep it dismissed, and show reviewers' objections.",
          (note) => api("POST", `${base}/dismiss`, { note })) }, "Dismiss…"),
    );
  }

  if (f.detail) body.append(h("p", {}, f.detail));
  const still = f.remarks.filter((remark) => remark.startsWith("still open, says "));
  if (still.length > 1) {
    const who = still.map((remark) => remark.slice("still open, says ".length).split(": ")[0]);
    body.append(h("details", { class: "more" },
      h("summary", {}, `This run: still open, say ${who.join(", ")}`),
      still.map((remark) => h("p", { class: "muted" }, remark.slice("still open, says ".length)))));
  }
  for (const remark of f.remarks) {
    if (still.length > 1 && still.includes(remark)) continue;
    body.append(h("p", { class: "muted" }, "This run: ", remark));
  }
  if (f.evidence) {
    const quote = f.evidence.kind === "quote";
    body.append(h("div", {},
      h("span", { class: "label" }, quote
        ? `Evidence: ${f.evidence.turn.participant} quoted the revised text, found in run ${f.evidence.run}'s copy of the material`
        : `Evidence: ${f.evidence.turn.participant} cited this deleted text, gone from run ${f.evidence.run}'s copy of the material`),
      h("blockquote", { class: quote ? "" : "gone" }, f.evidence.text),
    ));
  }
  if (f.dismissal) body.append(h("p", {}, h("b", {}, "Dismissed by the author: "), f.dismissal.note, h("span", { class: "muted" }, ` · ${when(f.dismissal.at)}`)));
  for (const note of f.notes) body.append(h("p", {}, h("b", {}, "Author's note: "), note.text, h("span", { class: "muted" }, ` · ${when(note.at)}`)));
  for (const objection of f.objections) {
    body.append(h("div", {},
      h("p", {}, h("b", {}, `Objection by ${objection.participant} (run ${objection.run}): `), objection.text),
      h("div", { class: "turns" }, turnLink(objection.turn))));
  }
  if (f.history.length > 1) {
    body.append(h("div", { class: "history" }, "History:",
      f.history.map((entry, index) => [
        index ? "→" : null,
        h("span", { class: `tag ${entry.status}`, title: entry.note || "" }, `run ${entry.run}: ${entry.status}`),
      ])));
  }
  const sources = [...(f.evidence ? [f.evidence.turn] : []), ...f.turns];
  const seen = new Set();
  const unique = sources.filter((ref) => { const key = `${ref.run}/${ref.turn}`; return seen.has(key) ? false : seen.add(key); });
  // A finding that has lived through many runs has many turns; this run's come first.
  const here = unique.filter((ref) => ref.run === run);
  const before = unique.filter((ref) => ref.run !== run);
  if (unique.length) {
    body.append(h("div", { class: "stack" },
      h("span", { class: "label" }, "Where it comes from"),
      here.length ? h("div", { class: "turns" }, here.map(turnLink)) : null,
      before.length && here.length
        ? h("details", { class: "more" },
            h("summary", {}, `${before.length} turn${before.length > 1 ? "s" : ""} from earlier runs`),
            h("div", { class: "turns" }, before.map(turnLink)))
        : h("div", { class: "turns" }, before.map(turnLink)),
    ));
  }
  body.append(actions, formBox);

  const card = h("details", { class: `finding ${f.status}`, open: ui.open.has(f.id) },
    h("summary", {},
      h("span", { class: "fid" }, f.id),
      h("span", { class: "title" },
        h("span", { class: "tags" },
          h("span", { class: `tag ${kind}` }, kind),
          f.severity === "blocker" ? h("span", { class: "tag blocker" }, "blocker") : null),
        f.title),
      h("span", { class: "meta" }, meta),
    ),
    body,
  );
  card.addEventListener("toggle", () => { if (card.open) ui.open.add(f.id); else ui.open.delete(f.id); });
  return card;
}

/** Sending the findings out: a review on the pull request this run read, or Markdown. */
function postSection(data, reload) {
  const open = data.report.findings.filter((f) => f.status === "open");
  const pull = Object.values(data.sources || {}).find((origin) => origin && origin.pr);
  const earlier = (data.posts || []).map((entry) =>
    h("p", { class: "small muted" }, `Posted to ${entry.where} on ${when(entry.at)}: `,
      entry.url ? h("a", { href: entry.url, target: "_blank", rel: "noreferrer" }, "open the review") : "no link returned",
      ` · ${entry.findings.length} findings, ${entry.comments} on lines · approved in ${entry.approved_via}`));
  if (!open.length) return earlier.length ? h("section", { class: "section" }, h("h2", {}, "Posted"), earlier) : null;

  const chosen = new Set(open.map((f) => f.id));
  const box = h("div", { class: "stack" });
  const label = pull ? `Post to PR #${pull.pr}…` : "Show as Markdown…";

  async function paint() {
    box.replaceChildren(h("p", { class: "muted" }, "Preparing…"));
    let shown;
    try {
      shown = await api("POST", `/api/runs/${data.run}/post/preview`, { findings: [...chosen] });
    } catch (error) {
      box.replaceChildren(pick(), h("p", { class: "error" }, error.message));
      return;
    }
    const send = h("button", { class: "primary", type: "button", disabled: !shown.can_approve, onclick: async () => {
      send.disabled = true;
      try {
        const done = await api("POST", `/api/runs/${data.run}/post`, { findings: shown.findings, digest: shown.digest });
        toast(`Posted to ${done.to}`);
        reload();
      } catch (error) {
        send.disabled = false;
        toast(error.message);
      }
    } }, `Post this review to PR #${shown.pr}`);
    const copy = h("button", { type: "button", onclick: async () => {
      try { await navigator.clipboard.writeText(shown.markdown); toast("Copied as Markdown"); } catch (error) { toast("Could not copy; select the text instead"); }
    } }, "Copy as Markdown");
    // h() flattens lists of nodes; replaceChildren alone would print them as text.
    box.replaceChildren(...h("div", {},
      pick(),
      shown.warnings.map((warning) => h("div", { class: "notice" }, warning)),
      h("div", { class: "card stack" },
        h("p", { class: "label" }, shown.pr ? `Review body, as it will appear on PR #${shown.pr}` : "As Markdown"),
        h("pre", { class: "material" }, shown.pr ? shown.body : shown.markdown)),
      shown.comments.map((comment) =>
        h("div", { class: "card stack" },
          h("p", { class: "label" }, `Comment on ${comment.path} line ${comment.line}${comment.side === "LEFT" ? " (removed line)" : ""}`),
          h("pre", { class: "material" }, comment.body))),
      h("div", { class: "row" },
        shown.pr ? send : null,
        copy,
        shown.pr
          ? h("span", { class: "hint" }, shown.can_approve
              ? "Posts a comment review under your GitHub login. It never approves or requests changes."
              : "This page was not started from a terminal, so it cannot post. Run `comitia ui` in your own terminal.")
          : h("span", { class: "hint" }, "This run did not review a pull request, so there is nowhere to post.")),
    ).childNodes);
  }

  function pick() {
    return h("div", { class: "row" },
      h("span", { class: "hint" }, "Findings to send:"),
      open.map((f) =>
        h("label", { class: "check", title: f.title },
          h("input", { type: "checkbox", checked: chosen.has(f.id), onchange: (e) => {
            if (e.target.checked) chosen.add(f.id); else chosen.delete(f.id);
            if (chosen.size) paint(); else box.replaceChildren(pick(), h("p", { class: "muted" }, "Choose at least one finding."));
          } }),
          " ", f.id)));
  }

  const start = h("button", { type: "button", onclick: () => { start.hidden = true; paint(); } }, label);
  return h("section", { class: "section" },
    h("h2", {}, pull ? "Post the findings" : "Share the findings"),
    earlier,
    start,
    box);
}

function runExtras(data) {
  const material = h("div", { class: "stack" }, h("p", { class: "muted" }, "Loading…"));
  const materialBox = h("details", { class: "more" }, h("summary", {}, "The material as this run saw it"), material);
  let asked = false;
  materialBox.addEventListener("toggle", async () => {
    if (!materialBox.open || asked) return;
    asked = true;
    try {
      const { files } = await api("GET", `/api/runs/${data.run}/material`);
      material.replaceChildren(...files.map((file) =>
        h("div", { class: "card" }, h("p", { class: "label" }, file.path), h("pre", { class: "material" }, file.text))));
    } catch (error) {
      material.replaceChildren(h("p", { class: "error" }, error.message));
    }
  });
  return h("section", { class: "stack" },
    h("details", { class: "more" },
      h("summary", {}, `The plan this run followed${data.approved_via ? `, approved in ${data.approved_via}` : ""}`),
      h("div", { class: "card stack" }, planDetails(data.plan, data.names, data.instructions))),
    materialBox,
    h("details", { class: "more" },
      h("summary", {}, "Sessions"),
      h("div", { class: "card activity" },
        data.activity.length
          ? data.activity.map((row) =>
              h("div", { class: ["started", "succeeded"].includes(row.what) ? "" : "bad" },
                `${new Date(row.at).toLocaleTimeString()}  ${row.participant}  ${row.phase || ""}  ${row.what}`,
                row.what !== "started" ? `  ${span(row.seconds)}` : "",
                row.error ? `  ${row.error}` : ""))
          : "No session has started yet.")),
  );
}

/* ---------------- recipes ---------------- */

async function viewRecipes(mine) {
  const { recipes } = await api("GET", "/api/recipes");
  const rows = recipes.map((item) =>
    h("tr", { class: "link recipe-row", onclick: () => { location.hash = `#/recipe/${encodeURIComponent(item.name)}`; } },
      h("td", {}, h("a", { href: `#/recipe/${encodeURIComponent(item.name)}` }, item.name)),
      h("td", {}, h("span", { class: `tag ${item.source === "starter" ? "plain" : "new"}` }, item.source === "starter" ? "starter" : "yours")),
      h("td", { class: "who" }, item.error
        ? h("span", { class: "error" }, item.error)
        : item.participants.map((p) => `${p.id}: ${p.model || p.tool}${p.effort ? ` (${p.effort})` : ""}`).join("  ·  ")),
    ),
  );
  show(mine, page(
    head("Recipes", "A recipe says who reviews and how. What they review comes with each run.",
      h("a", { class: "button primary", href: "#/recipe/+new" }, "New recipe")),
    h("div", { class: "card flush" },
      h("table", {},
        h("thead", {}, h("tr", {}, h("th", {}, "Name"), h("th", {}, ""), h("th", {}, "Participants"))),
        h("tbody", {}, rows))),
    h("p", { class: "hint" }, "Your recipes are plain YAML files in ", h("code", {}, "recipes/"), " of this project. Starters ship with comitia; saving one makes a copy you own."),
  ));
}

const BLANK = {
  format: "answers",
  participants: [{ id: "claude", tool: "claude" }],
  limits: { turn_timeout: "15m" },
};

async function viewRecipe(mine, rawName) {
  const creating = rawName === "+new";
  let loaded;
  if (creating) loaded = { name: "", source: "new", ...(await api("POST", "/api/recipes/validate", { recipe: BLANK })) };
  else loaded = await api("GET", `/api/recipes/${encodeURIComponent(rawName)}`);

  const mine_ = loaded.source === "project";
  const state = {
    name: creating ? "" : loaded.name,
    mode: loaded.recipe ? "form" : "yaml",
    recipe: loaded.recipe,
    text: loaded.text || "",
  };
  const problem = h("p", { class: "error", hidden: !loaded.error }, loaded.error || "");
  const body = h("div", {});
  const tabForm = h("button", { type: "button", role: "tab", onclick: () => switchTo("form") }, "Form");
  const tabYaml = h("button", { type: "button", role: "tab", onclick: () => switchTo("yaml") }, "YAML");
  const nameInput = h("input", { value: state.name, placeholder: "my-review", disabled: mine_, oninput: (e) => { state.name = e.target.value.trim(); } });

  function fail(message) {
    problem.textContent = message;
    problem.hidden = false;
  }

  async function switchTo(mode) {
    if (mode === state.mode) return;
    problem.hidden = true;
    try {
      const result = await api("POST", "/api/recipes/validate", state.mode === "form" ? { recipe: state.recipe } : { text: state.text });
      if (result.error) return fail(result.error);
      state.recipe = result.recipe;
      if (state.mode === "form") state.text = result.text;
      state.mode = mode;
      paint();
    } catch (error) {
      fail(error.message);
    }
  }

  function paint() {
    tabForm.setAttribute("aria-selected", String(state.mode === "form"));
    tabYaml.setAttribute("aria-selected", String(state.mode === "yaml"));
    body.replaceChildren(
      state.mode === "form"
        ? recipeForm(state.recipe, paint)
        : h("textarea", { class: "code", rows: 22, spellcheck: "false", value: state.text, oninput: (e) => { state.text = e.target.value; } }),
    );
  }

  async function save() {
    problem.hidden = true;
    if (!state.name) return fail("Give the recipe a name: lowercase letters, digits, - and _.");
    try {
      await api("PUT", `/api/recipes/${encodeURIComponent(state.name)}`,
        { ...(state.mode === "form" ? { recipe: state.recipe } : { text: state.text }), new: !mine_ });
      toast(`Saved recipes/${state.name}.yml`);
      if (location.hash === `#/recipe/${encodeURIComponent(state.name)}`) route();
      else location.hash = `#/recipe/${encodeURIComponent(state.name)}`;
    } catch (error) {
      fail(error.message);
    }
  }

  async function remove() {
    if (!confirm(`Delete recipes/${state.name}.yml? Past runs keep their own copy of the plan.`)) return;
    try {
      await api("DELETE", `/api/recipes/${encodeURIComponent(state.name)}`);
      toast("Deleted");
      location.hash = "#/recipes";
    } catch (error) {
      fail(error.message);
    }
  }

  const title = creating ? "New recipe" : mine_ ? loaded.name : `${loaded.name} (starter)`;
  const sub = mine_
    ? h("span", {}, h("code", {}, `recipes/${loaded.name}.yml`))
    : creating ? "It is saved as a YAML file in recipes/ of this project." : "Starters are read-only. Saving makes a copy in recipes/ that you own.";
  const node = page(
    head(title, sub,
      mine_ ? h("button", { class: "danger", type: "button", onclick: remove }, "Delete") : null,
      !creating ? h("button", { type: "button", onclick: () => { prefill = { recipe: loaded.name }; location.hash = "#/new"; } }, "Use in a review") : null,
      h("button", { class: "primary", type: "button", onclick: save }, mine_ ? "Save" : "Save as mine"),
    ),
    mine_ ? null : h("label", { class: "field" }, h("span", {}, "Name"), nameInput),
    h("div", { class: "tabs", role: "tablist" }, tabForm, tabYaml),
    problem,
    body,
    h("p", { class: "hint" }, "Saving from the form rewrites the file, so comments in the YAML are not kept. Edit in the YAML tab to keep them."),
  );
  if (!show(mine, node)) return;
  paint();
}

/** Seats whose model is typed by hand rather than picked from the list. */
const typed = new WeakSet();

function recipeForm(recipe, repaint) {
  const set = (object, key) => (e) => {
    const value = e.target.value.trim();
    if (value) object[key] = value;
    else delete object[key];
  };
  const toolInfo = (id) => project.tools.find((tool) => tool.id === id);
  const TIERS = [["powerful", "Most capable"], ["balanced", "Balanced"], ["fast", "Fast"], [null, "Other"]];
  const clearModelDependentEffort = (object) => {
    if (toolInfo(object.tool)?.effort_requires_model && !object.model) delete object.effort;
  };
  const setModel = (object) => (event) => {
    set(object, "model")(event);
    clearModelDependentEffort(object);
  };

  // Changing the tool keeps a model or effort only if the new tool has it.
  const toolSelect = (object) =>
    h("select", { value: object.tool, onchange: (e) => {
      object.tool = e.target.value;
      const info = toolInfo(object.tool);
      if (info && object.model && !info.models.some((model) => model.id === object.model)) delete object.model;
      if (info && object.effort && !info.efforts.includes(object.effort)) delete object.effort;
      clearModelDependentEffort(object);
      typed.delete(object);
      repaint();
    } },
      project.tools.map((tool) => h("option", { value: tool.id }, tool.installed ? tool.name : `${tool.name} (not installed)`)),
      toolInfo(object.tool) ? null : h("option", { value: object.tool }, `${object.tool} (cannot take part)`));

  const effortSelect = (object) => {
    const info = toolInfo(object.tool);
    const efforts = info ? info.efforts : [];
    if (info?.effort_requires_model && !object.model) {
      return h("select", { disabled: true }, h("option", {}, "Choose a model to set effort"));
    }
    if (info && !efforts.length) return h("select", { disabled: true }, h("option", {}, "Not set by this tool"));
    return h("select", { value: object.effort || "", onchange: set(object, "effort") },
      h("option", { value: "" }, "Tool default"),
      efforts.map((effort) => h("option", { value: effort }, effort)),
      object.effort && !efforts.includes(object.effort) ? h("option", { value: object.effort }, `${object.effort} (not supported)`) : null);
  };

  const modelInput = (object) => {
    const info = toolInfo(object.tool);
    const models = info ? info.models : [];
    if (info && !info.takes_model) return h("select", { disabled: true }, h("option", {}, "Chosen by the tool"));
    const known = models.some((model) => model.id === object.model);
    if (!models.length || typed.has(object) || (object.model && !known)) {
      return h("div", { class: "row nowrap" },
        h("input", { value: object.model || "", placeholder: "A model name the tool accepts", oninput: setModel(object), onchange: () => { if (info?.effort_requires_model) repaint(); } }),
        models.length ? h("button", { class: "tiny ghost", type: "button", title: "Choose from the list", onclick: () => { typed.delete(object); if (!known) delete object.model; clearModelDependentEffort(object); repaint(); } }, "List") : null);
    }
    return h("select", { value: object.model || "", onchange: (e) => {
      if (e.target.value === "+other") { typed.add(object); delete object.model; clearModelDependentEffort(object); repaint(); return; }
      setModel(object)(e);
      if (info?.effort_requires_model) repaint();
    } },
      h("option", { value: "" }, "Tool default"),
      TIERS.map(([tier, label]) => {
        const group = models.filter((model) => (model.tier || null) === tier);
        return group.length
          ? h("optgroup", { label }, group.map((model) =>
              h("option", { value: model.id }, model.family && project.companies[model.family] && !model.id.includes("/")
                ? `${model.id} · ${project.companies[model.family]}` : model.id)))
          : null;
      }),
      h("option", { value: "+other" }, "Another model…"));
  };

  const skillChoices = project.skills || [];
  const mcpChoices = project.mcp || [];
  const participants = recipe.participants.map((p, index) => {
    const kind = p.persona ? "persona" : p.instructions ? "instructions" : "none";
    const extra = kind === "persona"
      ? (project.personas.length && (!p.persona.trim() || project.personas.includes(p.persona))
          ? h("select", { value: p.persona.trim(), onchange: (e) => { p.persona = e.target.value || " "; } },
              h("option", { value: "" }, "Choose a folder that holds instructions.md"),
              project.personas.map((folder) => h("option", { value: folder }, folder)))
          : h("input", { value: p.persona.trim(), placeholder: "personas/skeptical-pm (a folder with instructions.md)", oninput: (e) => { p.persona = e.target.value.trim() || " "; } }))
      : kind === "instructions"
        ? h("textarea", { rows: 6, value: p.instructions || "", placeholder: "A file in the project (personas/skeptical-pm.md), or the instructions themselves", oninput: set(p, "instructions") })
        : null;
    return h("div", { class: "participant stack" },
      h("div", { class: "grid g4" },
        h("label", { class: "field" }, h("span", {}, "Name"), h("input", { value: p.id || "", placeholder: "claude", oninput: set(p, "id") })),
        h("label", { class: "field" }, h("span", {}, "Tool"), toolSelect(p)),
        h("label", { class: "field" }, h("span", {}, "Model"), modelInput(p)),
        h("label", { class: "field" }, h("span", {}, "Effort"), effortSelect(p)),
      ),
      h("div", { class: "row" },
        h("select", { value: kind, "aria-label": "Instructions", onchange: (e) => {
          delete p.persona; delete p.instructions;
          if (e.target.value === "persona") p.persona = " ";
          if (e.target.value === "instructions") p.instructions = " ";
          repaint();
        } },
          h("option", { value: "none" }, "No extra instructions"),
          h("option", { value: "instructions" }, "Instructions (text or a file)"),
          h("option", { value: "persona" }, "A persona folder of its own")),
        recipe.participants.length > 1
          ? h("button", { class: "ghost tiny", type: "button", onclick: () => { recipe.participants.splice(index, 1); repaint(); } }, "Remove")
          : null,
      ),
      extra,
      skillChoices.length || (p.skills || []).length
        ? h("div", { class: "row" },
            h("span", { class: "hint" }, "Skills, in a folder of its own:"),
            [...new Set([...skillChoices, ...(p.skills || [])])].map((folder) =>
              h("label", { class: "check" },
                h("input", { type: "checkbox", checked: (p.skills || []).includes(folder), onchange: (e) => {
                  const chosen = new Set(p.skills || []);
                  if (e.target.checked) chosen.add(folder); else chosen.delete(folder);
                  p.skills = [...chosen];
                } }),
                " ", folder)))
        : null,
      mcpChoices.length || (p.mcp || []).length
        ? h("div", { class: "row" },
            h("span", { class: "hint" }, "MCP servers from .mcp.json, in a folder of its own:"),
            [...new Set([...mcpChoices, ...(p.mcp || [])])].map((name) =>
              h("label", { class: "check" },
                h("input", { type: "checkbox", checked: (p.mcp || []).includes(name), onchange: (e) => {
                  const chosen = new Set(p.mcp || []);
                  if (e.target.checked) chosen.add(name); else chosen.delete(name);
                  if (chosen.size) p.mcp = [...chosen]; else delete p.mcp;
                } }),
                " ", name)),
            h("span", { class: "hint" }, "Their tools run without asking and can do whatever the server does."))
        : null,
      p.tool === "antigravity-cli" || p.search_commands
        ? h("label", { class: "check" },
            h("input", { type: "checkbox", checked: !!p.search_commands, onchange: (e) => { if (e.target.checked) p.search_commands = true; else delete p.search_commands; } }),
            " Let it run search commands ",
            h("span", { class: "hint" }, "Antigravity cannot search files otherwise. A command that also writes is then not blocked, so keep it off for material you do not trust."))
        : null,
    );
  });

  const writer = recipe.synthesizer;
  const blocked = new Set(recipe.require_blocked || []);
  const talks = recipe.format === "consultation" || recipe.format === "panel";
  const lead = recipe.lead || (recipe.participants[0] || {}).id;
  return h("div", { class: "stack" },
    h("section", { class: "card stack" },
      h("h3", {}, "How they talk"),
      h("div", { class: "grid g2" },
        h("label", { class: "field" },
          h("span", {}, "Format"),
          h("select", { value: recipe.format, onchange: (e) => {
            recipe.format = e.target.value;
            if (recipe.format === "answers") delete recipe.lead;
            if (recipe.format !== "panel") recipe.visibility = "private";
            repaint();
          } },
            h("option", { value: "answers" }, "Independent answers: each reviews on its own"),
            h("option", { value: "consultation" }, "Consultation: a lead questions one other"),
            h("option", { value: "panel" }, "Panel: a lead questions several, by @name"))),
        talks
          ? h("label", { class: "field" },
              h("span", {}, "Lead"),
              h("select", { value: lead, onchange: (e) => { recipe.lead = e.target.value; } },
                recipe.participants.map((p) => h("option", { value: p.id }, p.id))))
          : null,
      ),
      talks
        ? h("div", { class: "grid g2" },
            h("label", { class: "field" },
              h("span", {}, "Messages the lead may send"),
              h("select", { value: String(recipe.limits.max_rounds || 4), onchange: (e) => { recipe.limits.max_rounds = Number(e.target.value); } },
                [...new Set([1, 2, 3, 4, 5, 6, 8, 10, recipe.limits.max_rounds || 4])].sort((a, b) => a - b)
                  .map((n) => h("option", { value: String(n) }, String(n))))),
            recipe.format === "panel"
              ? h("label", { class: "field" },
                  h("span", {}, "Each participant sees"),
                  h("select", { value: recipe.visibility || "private", onchange: (e) => { recipe.visibility = e.target.value; } },
                    h("option", { value: "private" }, "Only what the lead sends it"),
                    h("option", { value: "shared" }, "Also the others' replies")))
              : null)
        : null,
      h("p", { class: "hint" }, talks
        ? "Everyone is read-only, the lead included. After the discussion each lists the points it raised, citing its own turns, and the report links to them."
        : "Each participant reviews the material in a fresh session of its own, without seeing the others."),
    ),
    h("section", { class: "card stack" },
      h("h3", {}, "Participants"),
      h("p", { class: "hint" }, talks
        ? "In a consultation or panel a participant answers from the project, with instructions; persona folders, skills and MCP servers are for independent answers. The plan shows what each tool is allowed to do."
        : "Each one answers independently in a fresh session. The plan shows what its tool is allowed to do."),
      h("div", {}, participants),
      h("div", {}, h("button", { class: "tiny", type: "button", onclick: () => {
        const taken = new Set(recipe.participants.map((p) => p.id));
        let n = recipe.participants.length + 1;
        while (taken.has(`reviewer-${n}`)) n += 1;
        recipe.participants.push({ id: `reviewer-${n}`, tool: (project.tools.find((tool) => tool.installed) || project.tools[0]).id });
        repaint();
      } }, "Add a participant")),
    ),
    h("section", { class: "card stack" },
      h("h3", {}, "The report"),
      h("label", { class: "field" },
        h("span", {}, "Written by"),
        h("select", { value: writer ? "other" : "first", onchange: (e) => {
          if (e.target.value === "other") recipe.synthesizer = { tool: recipe.participants[0].tool };
          else delete recipe.synthesizer;
          repaint();
        } },
          h("option", { value: "first" }, talks ? "The lead's tool, model and effort" : "The first participant's tool, model and effort"),
          h("option", { value: "other" }, "Another tool or model"))),
      writer
        ? h("div", { class: "grid g2" },
            h("label", { class: "field" }, h("span", {}, "Tool"), toolSelect(writer)),
            h("div", { class: "grid g2" },
              h("label", { class: "field" }, h("span", {}, "Model"), modelInput(writer)),
              h("label", { class: "field" }, h("span", {}, "Effort"), effortSelect(writer))))
        : null,
      h("label", { class: "field" },
        h("span", {}, "What the report should focus on ", h("em", {}, "optional")),
        h("textarea", { rows: 2, value: recipe.report_instructions || "", placeholder: "Build blockers first, then optional advice.", oninput: set(recipe, "report_instructions") })),
    ),
    h("section", { class: "card stack" },
      h("h3", {}, "Limits"),
      h("div", { class: "grid g2" },
        h("label", { class: "field" },
          h("span", {}, "Time allowed per turn"),
          h("select", { value: recipe.limits.turn_timeout, onchange: (e) => { recipe.limits.turn_timeout = e.target.value; } },
            [...new Set(["5m", "10m", "15m", "30m", "1h", recipe.limits.turn_timeout])].filter(Boolean).map((value) => h("option", { value }, value))),
          h("span", { class: "hint" }, "A turn that takes longer fails, and the report says so.")),
        h("div", { class: "field" },
          h("span", {}, "Companies the material may reach ", h("em", {}, "none ticked: not stated")),
          h("div", { class: "row" },
            [...new Set([...Object.keys(project.companies), ...(recipe.providers || [])])].map((company) =>
              h("label", { class: "check" },
                h("input", { type: "checkbox", checked: (recipe.providers || []).includes(company), onchange: (e) => {
                  const list = new Set(recipe.providers || []);
                  if (e.target.checked) list.add(company); else list.delete(company);
                  if (list.size) recipe.providers = [...list]; else delete recipe.providers;
                } }),
                project.companies[company] || company))),
          h("span", { class: "hint" }, "A run is refused if any participant's route goes elsewhere. The plan shows each route.")),
      ),
      h("div", { class: "field" },
        h("span", {}, "Also require blocked ", h("em", {}, "beyond the restrictions shown in the plan")),
        h("div", { class: "row" },
          project.channels.map((channel) =>
            h("label", { class: "check" },
              h("input", { type: "checkbox", checked: blocked.has(channel), onchange: (e) => {
                if (e.target.checked) blocked.add(channel); else blocked.delete(channel);
                recipe.require_blocked = [...blocked];
              } }),
              h("code", {}, channel)))),
        h("span", { class: "hint" }, "A tool that cannot enforce a required restriction is refused before anything starts. ",
          h("code", {}, "reads_outside_workspace"), " is isolation: each participant reads only its own folder and the material. Claude Code (2.1.328 or later) is the one tool verified to enforce it."),
      ),
    ),
  );
}

/* ---------------- setup ---------------- */

async function viewSetup(mine) {
  project = await api("GET", "/api/project");
  const host = project.host;
  const mark = (ok, yes, no) => h("p", { class: "row" }, h("span", { class: `dot ${ok ? "done" : "failed"}` }), ok ? yes : no);
  const result = h("div", {});
  const button = h("button", { class: host.skill_installed && host.asks_before_runs ? "" : "primary", type: "button" },
    host.skill_installed && host.asks_before_runs ? "Set up again" : "Set up Claude Code here");
  button.addEventListener("click", async () => {
    button.disabled = true;
    try {
      const { changes } = await api("POST", "/api/setup", {});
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
      h("p", { class: "muted" }, "Ask Claude Code “have Claude and Gemini review PRD.md”. It shows you the plan and starts the run only when you approve it in Claude Code's own prompt."),
      mark(host.skill_installed, "The `discuss` skill is installed in this project.", "The `discuss` skill is not installed in this project."),
      mark(host.asks_before_runs, "Claude Code asks you before every run, and stops a wrapped `comitia run` so the agent runs the plain command.", "Claude Code has no rule to ask you before a run, or not comitia's hook, so a run started by the agent is refused. Set it up here."),
      mark(host.on_path, "`comitia` is on PATH, so the agent runs it as the command Claude Code asks you about.", `\`comitia\` is not on PATH, so a run the agent starts is refused. Install it as a command: ${host.install}`),
      h("div", {}, button),
      result,
      h("p", { class: "hint" }, "Claude Code applies a project's rules only after you accept its trust dialog there, so open it in this project once."),
    ),
    h("section", { class: "card stack" },
      h("h3", {}, "This page"),
      mark(project.can_approve,
        "Started from your terminal: you can start runs and dismiss findings here.",
        "Not started from a terminal: it shows everything, but cannot start a run or dismiss a finding. Run `comitia ui` in your own terminal."),
      h("dl", { class: "kv" },
        h("dt", {}, "Project"), h("dd", {}, h("code", {}, project.root)),
        h("dt", {}, "Runs are kept in"), h("dd", {}, h("code", {}, project.store)),
        h("dt", {}, "Version"), h("dd", {}, `comitia ${project.version}`)),
      h("p", { class: "hint" }, "Runs live outside the project, so a reviewer reading your workspace does not come across earlier findings."),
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

async function route() {
  clearTimeout(pollTimer);
  view += 1;
  const mine = view;
  stage.scrollTop = 0;
  markNav();
  for (const [pattern, render] of ROUTES) {
    const match = pattern.exec(location.hash);
    if (!match) continue;
    try {
      await render(mine, ...match.slice(1).map(decodeURIComponent));
    } catch (error) {
      show(mine, page(head("Something went wrong"), h("p", { class: "error" }, error.message)));
    }
    return;
  }
  location.hash = "#/runs";
}

async function start() {
  if (!TOKEN) {
    stage.replaceChildren(page(head("comitia"), h("p", { class: "error" },
      "This address has no access token. Open the address `comitia ui` printed in your terminal.")));
    return;
  }
  try {
    project = await api("GET", "/api/project");
  } catch (error) {
    stage.replaceChildren(page(head("comitia"), h("p", { class: "error" }, error.message)));
    return;
  }
  document.title = `comitia · ${project.name}`;
  document.getElementById("project-root").textContent = project.root;
  const note = document.getElementById("approve-note");
  if (!project.can_approve) {
    note.textContent = "View only. This page was not started from a terminal, so it cannot start a run or dismiss a finding.";
    note.hidden = false;
  }
  window.addEventListener("hashchange", route);
  await refreshRecent();
  if (!location.hash) location.hash = recent.length ? "#/runs" : "#/new";
  else route();
}

start();
