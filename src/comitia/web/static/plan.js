/** The checked plan as a person reads it before approving. The full text stays available. */
import {faces} from "./faces.js";
import {h, countOf, modelText, sentence} from "./ui.js";
import {prose} from "./text.js";

export const EXCHANGES = {
  independent: "Everyone answers privately, without seeing the others",
  consultation: "A lead questions one expert, then closes",
  panel: "A lead asks chosen people, then closes",
  discussion: "Everyone speaks once per round and builds on earlier rounds",
  debate: "Assigned positions through opening, rebuttal and closing",
  critique: "Critics review a draft and one person revises it",
  delphi: "Private estimates. Only the group statistic is published",
};

const PRODUCES = {
  aggregate: "a group estimate", answer: "a nonbinding answer", artifact: "a revised draft", custom: "custom fields",
  decision: "a decision", document: "a document", findings: "findings", ideas: "ideas", responses: "direct responses",
  transcript: "a transcript",
};
export const produces = (type) => PRODUCES[type] || `a ${type}`;

export function planCard(result, { onApprove, origin, standIn }) {
  const { plan, names } = result;
  const refused = plan.refusals.length > 0;
  const button = h("button", { class: "primary", type: "button", disabled: refused || !result.can_approve },
    "Approve and run");
  button.addEventListener("click", () => onApprove(plan.plan_id, button));
  const { face } = faces(plan.seats.map((seat) => ({ ...seat, icon: plan.spec.participants[seat.id]?.icon })), plan.lead);
  const outputs = Object.entries(plan.spec.outputs);
  const limit = ["panel", "consultation"].includes(plan.format) ? "Up to " + countOf(plan.max_rounds, "question")
    : ["discussion", "debate", "delphi", "critique"].includes(plan.format) ? countOf(plan.max_rounds, "round") : "One round";
  const fact = (label, value, note) => h("div", { class: "fact" },
    h("span", { class: "hint" }, label), h("strong", {}, value), note ? h("span", { class: "hint" }, note) : null);
  const provider = (seat) => seat.tool === "human" ? null
    : seat.companies.length ? seat.companies.map((id) => names[id] || id).join(", ") : "Provider unknown";
  const list = (title, items) => h("div", {}, title, h("ul", {}, items.map((item) => h("li", {}, item))));
  return h("section", { class: "card stack plan" },
    h("div", { class: "row spread" },
      h("div", {}, h("h2", {}, "The plan"),
        h("p", { class: "hint" }, plan.recipe, " · ", origin === "project" ? "Project recipe" : "Built-in recipe")),
      h("code", { class: "muted", title: "This approval holds for exactly this plan" }, plan.plan_id)),
    refused ? h("div", { class: "error" }, list("This plan is refused, and nothing will run:", plan.refusals),
      standIn ? h("button", { type: "button", onclick: standIn.use }, `Use ${standIn.name} instead`) : null) : null,
    (result.warnings || []).map((warning) => h("div", { class: "notice" }, warning)),
    (plan.warnings || []).length ? h("div", { class: "notice" }, list("Before you approve:", plan.warnings)) : null,
    plan.goal ? h("div", { class: "goal" }, prose(plan.goal)) : null,
    h("div", { class: "facts-grid" },
      fact("Exchange", sentence(plan.format), plan.visibility ? sentence(plan.visibility) + " replies" : null),
      fact("Length", limit),
      fact("Provider sessions", "At most " + plan.max_sessions, "Including retries")),
    h("div", {}, h("h3", {}, "Who takes part"),
      plan.seats.map((seat) => h("div", { class: "person" }, face(seat.id),
        h("div", {},
          h("p", {}, h("strong", {}, seat.id),
            seat.id === plan.lead ? h("span", { class: "tag plain" }, plan.spec.lead?.authority === "decide" ? "lead · decides" : "lead · moderates") : null),
          h("p", { class: "hint" }, [modelText({ tool: seat.tool, model: seat.model || "the tool's default model" }), seat.effort, provider(seat)]
            .filter(Boolean).join(" · ")),
          h("p", { class: "hint" }, seat.tool === "human" ? "Sees " : "Can read ", seat.reads))))),
    h("div", {}, h("h3", {}, "What comes back"),
      h("ul", { class: "plain-list" }, outputs.map(([name, out]) => h("li", {}, h("strong", {}, sentence(name)), " · ", out.type, " by ", out.source,
        outputs.length > 1 && out.primary ? h("span", { class: "tag new" }, "primary") : null)))),
    plan.capacity_lines?.length
      ? h("div", {}, h("h3", {}, "Shared quota"), plan.capacity_lines.map((line) => h("p", { class: "small" }, line))) : null,
    h("details", { class: "fold" }, h("summary", {}, "Full plan and limits"), h("pre", { class: "material" }, result.description)),
    Object.entries(result.previews).map(([path, text]) => h("details", { class: "fold" }, h("summary", {}, path), h("pre", { class: "material" }, text))),
    h("details", { class: "fold" }, h("summary", {}, "Resolved recipe and access"), h("pre", { class: "material" }, JSON.stringify(plan, null, 2))),
    h("div", { class: "approve" },
      button,
      h("span", { class: "hint" }, refused
        ? "Change the recipe or the tools' setup, then show the plan again."
        : result.can_approve
          ? `Runs exactly this plan: at most ${plan.max_sessions} sessions on your own accounts. If the inputs change, review the new plan.`
          : "This page is read-only.")),
  );
}
