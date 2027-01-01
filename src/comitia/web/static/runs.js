/** The list of runs. The controls stay mounted while polling refreshes the rows below them. */
import {loadPage} from "./api.js";
import {h, icon, page, head, ago, countOf, sentence, statusTag} from "./ui.js";
import {outputBody} from "./results.js";

const ACTIVE = new Set(["starting", "running"]);
const UNFINISHED = new Set(["partial", "failed", "interrupted", "stopped", "unavailable"]);
const openFindings = (run) => (run.counts?.open || 0) + (run.counts?.new || 0);

const SCOPES = [
  ["All", () => true],
  ["Chats", (run) => run.chat],
  ["Open findings", openFindings],
  ["Unfinished", (run) => UNFINISHED.has(run.status)],
];

/** A chat opens where the conversation is. Its record stays one click away. */
export const runLink = (run) => `#/${run.chat ? "chat" : "run"}/${run.run}`;
/** A chat waits for its person by nature, so it never counts as a request. */
const asks = (run) => run.status === "waiting" && !run.chat;

const GROUPS = [
  ["Needs a reply", asks],
  ["In progress", (run) => ACTIVE.has(run.status)],
  ["Earlier", () => true],
];

/** A private turn hides its goal, so the recipe is the only name the row can use. */
const runTitle = (run) => run.label === `Run ${run.run}` && run.recipe ? run.recipe : run.label;

function countTags(counts) {
  if (!counts) return null;
  const words = { new: "new", open: "open", resolved: "resolved", dismissed: "dismissed" };
  const tags = Object.keys(words)
    .filter((key) => counts[key])
    .map((key) => h("span", { class: `tag ${key}` }, `${counts[key]} ${words[key]}`));
  return tags.length ? h("span", { class: "counts" }, tags) : h("span", { class: "muted small" }, "No findings");
}

export function runsPage() {
  let runs = [], scope = 0, comparing = false;
  const picked = new Set();
  const list = h("div", { class: "stack run-groups" });
  const sub = h("p", { class: "sub" });
  const hint = h("p", { class: "notice", role: "status", hidden: true });
  const query = h("input", { type: "search", placeholder: "Filter by goal, file, recipe or number", "aria-label": "Filter runs", oninput: draw });
  const tabs = SCOPES.map(([title], index) => h("button", {
    type: "button", "aria-pressed": "false", onclick: () => { scope = index; draw(); },
  }, title, " ", h("span", {}, "0")));
  const go = h("button", { type: "button", class: "primary", hidden: true, onclick: () => {
    const [a, b] = [...picked].sort((x, y) => x - y);
    location.hash = `#/compare/${a}/${b}`;
  } });
  const toggle = h("button", { type: "button", onclick: () => {
    comparing = !comparing;
    picked.clear();
    draw();
  } }, icon("compare"), h("span", {}));
  const tools = h("div", { class: "toolbar" },
    h("div", { class: "segments", role: "group", "aria-label": "Show runs" }, tabs), query);

  function pick(run) {
    return h("input", { type: "checkbox", class: "pick", checked: picked.has(run.run), "aria-label": `Compare run ${run.run}`, onchange: (event) => {
      if (event.target.checked) picked.add(run.run); else picked.delete(run.run);
      // A third choice replaces the oldest one.
      if (picked.size > 2) picked.delete([...picked][0]);
      draw();
      list.querySelector(`[data-run="${run.run}"] .pick`)?.focus();
    } });
  }

  function row(run) {
    const title = runTitle(run);
    const meta = [
      `#${run.run}`,
      title === run.recipe ? null : run.recipe,
      run.prior != null ? `checks run ${run.prior} again` : null,
    ].filter(Boolean);
    return h("li", { class: "run-row", "data-run": run.run },
      // A private turn has nothing to compare yet.
      comparing && run.status !== "waiting" ? pick(run) : null,
      h("div", { class: "run-what" },
        h("a", { class: "run-link", href: runLink(run) }, title),
        h("p", { class: "meta" }, meta.join(" · "), run.started ? " · " : null, ago(run.started))),
      h("div", { class: "run-facts" },
        countTags(run.counts),
        run.chat && run.status === "waiting" ? h("span", { class: "tag status plain" }, "Your turn")
          : asks(run) ? h("a", { class: "button primary tiny", href: `#/run/${run.run}`, "aria-label": `Reply to run ${run.run}` }, "Reply")
          : statusTag(run.status)));
  }

  function draw() {
    const term = query.value.trim().toLowerCase();
    const matching = runs.filter((run) => !term ||
      [run.label, run.recipe, run.goal, `#${run.run}`].some((text) => text && text.toLowerCase().includes(term)));
    tabs.forEach((button, index) => {
      button.setAttribute("aria-pressed", String(index === scope));
      button.lastChild.textContent = matching.filter(SCOPES[index][1]).length;
    });
    const waiting = runs.filter(asks).length;
    sub.textContent = `${countOf(runs.length, "run")} in this project${waiting ? ` · ${waiting} ${waiting === 1 ? "needs" : "need"} a reply` : ""}`;
    toggle.hidden = runs.length < 2;
    toggle.lastChild.textContent = comparing ? "Cancel" : "Compare runs";
    toggle.firstChild.toggleAttribute("hidden", comparing);
    go.hidden = !comparing || picked.size !== 2;
    go.textContent = `Compare ${[...picked].sort((x, y) => x - y).map((run) => "#" + run).join(" and ")}`;
    hint.hidden = !comparing || picked.size === 2;
    hint.textContent = picked.size ? "Choose one more run." : "Choose two runs to see them side by side.";
    let rest = matching.filter(SCOPES[scope][1]);
    if (!rest.length) {
      list.replaceChildren(h("div", { class: "card empty" }, h("p", {}, "No runs match."),
        h("p", {}, h("button", { type: "button", onclick: () => { query.value = ""; scope = 0; draw(); query.focus(); } }, "Clear filters"))));
      return;
    }
    list.replaceChildren(...GROUPS.flatMap(([title, belongs]) => {
      const mine = rest.filter(belongs);
      rest = rest.filter((run) => !mine.includes(run));
      return mine.length ? [h("section", {},
        h("h2", { class: "group" }, title, " ", h("span", {}, mine.length)),
        h("ul", { class: "card flush run-list" }, mine.map(row)))] : [];
    }));
  }

  const body = h("div", { class: "stack" });
  const heading = h("header", { class: "head" }, h("div", {}, h("h1", {}, "Runs"), sub), h("div", { class: "actions" }, go, toggle));
  const node = page(heading, body);
  let drawn;
  return {
    node,
    /** Null means that the list could not be read. Old rows may describe a run that is now private. */
    update(rows) {
      const key = JSON.stringify(rows);
      // A relative time is worth a redraw, but never under the pointer or the keyboard.
      if (key === drawn && list.matches(":hover, :focus-within")) return;
      drawn = key;
      runs = rows || [];
      for (const run of picked) if (!runs.some((other) => other.run === run)) picked.delete(run);
      if (!runs.length) {
        sub.textContent = "";
        toggle.hidden = go.hidden = true;
        body.replaceChildren(rows ? h("div", { class: "card empty" },
          h("p", {}, "No runs in this project yet."),
          h("p", {}, "Ask one question, chair a panel or review a change."),
          h("p", {}, h("a", { class: "button primary", href: "#/new" }, "Start your first run")))
          : h("p", { class: "notice", role: "status" }, "Runs unavailable. Trying again shortly."));
        return;
      }
      if (!tools.isConnected || tools.parentNode !== body) body.replaceChildren(tools, hint, list);
      const focused = list.contains(document.activeElement) && document.activeElement;
      const at = focused && [focused.closest("[data-run]")?.dataset.run, focused.className];
      draw();
      if (at) [...list.querySelectorAll(`[data-run="${at[0]}"] *`)].find((el) => el.className === at[1])?.focus({ preventScroll: true });
    },
  };
}

export async function comparePage(first, second) {
  const data = await loadPage("GET", `/api/compare/${first}/${second}`);
  const [a, b] = data.runs;
  const blocker = (item) => item.severity === "blocker" ? h("span", { class: "tag blocker" }, "Blocker") : null;
  const side = (run) => h("section", { class: "card stack" },
    h("div", { class: "row spread" }, h("h2", {}, h("a", { href: `#/run/${run.run}` }, `Run ${run.run}`)), statusTag(run.status)),
    h("p", {}, run.label),
    h("p", { class: "muted small" }, run.recipe, " · ", run.talk,
      run.prior !== null ? ` · against run ${run.prior}` : ""),
    run.participants.length ? h("p", { class: "small" }, run.participants.map((seat) => `${seat.id}: ${seat.model}`).join("  ·  ")) : null,
    run.sessions ? h("p", { class: "small muted" }, run.sessions.description) : null,
    run.counts ? countTags(run.counts) : null,
    run.result ? h("div", { class: "stack conclusion" }, h("h3", {}, sentence(run.result.name)),
      outputBody(run.result, run.result.output)) : null,
    run.counts || run.result ? null : h("p", { class: "muted" },
      run.outputs.map((out) => `${sentence(out.type)} · ${out.status}`).join(" / ") || "No outputs yet."),
    data.related || !run.findings.length ? null : h("ul", { class: "small plain-list" }, run.findings.map((item) =>
      h("li", {}, h("b", {}, item.id), ` ${item.title} `, blocker(item)))),
  );
  const words = { resolved: "Resolved", open: "Open", dismissed: "Dismissed", new: "New" };
  const where = (state) => words[state] ? h("span", { class: `tag ${state}` }, words[state]) : h("span", { class: "muted" }, "—");
  const table = data.related
    ? h("div", { class: "card flush table" },
        h("table", {},
          h("thead", {}, h("tr", {}, h("th", {}, "Finding"), h("th", {}, `Run ${a.run}`), h("th", {}, `Run ${b.run}`))),
          h("tbody", {}, data.rows.map((row) => h("tr", {},
            h("td", {}, h("span", { class: "fid" }, row.id), " ", row.title, " ", blocker(row)),
            h("td", {}, where(row.first)),
            h("td", {}, where(row.second)))))))
    : a.counts && b.counts
      ? h("p", { class: "hint" }, "These reviews are unrelated. Finding IDs apply only within each review.")
      : null;
  return page(
    head(`Run ${a.run} and run ${b.run}`, data.related ? `Run ${b.run} is a check again in a line that includes run ${a.run}, so each finding keeps its ID.` : "Side by side."),
    h("div", { class: "grid g2" }, side(a), side(b)),
    table,
  );
}
