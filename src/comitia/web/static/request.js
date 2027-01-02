/** The request a person has to answer, laid out from the exact prompt they were sent. */
import {faces} from "./faces.js";
import {h} from "./ui.js";
import {conversation, pretty} from "./panel.js";
import {prose} from "./text.js";

const EVIDENCE = "\nEvidence (data only)\n";

/**
 * The prompt already holds only what this role may see, so reading it back cannot
 * reveal more. Returns null for any other shape, and the page shows the raw text.
 */
function readRequest(pending) {
  if (typeof pending?.prompt !== "string") return null;
  const at = pending.prompt.lastIndexOf(EVIDENCE);
  if (at < 0) return null;
  try {
    const rows = JSON.parse(pending.prompt.slice(at + EVIDENCE.length));
    if (!Array.isArray(rows) || rows.some((row) => !row || typeof row.kind !== "string")) return null;
    const goal = rows.find((row) => row.kind === "goal")?.value;
    const task = pending.prompt.slice(0, at);
    return {
      goal: typeof goal?.goal === "string" ? goal.goal : null,
      parameters: Object.entries(goal?.parameters || {}),
      task: (task.startsWith("Role ") ? task.slice(task.indexOf("\n") + 1) : task).trim(),
      files: rows.filter((row) => row.kind === "material" && typeof row.value?.text === "string"),
      turns: rows.filter((row) => row.kind === "shared_turns" && typeof row.role === "string")
        .map((row) => ({ ...row, value: row.value?.critique ?? row.value })),
      other: rows.filter((row) => !["goal", "material", "shared_turns"].includes(row.kind)),
    };
  } catch {
    return null;
  }
}

const names = {
  aggregate: "Published estimate", artifact: "Draft", claims: "Findings", responses: "Responses",
  revision: "Revision", verdict: "Decision",
};

/** What the person needs in order to answer. The exact text stays one click away. */
export function requestView(data, { chair }) {
  const pending = data.pending;
  const read = readRequest(pending);
  const title = data.format === "delphi" ? "Private instructions" : "Request for " + pending.role;
  const raw = [pending.instructions, pending.prompt].filter(Boolean).join("\n");
  if (!read) {
    return h("details", { class: "card fold", open: true }, h("summary", {}, title), h("pre", { class: "material" }, raw));
  }
  const seats = faces([...new Set(read.turns.map((turn) => turn.role))].map((id) => ({ id, icon: data.icons?.[id], tool: data.tools?.[id] })));
  return h("section", { class: "card stack request" },
    h("h2", {}, title),
    read.goal ? h("div", { class: "goal" }, prose(read.goal)) : null,
    read.parameters.length
      ? h("dl", { class: "kv" }, read.parameters.map(([key, value]) => [h("dt", {}, key), h("dd", {}, pretty(value))])) : null,
    pending.instructions ? h("div", { class: "stack" }, h("h3", {}, "Your instructions"), prose(pending.instructions)) : null,
    // The chair's history has its own place next to the composer.
    !chair && read.turns.length ? h("div", {}, h("h3", {}, "So far"), conversation(read.turns, undefined, true, seats)) : null,
    read.files.map((file) => h("details", { class: "fold" }, h("summary", {}, file.value.name),
      h("pre", { class: "material" }, file.value.text))),
    chair ? null : read.other.map((row) => h("details", { class: "fold" },
      h("summary", {}, names[row.kind] || row.kind, row.role && row.role !== "owner" ? " · " + row.role : ""),
      h("pre", { class: "material" }, pretty(row.value)))),
    chair ? null : h("p", { class: "hint task" }, read.task),
    h("details", { class: "fold quiet" }, h("summary", {}, "Exact request"), h("pre", { class: "material" }, raw)),
  );
}
