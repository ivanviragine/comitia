/**
 * Who is who at a glance: the icon a participant was given, or else the one that fits its
 * name, or else its first letters. An agent named after its tool shows the tool's mark.
 * Everyone else has that mark as a badge.
 */
import {participantIcon, toolIcon} from "./icons.js";
import {h, modal} from "./ui.js";

/* ---------- tools ---------- */

const TOOLS = {
  claude: "Claude Code", codex: "Codex", copilot: "Copilot", antigravity: "Antigravity", "antigravity-cli": "Antigravity",
  opencode: "OpenCode", cursor: "Cursor", grok: "Grok", human: "Person",
};

export const toolName = (tool) => Object.hasOwn(TOOLS, tool) ? TOOLS[tool] : tool;
/** "claude", "codex": what people call the tool, and what they can type after @. */
export const shortName = (tool) => tool.replace(/-cli$/, "").replace(/[^a-z0-9_-]/g, "-");

/* ---------- icons ---------- */

/** The set to choose from, with a color for each. A recipe accepts the same names, see ICONS in contract.py. */
const ICONS = {
  analyst: "3", architect: "0", buyer: "5", correctness: "5", cto: "2", delivery: "0", designer: "4", editor: "4",
  expert: "2", operations: "6", product: "5", reviewer: "3", security: "1", skeptic: "7", support: "2", tester: "3",
};
/** These two always look the same. */
const FIXED = ["lead", "synthesizer"];
/** Names that recipes use for the same thing. */
const ALIASES = { design: "designer", tests: "tester", testing: "tester", reliability: "operations" };
const TOOL_ALIASES = { gemini: "antigravity" };

const own = (object, key) => Object.hasOwn(object, key ?? "") ? object[key] : undefined;
const parts = (id) => /^(.*?)(?:-(\d+))?$/.exec(id).slice(1);

function iconOf({ id, icon }) {
  const [name] = parts(id);
  const fits = own(ALIASES, name) || name;
  return own(ICONS, icon) ? icon : FIXED.includes(name) || own(ICONS, fits) ? fits : undefined;
}

/** Decorative. The name, and the tool where it matters, are always beside it in words. */
function avatar(person, tone) {
  const [name, again] = parts(person.id);
  const { tool } = person;
  const icon = iconOf(person);
  const named = !icon && tool && (own(TOOL_ALIASES, name) || name) === shortName(tool);
  return h("span", { class: `avatar ${named ? "tool" : `tone-${tone}`}`, "aria-hidden": "true" },
    icon ? participantIcon(icon) : named ? toolIcon(tool)
      : again ? (name[0] + again[0]).toUpperCase() : name.slice(0, 2).toUpperCase(),
    named ? again && h("i", {}, again) : tool && h("i", {}, toolIcon(tool)));
}

const TONES = ["0", "1", "2", "3", "4", "5", "6", "7"];

/**
 * The picture and the color of each of these people, given as `{id, tool, icon}` in recipe
 * order. The color makes the same person easy to follow from the roster to a turn to a
 * finding. It comes with the icon, unless someone before them has it. The lead keeps the
 * accent color.
 */
export function faces(people, lead) {
  const known = new Map(people.map((one) => [one.id, one]));
  const tones = new Map();
  const taken = new Set();
  for (const one of people) {
    const tone = one.id === lead ? "lead" : one.id === "synthesizer" ? "writer" : own(ICONS, iconOf(one));
    if (!tone || taken.has(tone)) continue;
    tones.set(one.id, tone);
    taken.add(tone);
  }
  const free = TONES.filter((tone) => !taken.has(tone));
  const pool = free.length ? free : TONES;
  let next = 0;
  for (const { id } of people) if (!tones.has(id)) tones.set(id, pool[next++ % pool.length]);
  const tone = (id) => tones.get(id) ?? (id === lead ? "lead" : "writer");
  return { tone, face: (id, as = tone(id)) => avatar({ ...known.get(id), id }, as) };
}

const iconName = (icon) => icon === "cto" ? "CTO" : icon[0].toUpperCase() + icon.slice(1);

/** Shows someone's icon and lets the reader change it. `change` gets a name, or "" for none. */
export function iconField(person, tone, change) {
  const current = own(ICONS, person.icon) ? person.icon : "";
  const choice = (icon) => h("button", { value: icon || "automatic", class: "icon-choice", "aria-pressed": String(icon === current) },
    icon ? avatar({ id: person.id, icon }, ICONS[icon]) : avatar({ id: person.id, tool: person.tool }, own(ICONS, iconOf({ id: person.id })) ?? tone),
    icon ? iconName(icon) : "Automatic");
  return h("div", { class: "field" }, h("span", { "aria-hidden": "true" }, "Icon"),
    h("button", { type: "button", class: "icon-button", "aria-haspopup": "dialog", "aria-label": `Icon: ${current ? iconName(current) : "Automatic"}`, onclick: async () => {
      const value = await modal(`Icon for ${person.id}`,
        h("p", { class: "hint" }, "Only the picture changes. Automatic picks one from the name or the tool."),
        h("div", { class: "icon-choices" }, ["", ...Object.keys(ICONS)].map(choice)),
        h("div", { class: "row end" }, h("button", { value: "no" }, "Cancel")));
      if (value && value !== "no") change(value === "automatic" ? "" : value);
    } }, avatar(person, tone), current ? iconName(current) : "Automatic"));
}
