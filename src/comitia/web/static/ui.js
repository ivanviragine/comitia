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

const SHAPES = {
  bell: "M6 16V11a6 6 0 0 1 12 0v5l2 2H4zM10 21h4",
  arrow: "M4 12h15m-6-6 6 6-6 6",
  check: "m4 13 5 5L20 6",
  close: "M6 6l12 12M18 6 6 18",
  compare: "M4 5h6v14H4zM14 5h6v14h-6z",
  clip: "M20 11l-8.5 8.5a5 5 0 0 1-7-7L13 4a3.3 3.3 0 0 1 4.7 4.7l-8.5 8.5a1.7 1.7 0 0 1-2.4-2.4L14.5 7",
  copy: "M8 8h12v12H8z M4 15V4h11",
  down: "M12 5v14m-6-6 6 6 6-6",
  exchange: "M4 5h12v9H9l-5 4z M9 17h6l5 3v-9h-1",
  file: "M6 3h9l4 4v14H6z M14 3v5h5",
  lead: "M4 18h16M5 15 3.5 6.5 9 10l3-6 3 6 5.5-3.5L19 15z",
  new: "M5 3h14v18H5zM9 12h6m-3-3v6",
  plus: "M12 5v14M5 12h14",
  recipes: "M3 5h7v5H3zM14 14h7v5h-7zM10 7.5h7.5V14M6.5 10v6.5H14",
  reply: "M9 7l-5 5 5 5M4 12h10a6 6 0 0 1 6 6v1",
  runs: "M4 6h16M4 12h16M4 18h10",
  send: "M12 19V5m-6 6 6-6 6 6",
  stop: "M7 7h10v10H7z",
  setup: "M3 6h3m5 0h10M3 18h10m5 0h3M3 12h9m5 0h4M6 4h5v4H6zM12 10h5v4h-5zM13 16h5v4h-5z",
};

/** Decorative only. The words beside an icon always carry the meaning. */
function icon(name) {
  const space = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(space, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  svg.setAttribute("class", "icon");
  const path = document.createElementNS(space, "path");
  path.setAttribute("d", SHAPES[name]);
  svg.append(path);
  return svg;
}

/** A material path as people say it: a saved diff is named by where it came from. */
function materialLabel(path) {
  const pr = /\/diffs\/(?:[a-f0-9]{64}\/)?pr-(\d+)\.diff$/.exec(path);
  if (pr) return `PR #${pr[1]}`;
  const range = /\/diffs\/(?:[a-f0-9]{64}\/)?diff-(.+)\.diff$/.exec(path);
  if (range) return `diff ${range[1]}`;
  const earlier = /\/earlier\/[a-f0-9]{64}\/run-(\d+)\.md$/.exec(path);
  return earlier ? `run ${earlier[1]}` : path;
}

/** The server says "the tool's default model". Naming the tool is shorter and says more. */
const modelText = (seat) => seat.tool === "human" ? "person"
  : String(seat.model || "").replace(/^the tool's default model/, `${seat.tool || "tool"} default`);

const elapsed = (seconds) => seconds < 60 ? `${seconds}s`
  : seconds < 3600 ? `${Math.floor(seconds / 60)}m ${String(seconds % 60).padStart(2, "0")}s`
  : `${Math.floor(seconds / 3600)}h ${Math.floor(seconds / 60) % 60}m`;

/** Longer messages stay longer, and one that offers an action leaves time to reach it. */
function toast(text, action) {
  const el = document.getElementById("toast");
  const hide = () => { el.hidden = true; };
  el.replaceChildren(text);
  if (action) el.append(h("button", { type: "button", onclick: () => { hide(); action.run(); } }, action.label));
  el.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(hide, action ? 10000 : Math.max(2600, text.length * 70));
}

/** A question to settle before anything happens. Resolves to true only for the confirming button. */
function ask(title, { body, yes = "Continue", no = "Cancel", danger = false } = {}) {
  return new Promise((resolve) => {
    const dialog = h("dialog", { class: "ask", "aria-labelledby": "ask-title" },
      h("form", { method: "dialog", class: "stack" },
        h("h2", { id: "ask-title" }, title), body,
        h("div", { class: "row end" },
          h("button", { value: "no", formnovalidate: true }, no),
          h("button", { value: "yes", class: danger ? "danger" : "primary" }, yes))));
    // Going back in the browser leaves the page that asked.
    const leave = () => dialog.close("no");
    window.addEventListener("hashchange", leave, { once: true });
    dialog.addEventListener("close", () => {
      window.removeEventListener("hashchange", leave);
      dialog.remove();
      resolve(dialog.returnValue === "yes");
    });
    document.body.append(dialog);
    dialog.showModal();
  });
}

/** The page stays as it was. Only this line says that the server is away. */
function offline(stage, message, retry) {
  if (stage.querySelector(".offline")) return;
  stage.prepend(h("div", { class: "notice offline row spread", role: "alert" }, h("span", {}, message),
    h("button", { type: "button", onclick: retry }, "Try again")));
}

/** A unified diff, with a word for color-blind readers in the line's own mark. */
function diffView(text) {
  const kind = (line) => /^(\+\+\+|---|@@)/.test(line) ? "place" : line[0] === "+" ? "added" : line[0] === "-" ? "removed" : "";
  return h("pre", { class: "material diff" }, text.replace(/\n$/, "").split("\n").map((line) => h("span", { class: kind(line) }, line, "\n")));
}

const when = (iso) =>
  iso
    ? new Date(iso).toLocaleString(undefined, {
        month: "short", day: "numeric", hour: "2-digit", minute: "2-digit",
      })
    : "";

/** "5 min ago" for today, a date after that. The full time stays on hover. */
function ago(iso) {
  const at = Date.parse(iso || "");
  if (Number.isNaN(at)) return null;
  const minutes = Math.floor((Date.now() - at) / 60000);
  const text = minutes < 1 ? "just now" : minutes < 60 ? `${minutes} min ago`
    : minutes < 1440 ? `${Math.floor(minutes / 60)} h ago` : when(iso);
  return h("time", { datetime: iso, title: new Date(at).toLocaleString() }, text);
}

const countOf = (n, noun) => `${n} ${noun}${n === 1 ? "" : "s"}`;
const sentence = (text) => text.charAt(0).toUpperCase() + text.slice(1).replaceAll("_", " ");

const STATUS = {
  waiting: ["Needs a reply", "attention"],
  starting: ["Starting", "live"],
  running: ["Running", "live"],
  done: ["Done", "good"],
  partial: ["Partial", "warn"],
  failed: ["Failed", "bad"],
  interrupted: ["Interrupted", "bad"],
  stopped: ["Stopped", "plain"],
  unavailable: ["Unavailable", "plain"],
};

function statusTag(status) {
  const [text, tone] = STATUS[status] || [sentence(String(status)), "plain"];
  return h("span", { class: `tag status ${tone}` }, text);
}

/**
 * One color per participant, in recipe order, so the same person is easy to follow
 * from the roster to a turn to a finding. The lead keeps the accent color.
 */
function seatTones(ids, lead) {
  const tones = new Map();
  let next = 0;
  for (const id of ids) {
    if (id === lead) tones.set(id, "lead");
    else if (id === "synthesizer") tones.set(id, "writer");
    else tones.set(id, String(next++ % 6));
  }
  return (id) => tones.get(id) ?? (id === lead ? "lead" : "writer");
}

/** Tools whose first letters are the same, and the second of two agents with one name. */
const INITIALS = { codex: "CX", copilot: "CP" };
function avatar(id, tone) {
  const again = /^(\w).*-(\d)$/.exec(id);
  return h("span", { class: `avatar tone-${tone}`, "aria-hidden": "true" }, again ? (again[1] + again[2]).toUpperCase() : INITIALS[id] || id.slice(0, 2).toUpperCase());
}

function copyButton(value, label = "Copy", name = label) {
  return h("button", { type: "button", class: "ghost tiny", "aria-label": name, onclick: async () => {
    try {
      await navigator.clipboard.writeText(typeof value === "function" ? value() : value);
      toast("Copied");
    } catch {
      toast("Could not copy; select the text instead");
    }
  } }, icon("copy"), label);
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

export {
  h, icon, ask, diffView, offline, toast, when, ago, elapsed, countOf, sentence, materialLabel, modelText, statusTag, seatTones, avatar,
  copyButton, page, head,
};
