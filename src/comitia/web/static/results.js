import {avatar} from "./faces.js";
import {h, copyButton, countOf, sentence} from "./ui.js";
import {pretty} from "./panel.js";
import {prose} from "./text.js";
import {seatsOf, transcript} from "./exchange.js";

/** Open blockers first, then other open findings, then the closed ones. IDs keep their order. */
const urgency = item => (item.status === "open" ? 0 : 2) + (item.severity === "blocker" ? 0 : 1);

function findingList(out, finding, data, state) {
  const items = out.value;
  if (!Array.isArray(items) || items.some(item => !item || typeof item.id !== "string" || !Array.isArray(item.turns))) {
    return h("p", {class:"notice"}, "Findings unavailable");
  }
  if (!items.length) return h("p", {}, data.status === "done"
    ? "No findings." : "Incomplete review. No findings so far.");
  const filters = ["all", ...[...new Set(items.map(f => f.status))].sort((a,b) => Number(b === "open") - Number(a === "open"))];
  if (!filters.includes(state.filter)) state.filter = "all";
  const sorted = items.toSorted((a,b) => urgency(a) - urgency(b));
  // One finding starts open, so the first screen shows the evidence and the actions.
  const first = sorted[0].status === "open" ? sorted[0].id : null;
  const rows = new Map(sorted.map(item => [item.id, finding(item, item.id === first)]));
  const groups = (out.groups || []).map(g => ({...g, members:g.members.filter(id => rows.has(id))}))
    .filter(g => g.members.length > 1);
  const grouped = new Set(groups.flatMap(g => g.members));
  const boxes = [];
  const placed = sorted.map(item => {
    if (!grouped.has(item.id)) return rows.get(item.id);
    const group = groups.find(g => g.members.includes(item.id));
    if (boxes.some(b => b.group === group)) return null;
    const box = h("section", {class:"finding-group"},
      h("h3", {}, group.id, " · Related findings"), group.members.map(id => rows.get(id)));
    boxes.push({group, box});
    return box;
  });
  const levels = ["all", ...["blocker","advice"].filter(key => items.some(f => f.severity === key))];
  if (!levels.includes(state.severity)) state.severity = "all";
  const match = (item, severity, status) => (severity === "all" || item.severity === severity) && (status === "all" || item.status === status);
  /** One row of choices. Each count says what choosing it would show. */
  function choice(label, keys, field, words) {
    const tabs = keys.map(key => h("button", {type:"button", onclick:() => { state[field] = key; paint(); }}, words(key), " ", h("span", {})));
    const node = keys.length > 2 ? h("div", {class:"segments", role:"group", "aria-label":label}, tabs) : null;
    return {node, paint() {
      tabs.forEach((tab,i) => {
        const key = keys[i];
        tab.setAttribute("aria-pressed", String(key === state[field]));
        tab.lastChild.textContent = items.filter(f => field === "filter"
          ? match(f, state.severity, key) : match(f, key, state.filter)).length;
      });
    }};
  }
  const severity = choice("Finding severity", levels, "severity", key => ({all:"All", blocker:"Blockers", advice:"Advice"}[key]));
  const status = choice("Finding status", filters, "filter", key => key === "all" ? "Any status" : sentence(key));
  const none = h("p", {class:"empty small"}, "No findings match.");
  function paint() {
    severity.paint();
    status.paint();
    for (const item of items) rows.get(item.id).hidden = !match(item, state.severity, state.filter);
    for (const {group, box} of boxes) box.hidden = group.members.every(id => rows.get(id).hidden);
    none.hidden = items.some(item => !rows.get(item.id).hidden);
  }
  paint();
  state.node = h("div", {class:"stack"},
    severity.node || status.node ? h("div", {class:"row"}, severity.node, status.node) : null,
    h("div", {class:"findings"}, placed, none));
  state.show = (level, state_) => {
    state.severity = levels.includes(level) ? level : "all";
    state.filter = filters.includes(state_) ? state_ : "all";
    paint();
  };
  return state.node;
}

/** A self-contained block for an issue, a chat or a coding agent. */
export function findingMarkdown(item, run) {
  return [
    `**${item.id} · ${item.severity} · ${item.title}**`,
    `Run ${run} · ${item.status} · raised by ${item.raised_by.join(", ")}`,
    item.detail,
    ...(item.quotes || []).map(quote => quote.split("\n").map(line => "> " + line).join("\n")),
  ].filter(Boolean).join("\n\n");
}

const SMALL_GROUPS = "Small groups can reveal information about individuals.";

function aggregate(row, data) {
  const a = row?.value;
  if (!row?.id || !a || !Number.isFinite(a.value) || !Number.isInteger(a.count) || a.count < 1 || !["mean","median"].includes(a.statistic) || !Number.isInteger(data.precision)) return h("p", {}, "Aggregate unavailable");
  const round = /^aggregate-(\d+)$/.exec(row.id)?.[1];
  return h("section", {class:"estimate"},
    h("strong", {class:"aggregate"},String(a.value)),
    h("p", {}, round ? `Round ${round} · ` : "", `${a.statistic} of ${countOf(a.count, "estimate")}`,
      h("span", {class:"hint"}, ` · rounded to ${countOf(data.precision, "decimal place")}`)));
}

function revisions(rows, data) {
  const versions = rows.filter(r => r?.kind === "artifact" && typeof r.value === "string");
  const compare = h("div", {class:"stack"});
  const history = versions.toReversed().map((v,i) => {
    const reason = rows.find(r => r?.kind === "revision" && r.value?.version === v.id);
    const previous = versions.find(t => t.id === reason?.value?.base);
    return h("section", {class:"card stack"},
      h("h3", {}, v.id, i === 0 ? " · Latest accepted" : "", " · ", v.role),
      reason ? h("p", {}, "Reason · ",reason.value.reason) : null,
      h("div", {class:"prose"},v.value),
      previous ? h("button",{onclick:() => {
        compare.replaceChildren(h("div", {class:"comparison"}, [previous,v].map(t =>
          h("section", {class:"card stack"},h("strong", {}, t.id),h("div", {class:"prose"}, t.value)))));
        compare.scrollIntoView({block:"nearest"});
      }}, "Compare " + previous.id + " and " + v.id) : null);
  });
  return h("div", {class:"stack"}, compare, history,
    rows.filter(r => r?.kind === "shared_turns" && r.value?.critique).map(r =>
      h("details", {class:"card"}, h("summary", {}, r.role, " on ",r.value.version),
        prose(r.value.critique))),
    rows.filter(r => r?.kind === "verdict").map(r => h("div", {class:"prose"},r.role, " · ", r.value)));
}

export function outputBody(data, out, finding, state) {
  if (out.type === "findings" && out.status === "missing") return h("p",{},"Findings unavailable");
  if (out.type === "findings") return findingList(out, finding, data, state);
  if (out.type === "responses" && Array.isArray(out.value)) {
    const seats = seatsOf(data);
    const alone = out.value.length === 1;
    return h("div",{class:"comparison"},out.value.map(row => {
      const words = pretty(row?.value?.critique ?? row?.value ?? "Unavailable");
      return h("article",{class:alone ? "stack" : "card stack"},
        h("div",{class:"row"},avatar(row?.role || "?",seats.tone(row?.role),seats.tool(row?.role)),h("strong",{},row?.role || "Unknown"),
          h("span",{class:"hint grow"},[seats.about(row?.role),row?.value?.version].filter(Boolean).join(" · ")),
          copyButton(words, "Copy", `Copy the answer from ${row?.role || "this participant"}`)),
        prose(words));
    }));
  }
  if (data.format === "delphi") {
    if (out.type === "aggregate") return h("div",{class:"stack"},
      aggregate({id:out.refs?.[0],value:out.value},data), h("p",{class:"hint"},SMALL_GROUPS));
    if (out.type === "transcript") {
      const rows = Array.isArray(out.value) ? out.value.filter(r => r?.kind === "aggregate") : [];
      return h("div",{class:"stack"},rows.length ? rows.map(r => aggregate(r,data)) : "No published aggregates.");
    }
  }
  if (data.format === "critique") {
    if (out.type === "artifact" && (out.status === "missing" || typeof out.value !== "string")) {
      return h("p",{class:"notice"},"Draft unavailable");
    }
    if (out.type === "artifact") return h("section", {class:"stack"},
      h("strong", {},[out.refs?.[0],out.refs?.[0] === "v0" ? "Original" : out.refs?.length && data.plan?.spec?.exchange?.reviser,data.plan?.material?.[0]?.path].filter(Boolean).join(" · ")),
      prose(out.value ?? "Draft unavailable"));
    if (out.type === "transcript" && Array.isArray(out.value)) return revisions(out.value,data);
  }
  if (out.type === "transcript" && Array.isArray(out.value)) return transcript(out.value,data);
  const value = resultText(out);
  return value === null ? h("p", {class:"muted"}, "Unavailable") : prose(value);
}

/** The exact words of a single result, or null when it has several parts. */
export function resultText(out) {
  if (["findings","responses","transcript","aggregate"].includes(out.type)) return null;
  const value = out.source === "lead" ? out.value : out.rendered ?? out.value;
  return value === null || value === undefined ? null : pretty(value);
}
