/**
 * Who is who at a glance: the icon a participant was given, or else the one that fits its
 * name, or else its first letters. An agent named after its tool shows the tool's mark.
 * Everyone else has that mark as a badge.
 *
 * Tool marks: the same drawings as Crossby's usage bar.
 * Icons: Lucide (https://lucide.dev), ISC License, Copyright (c) 2026 Lucide Icons and
 * Contributors. Permission to use, copy, modify, and/or distribute this software for any
 * purpose with or without fee is hereby granted, provided that the above copyright notice and
 * this permission notice appear in all copies. THE SOFTWARE IS PROVIDED "AS IS" AND THE AUTHOR
 * DISCLAIMS ALL WARRANTIES WITH REGARD TO THIS SOFTWARE INCLUDING ALL IMPLIED WARRANTIES OF
 * MERCHANTABILITY AND FITNESS. IN NO EVENT SHALL THE AUTHOR BE LIABLE FOR ANY SPECIAL, DIRECT,
 * INDIRECT, OR CONSEQUENTIAL DAMAGES OR ANY DAMAGES WHATSOEVER RESULTING FROM LOSS OF USE, DATA
 * OR PROFITS, WHETHER IN AN ACTION OF CONTRACT, NEGLIGENCE OR OTHER TORTIOUS ACTION, ARISING
 * OUT OF OR IN CONNECTION WITH THE USE OR PERFORMANCE OF THIS SOFTWARE.
 */
import {h, modal} from "./ui.js";

const SVG = "http://www.w3.org/2000/svg";

/* ---------- tools ---------- */

const line = (d, color, width) => ["path", { d, fill: "none", stroke: color, "stroke-width": width, "stroke-linecap": "round", "stroke-linejoin": "round" }];
const box = (x, y, width, height, rx, fill, more) => ["rect", { x, y, width, height, rx, fill, ...more }];
const star = [["path", { d: "M8 .8C8.7 5.2 10.8 7.3 15.2 8 10.8 8.7 8.7 10.8 8 15.2 7.3 10.8 5.2 8.7.8 8 5.2 7.3 7.3 5.2 8 .8Z", fill: "sweep" }]];
const ORANGE = "light-dark(#d96643, #f08c6a)", GREEN = "light-dark(#059669, #34d399)", INK = "light-dark(#334155, #e2e8f0)";
const ON_GROK = "light-dark(#ffffff, #0f172a)";

const TOOLS = {
  claude: ["Claude Code", [line("M8 1.8v12.4M1.8 8h12.4M3.6 3.6l8.8 8.8m0-8.8-8.8 8.8", ORANGE, 1.85), ["circle", { cx: 8, cy: 8, r: 2.1, fill: ORANGE }]]],
  codex: ["Codex", Array.from({ length: 6 }, (_, i) => box(-1.1, -6.3, 4.5, 8.6, 2.25, "none",
    { stroke: GREEN, "stroke-width": 1.25, transform: `translate(8 8) rotate(${i * 60})` }))],
  copilot: ["Copilot", [box(.8, 3, 14.4, 10, 4.8, "light-dark(#6d28d9, #8b5cf6)"), box(2.5, 4.9, 11, 6.2, 3.1, "#1e1b4b", { "fill-opacity": .36 }),
    box(4.5, 6.3, 2.3, 3.5, 1.15, "#fff"), box(9.2, 6.3, 2.3, 3.5, 1.15, "#fff")]],
  antigravity: ["Antigravity", star],
  "antigravity-cli": ["Antigravity", star],
  opencode: ["OpenCode", [line("M4 2h8v12H4zM6.5 4.5h3v7h-3z", INK, 1.55)]],
  cursor: ["Cursor", [["path", { d: "M8 1.2l6.2 3.5L8 8.2 1.8 4.7Z", fill: "light-dark(#0284c7, #38bdf8)" }],
    ["path", { d: "M1.8 4.7 8 8.2v6.6l-6.2-3.5Z", fill: "light-dark(#1e293b, #94a3b8)" }],
    ["path", { d: "M14.2 4.7 8 8.2v6.6l6.2-3.5Z", fill: "light-dark(#475569, #e2e8f0)" }]]],
  grok: ["Grok", [["circle", { cx: 8, cy: 8, r: 6.8, fill: "light-dark(#111827, #f8fafc)" }],
    ["circle", { cx: 8, cy: 8, r: 3.6, fill: "none", stroke: ON_GROK, "stroke-width": 1.6 }], line("M4 12.2l8.2-8.4", ON_GROK, 1.85)]],
  human: ["Person", [["circle", { cx: 8, cy: 5.2, r: 2.9, fill: INK }], ["path", { d: "M2.4 14a5.6 5.1 0 0 1 11.2 0Z", fill: INK }]]],
};
/** A tool this page does not know yet: a terminal. */
const OTHER = [line("M1.5 2.5h13v11h-13zM4 5.5 6.5 8 4 10.5M8.5 10.5h3", INK, 1.55)];

const known = (tool) => Object.hasOwn(TOOLS, tool);
export const toolName = (tool) => known(tool) ? TOOLS[tool][0] : tool;
/** "claude", "codex": what people call the tool, and what they can type after @. */
export const shortName = (tool) => tool.replace(/-cli$/, "").replace(/[^a-z0-9_-]/g, "-");

let gradients = 0;
function draw(viewBox, shapes) {
  const svg = document.createElementNS(SVG, "svg");
  svg.setAttribute("viewBox", viewBox);
  svg.setAttribute("aria-hidden", "true");
  const make = (parent, tag, attrs) => {
    const node = document.createElementNS(SVG, tag);
    for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
    parent.append(node);
    return node;
  };
  for (const [tag, attrs] of shapes) {
    const node = make(svg, tag, attrs);
    if (attrs.fill !== "sweep") continue;
    // Each drawing has its own gradient. A shared one disappears when its first owner is hidden.
    const id = `sweep-${gradients += 1}`;
    const sweep = make(svg, "linearGradient", { id, x1: 0, y1: 0, x2: 1, y2: 1 });
    for (const [offset, color] of [[0, "#3b82f6"], [.55, "#6366f1"], [1, "#ec4899"]]) make(sweep, "stop", { offset, "stop-color": color });
    node.setAttribute("fill", `url(#${id})`);
  }
  return svg;
}

const mark = (tool) => draw("0 0 16 16", known(tool) ? TOOLS[tool][1] : OTHER);

/* ---------- icons ---------- */

/** The set to choose from, with a color for each. A recipe accepts the same names, see ICONS in contract.py. */
const ICONS = {
  analyst: ["3", "M3 3v16a2 2 0 0 0 2 2h16M18 17V9M13 17V5M8 17v-3"],
  architect: ["0", "m12.99 6.74 1.93 3.44M19.136 12a10 10 0 0 1-14.271 0M21 21l-2.16-3.84M3 21l8.02-14.26M14 5a2 2 0 1 1-4 0 2 2 0 0 1 4 0Z"],
  buyer: ["5", "M2.05 2.05l1.099-.028a1 1 0 0 1 1.008.815l2.69 14.347A1 1 0 0 0 7.83 18H18M4.563 5h16.435a1 1 0 0 1 .981 1.204l-1.026 6.226A2 2 0 0 1 18.962 14H6.25M20 20a2 2 0 1 1-4 0 2 2 0 0 1 4 0ZM10 20a2 2 0 1 1-4 0 2 2 0 0 1 4 0Z"],
  correctness: ["5", "M21.5 12a9.5 9.5 0 1 1-19 0 9.5 9.5 0 0 1 19 0ZM8 12.3l2.8 2.8L16 9.5"],
  cto: ["2", "m10.065 12.493-6.18 1.318a.934.934 0 0 1-1.108-.702l-.537-2.15a1.07 1.07 0 0 1 .691-1.265l13.504-4.44M13.56 11.747l4.332-.924M16 21l-3.105-6.21M16.485 5.94a2 2 0 0 1 1.455-2.425l1.09-.272a1 1 0 0 1 1.212.727l1.515 6.06a1 1 0 0 1-.727 1.213l-1.09.272a2 2 0 0 1-2.425-1.455zM6.158 8.633l1.114 4.456M8 21l3.105-6.21M14 13a2 2 0 1 1-4 0 2 2 0 0 1 4 0Z"],
  delivery: ["0", "M11 21.73a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16V8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73zM12 22V12M3.29 7L12 12 20.71 7M7.5 4.27l9 5.15"],
  designer: ["4", "m18 13-.654-4.736a4 4 0 0 0-2.756-3.266l-9.163-2.9a2 2 0 0 0-2.017.493l-.82.819a2 2 0 0 0-.492 2.017l2.9 9.163a4 4 0 0 0 3.266 2.756L13 18M18.648 12.352a1.205 1.205 0 0 1 1.704 0l1.296 1.296a1.205 1.205 0 0 1 0 1.704l-6.296 6.296a1.205 1.205 0 0 1-1.704 0l-1.296-1.296a1.205 1.205 0 0 1 0-1.704zM3 3l6.586 6.586M13 11a2 2 0 1 1-4 0 2 2 0 0 1 4 0Z"],
  editor: ["4", "M12 3H5a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7M18.375 2.625a1 1 0 0 1 3 3l-9.013 9.014a2 2 0 0 1-.853.505l-2.873.84a.5.5 0 0 1-.62-.62l.84-2.873a2 2 0 0 1 .506-.852z"],
  expert: ["2", "M21.42 10.922a1 1 0 0 0-.019-1.838L12.83 5.18a2 2 0 0 0-1.66 0L2.6 9.08a1 1 0 0 0 0 1.832l8.57 3.908a2 2 0 0 0 1.66 0zM22 10v6M6 12.5V16a6 3 0 0 0 12 0v-3.5"],
  operations: ["6", "M22 12h-2.48a2 2 0 0 0-1.93 1.46l-2.35 8.36a.25.25 0 0 1-.48 0L9.24 2.18a.25.25 0 0 0-.48 0l-2.35 8.36A2 2 0 0 1 4.49 12H2"],
  product: ["5", "M21.5 12a9.5 9.5 0 1 1-19 0 9.5 9.5 0 0 1 19 0ZM17.5 12a5.5 5.5 0 1 1-11 0 5.5 5.5 0 0 1 11 0ZM13.5 12a1.5 1.5 0 1 1-3 0 1.5 1.5 0 0 1 3 0Z"],
  reviewer: ["3", "M2.062 12.348a1 1 0 0 1 0-.696 10.75 10.75 0 0 1 19.876 0 1 1 0 0 1 0 .696 10.75 10.75 0 0 1-19.876 0M15 12a3 3 0 1 1-6 0 3 3 0 0 1 6 0Z"],
  security: ["1", "M20 13c0 5-3.5 7.5-7.66 8.95a1 1 0 0 1-.67-.01C7.5 20.5 4 18 4 13V6a1 1 0 0 1 1-1c2 0 4.5-1.2 6.24-2.72a1.17 1.17 0 0 1 1.52 0C14.51 3.81 17 5 19 5a1 1 0 0 1 1 1zM9 12l2 2 4-4"],
  skeptic: ["7", "M10 15a4 4 0 1 1-8 0 4 4 0 0 1 8 0ZM22 15a4 4 0 1 1-8 0 4 4 0 0 1 8 0ZM14 15a2 2 0 0 0-2-2 2 2 0 0 0-2 2M2.5 13 5 7c.7-1.3 1.4-2 3-2M21.5 13 19 7c-.7-1.3-1.5-2-3-2"],
  support: ["2", "M3 11h3a2 2 0 0 1 2 2v3a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2zm0 0a9 9 0 1 1 18 0m0 0v5a2 2 0 0 1-2 2h-1a2 2 0 0 1-2-2v-3a2 2 0 0 1 2-2zM21 16v2a4 4 0 0 1-4 4h-5"],
  tester: ["3", "M12 20v-9M14 7a4 4 0 0 1 4 4v3a6 6 0 0 1-12 0v-3a4 4 0 0 1 4-4zM14.12 3.88 16 2M21 21a4 4 0 0 0-3.81-4M21 5a4 4 0 0 1-3.55 3.97M22 13h-4M3 21a4 4 0 0 1 3.81-4M3 5a4 4 0 0 0 3.55 3.97M6 13H2M8 2l1.88 1.88M9 7.13V6a3 3 0 1 1 6 0v1.13"],
};
/** These two always look the same. */
const FIXED = {
  lead: [null, "M4 18h16M5 15 3.5 6.5 9 10l3-6 3 6 5.5-3.5L19 15z"],
  synthesizer: [null, "M8 6l4-4 4 4M12 2v10.3a4 4 0 0 1-1.172 2.872L4 22M20 22l-5-5"],
};
/** Names that recipes use for the same thing. */
const ALIASES = { design: "designer", tests: "tester", testing: "tester", reliability: "operations" };
const TOOL_ALIASES = { gemini: "antigravity" };

const own = (object, key) => Object.hasOwn(object, key ?? "") ? object[key] : undefined;
const parts = (id) => /^(.*?)(?:-(\d+))?$/.exec(id).slice(1);

function iconOf({ id, icon }) {
  const [name] = parts(id);
  return own(ICONS, icon) || own(FIXED, name) || own(ICONS, own(ALIASES, name) || name);
}

/** Decorative. The name, and the tool where it matters, are always beside it in words. */
function avatar(person, tone) {
  const [name, again] = parts(person.id);
  const { tool } = person;
  const icon = iconOf(person);
  const named = !icon && tool && (own(TOOL_ALIASES, name) || name) === shortName(tool);
  return h("span", { class: `avatar ${named ? "tool" : `tone-${tone}`}`, "aria-hidden": "true" },
    icon ? draw("0 0 24 24", [["path", { d: icon[1], class: "stroke" }]]) : named ? mark(tool)
      : again ? (name[0] + again[0]).toUpperCase() : name.slice(0, 2).toUpperCase(),
    named ? again && h("i", {}, again) : tool && h("i", {}, mark(tool)));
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
    const tone = one.id === lead ? "lead" : one.id === "synthesizer" ? "writer" : iconOf(one)?.[0];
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
    icon ? avatar({ id: person.id, icon }, ICONS[icon][0]) : avatar({ id: person.id, tool: person.tool }, iconOf({ id: person.id })?.[0] ?? tone),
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
