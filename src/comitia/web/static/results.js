import {h} from "./ui.js";
import {pretty} from "./panel.js";
import {transcript} from "./exchange.js";

function findingList(items, finding, data, state) {
  if (!Array.isArray(items) || items.some(item => !item || typeof item.id !== "string" || !Array.isArray(item.turns))) {
    return h("p", {class:"notice"}, "Findings unavailable");
  }
  if (!items.length) return h("p", {}, data.status === "done"
    ? "No recorded claims." : "Incomplete review. No claims recorded so far.");
  const visible = h("div", {class:"stack"});
  const filters = ["all", ...new Set(items.map(f => f.status))];
  if (!filters.includes(state.filter)) state.filter = "all";
  const picker = h("select", {class:"auto", "aria-label":"Finding status", value:state.filter, onchange:paint},
    filters.map(key => h("option", {value:key}, key === "all" ? "All findings" : key)));
  const rows = items.map(finding);
  function paint() {
    state.filter = picker.value;
    rows.forEach((row,i) => { row.hidden = state.filter !== "all" && state.filter !== items[i].status; });
  }
  visible.append(...rows);
  paint();
  return h("div", {class:"stack"},picker,visible);
}

function aggregate(row, data) {
  const a = row?.value;
  if (!row?.id || !a || !Number.isFinite(a.value) || !Number.isInteger(a.count) || a.count < 1 || !["mean","median"].includes(a.statistic) || !Number.isInteger(data.precision)) return h("p", {}, "Aggregate unavailable");
  return h("section", {class:"card stack"},
    h("h3", {}, row.id," · ",a.statistic," · ",a.count,a.count === 1 ? " estimate" : " estimates"),
    h("strong", {class:"aggregate"},String(a.value)),
    h("p", {class:"hint"}, "Precision · ", data.precision, " decimal places. Small groups can reveal information about individuals."));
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
        h("div",{class:"prose"},r.value.critique))),
    rows.filter(r => r?.kind === "verdict").map(r => h("div", {class:"prose"},r.role, " · ", r.value)));
}

export function outputBody(data, out, finding, state) {
  if (out.type === "findings" && out.status === "missing") return h("p",{},"Findings unavailable");
  if (out.type === "findings") return findingList(out.value, finding, data, state);
  if (out.type === "responses" && Array.isArray(out.value)) {
    return h("div",{class:"comparison"},out.value.map(row => h("article",{class:"card stack"},
      h("strong",{},row?.role || "Unknown"),
      h("span",{class:"hint"},[row?.id,row?.value?.version].filter(Boolean).join(" · ")),
      h("div",{class:"prose"},pretty(row?.value?.critique ?? row?.value ?? "Unavailable")))));
  }
  if (data.format === "delphi") {
    if (out.type === "aggregate") return aggregate({id:out.refs?.[0],value:out.value},data);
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
      h("div",{class:"prose"},out.value ?? "Draft unavailable"));
    if (out.type === "transcript" && Array.isArray(out.value)) return revisions(out.value,data);
  }
  if (out.type === "transcript" && Array.isArray(out.value)) return transcript(out.value,data);
  const value = out.source === "lead" ? out.value : out.rendered ?? out.value;
  return h("div", {class:"prose"}, pretty(value ?? "Unavailable"));
}
