/** Start a chat: write the first message, choose who answers, send. */
import {api, loadPage} from "./api.js";
import {composer} from "./composer.js";
import {draft} from "./drafts.js";
import {fileBrowser, fileChips} from "./files.js";
import {planCard} from "./plan.js";
import {avatar, seatTones, shortName, toolName} from "./faces.js";
import {choose} from "./settings.js";
import {h, head, icon, page} from "./ui.js";

const STARTERS = [
  ["Check my latest changes", "Look at the latest changes in this project. What would you fix before merging, and why?"],
  ["Choose between options", "Help me choose between … and …. What would change your mind?"],
  ["Explain how it works", "How does … work in this project? Name the files to read first."],
];

export async function newChat(given, { projectName, show, open, again }) {
  // The sidebar lists recent work. On a phone it is hidden, so this page has to.
  const small = matchMedia("(max-width: 820px)").matches;
  const [known, { runs }] = await Promise.all([loadPage("GET", "/api/chats"), small ? loadPage("GET", "/api/runs") : { runs: [] }]);
  const recent = runs.filter((run) => run.chat).sort((a, b) => b.run - a.run).slice(0, 5);
  const unsent = draft("new-chat");
  const kept = given ? null : unsent.read();
  const installed = known.tools.filter((tool) => tool.installed);
  const usable = (agents) => (agents || []).filter((agent) => installed.some((tool) => tool.id === agent.tool));
  const first = [given?.agents, kept?.agents, known.agents].map(usable).find((agents) => agents.length)
    || installed.slice(0, 3).map((tool) => ({ id: shortName(tool.id), tool: tool.id }));
  // Panels that this project saved for a person to lead. They bring their own agents.
  // Most chats do without them, so the page never waits for the recipes folder.
  let panels = [];
  const reading = loadPage("GET", "/api/recipes").then(({ recipes }) => {
    panels = recipes.filter((item) => item.source === "project" && item.chair && item.conversation && !item.error && !item.missing.length);
  }, () => {});
  if (kept?.panel) await reading;
  const state = { text: "", agents: first.map((agent) => ({ ...agent })), panel: "", source: "files", files: [], pr: "", diff: "", about: null, ...kept };
  state.agents = usable(state.agents);
  if (!state.agents.length) state.agents = first;
  if (given?.about) state.about = given.about;
  if (!panels.some((item) => item.name === state.panel)) state.panel = "";
  let starting = false;

  const problem = h("p", { class: "error", role: "alert", hidden: true });
  const status = h("p", { class: "hint", role: "status" });
  const plan = h("div");
  const who = h("div", { class: "who", role: "group", "aria-label": "Who takes part" });
  const gallery = h("div", { class: "gallery inset", role: "group", "aria-label": "Ready-made roles" });
  const roles = h("details", { class: "fold" }, h("summary", {}, "Give them roles"), gallery);
  const settings = h("div", { class: "stack inset" });
  const more = h("details", { class: "fold" }, h("summary", {}, "Models and more agents"), settings);
  const chips = h("div", { class: "chips" });
  const browser = fileBrowser(() => state.files, toggleFile, projectName);
  const attachments = h("div", { class: "stack attachments", hidden: true });
  const attach = h("button", { type: "button", class: "ghost tiny", "aria-expanded": "false", onclick: () => {
    attachments.hidden = !attachments.hidden;
    attach.setAttribute("aria-expanded", String(!attachments.hidden));
    if (browser.node.hidden) browser.open();
  } }, icon("clip"), "Attach");
  const box = composer({ brief: true, tools: [attach], onsend: (message) => { start(message); return false; },
    onchange: (text) => { state.text = text; changed(); } });
  box.field.rows = 3;

  /** A change also withdraws a plan that was waiting for a confirmation. */
  function changed() {
    state.to = box.picked;
    plan.replaceChildren();
    problem.hidden = true;
    if (state.text.trim() || state.files.length || state.pr || state.diff || state.about) unsent.save(state); else unsent.clear();
  }

  const members = () => state.panel
    ? panels.find((item) => item.name === state.panel).participants.filter((one) => one.tool !== "human").map((one) => ({ ...one }))
    : state.agents;

  function nameFor(tool, except) {
    const base = shortName(tool), taken = new Set(state.agents.filter((agent) => agent !== except).map((agent) => agent.id));
    if (!taken.has(base)) return base;
    let n = 2;
    while (taken.has(`${base}-${n}`)) n += 1;
    return `${base}-${n}`;
  }

  const roleOf = (agent) => known.roles.find((role) => role.id === agent.id.replace(/-\d+$/, ""));

  /** A role goes to an agent that is here without one. Only then does it bring one more. */
  function giveRole(role) {
    const agent = state.agents.find((one) => !roleOf(one));
    if (agent) agent.id = role.id;
    else {
      const load = (tool) => state.agents.filter((one) => one.tool === tool.id).length;
      const tool = installed.reduce((least, one) => load(one) < load(least) ? one : least);
      state.agents.push({ id: role.id, tool: tool.id, added: true });
    }
  }

  function dropRole(agent) {
    if (agent.added) state.agents = state.agents.filter((one) => one !== agent);
    else agent.id = nameFor(agent.tool, agent);
  }

  function paintRoles() {
    const tone = seatTones(known.roles.map((role) => role.id));
    roles.hidden = !!state.panel || !installed.length;
    gallery.replaceChildren(...known.roles.map((role) => {
      const agent = state.agents.find((one) => one.id === role.id);
      return h("button", { type: "button", class: "role", "data-role": role.id, "aria-pressed": String(!!agent),
        disabled: !agent && state.agents.length >= 8 && state.agents.every(roleOf), onclick: () => {
          if (agent) dropRole(agent); else giveRole(role);
          paint();
          changed();
          gallery.querySelector(`[data-role="${role.id}"]`).focus();
        } }, avatar(role.id, tone(role.id), agent?.tool),
      h("span", {}, h("strong", {}, role.name), h("span", { class: "hint" }, role.about)));
    }));
  }

  function paintWho() {
    const tone = seatTones(members().map((agent) => agent.id));
    const about = (agent) => agent.model || (agent.id.startsWith(shortName(agent.tool)) ? null : toolName(agent.tool));
    const face = (agent) => [avatar(agent.id, tone(agent.id), agent.tool), agent.id, about(agent) ? h("span", { class: "hint" }, about(agent)) : null];
    const toggle = (tool, id, on, content, flip) => h("button", { type: "button", class: "agent", "aria-pressed": String(on), "data-agent": id, "data-tool": tool, onclick: () => {
      flip();
      paint(); // First, because it also takes a removed agent out of the recipients.
      changed();
      (who.querySelector(`[data-agent="${id}"]`) || who.querySelector(`[data-tool="${tool}"]`))?.focus();
    } }, content);
    if (state.panel) return who.replaceChildren(...members().map((agent) => h("span", { class: "by" }, face(agent))));
    // Each tool keeps its place: its agents, or the offer to add it.
    who.replaceChildren(...installed.flatMap((tool) => {
      const here = state.agents.filter((agent) => agent.tool === tool.id);
      const id = shortName(tool.id);
      return here.length ? here.map((agent) => toggle(tool.id, agent.id, true, face(agent), () => { state.agents = state.agents.filter((one) => one !== agent); }))
        : [toggle(tool.id, id, false, [h("span", { class: "avatar off", "aria-hidden": "true" }, icon("plus")), id], () => state.agents.push({ id, tool: tool.id }))];
    }));
  }

  function paintSettings() {
    const rows = state.panel ? [] : state.agents.map((agent) => {
      const tool = installed.find((one) => one.id === agent.tool);
      const models = [...new Set(["", ...tool.models.map((model) => model.id), agent.model].filter((model) => model !== undefined && model !== null))];
      const set = (key, value) => {
        if (value) agent[key] = value; else delete agent[key];
        if (key === "tool") {
          // Models and levels belong to a tool. So does the name, unless it is a role.
          delete agent.model;
          delete agent.effort;
          if (!roleOf(agent)) agent.id = nameFor(value, agent);
        }
        if (!agent.model && tool.effort_requires_model) delete agent.effort;
        changed();
        paint();
        settings.querySelector(`[data-settings="${agent.id}"] [data-key="${key}"]`)?.focus();
      };
      const pick = (label, key, values, words) => {
        const field = choose(label, values, agent[key] || "", (value) => set(key, value), words);
        field.querySelector("select").dataset.key = key;
        return field;
      };
      return h("div", { class: "agent-row", "data-settings": agent.id, role: "group", "aria-label": agent.id },
        h("strong", {}, agent.id),
        pick("Tool", "tool", installed.map((one) => one.id), toolName),
        tool.models.length ? pick("Model", "model", models, (value) => value || `${toolName(agent.tool)} default`) : null,
        tool.efforts.length && (agent.model || !tool.effort_requires_model) ? pick("Effort", "effort", ["", ...tool.efforts], (value) => value || "Default") : null);
    });
    settings.replaceChildren(...rows,
      h("div", { class: "row" }, state.panel ? "" : h("span", { class: "hint" }, "Add another"),
        state.panel ? "" : installed.map((tool) => h("button", { type: "button", class: "tiny", "aria-label": `Add another ${tool.name}`, disabled: state.agents.length >= 8, onclick: () => {
          state.agents.push({ id: nameFor(tool.id), tool: tool.id });
          paint();
          changed();
        } }, tool.name))),
      panels.length ? choose("Or use a panel saved in this project", ["", ...panels.map((item) => item.name)], state.panel, (value) => {
        state.panel = value;
        paint();
        changed();
      }, (value) => value || "No, use the agents above") : "");
  }

  function toggleFile(path) {
    if (!state.files.includes(path)) state.files.push(path);
    else state.files.splice(state.files.indexOf(path), 1);
    changed();
    paintFiles();
  }

  function paintFiles() {
    const names = [...state.files];
    chips.replaceChildren(
      ...(state.about ? fileChips([`Run ${state.about}`], () => { state.about = null; changed(); paintFiles(); }) : []),
      ...(state.pr ? fileChips([`PR #${state.pr}`], () => { state.pr = pull.value = ""; changed(); paintFiles(); }) : []),
      ...(state.diff ? fileChips([`diff ${state.diff}`], () => { state.diff = range.value = ""; changed(); paintFiles(); }) : []),
      ...fileChips(names, toggleFile));
    chips.hidden = !chips.childElementCount;
    browser.paint();
  }

  const pull = h("input", { inputmode: "numeric", value: state.pr, placeholder: "Number, such as 553", "aria-label": "Pull request number", oninput: (event) => {
    state.pr = event.target.value.trim().replace(/^#/, "");
    changed();
    paintFiles();
  } });
  const range = h("input", { value: state.diff, placeholder: "main...HEAD", "aria-label": "Git range", oninput: (event) => {
    state.diff = event.target.value.trim();
    changed();
    paintFiles();
  } });
  attachments.append(h("div", { class: "grid g2" },
    h("label", { class: "field" }, h("span", {}, "Pull request"), pull),
    h("label", { class: "field" }, h("span", {}, "Git range"), range)), browser.node);

  function paint() {
    paintWho();
    paintRoles();
    paintSettings();
    paintFiles();
    box.members(members().map((agent) => agent.id));
    box.field.placeholder = installed.length ? `Ask about ${projectName() || "this project"}, or anything else` : "Install an agent to start chatting";
  }

  async function start({ question, to }, planId) {
    if (starting) return;
    starting = true;
    problem.hidden = true;
    form.inert = true;
    status.textContent = "Starting the agents…";
    const input = {
      goal: question, message: { question, to },
      ...(state.panel ? { recipe: state.panel, origin: "project", shortcut: "chair" } : { agents: state.agents.map(({ id, tool, model, effort }) => ({ id, tool, model, effort })) }),
      material: state.files, ...(state.pr ? { pr: state.pr } : {}), ...(state.diff ? { diff: state.diff } : {}),
      ...(state.about ? { about: state.about } : {}),
    };
    try {
      const result = await api("POST", "/api/runs", { ...input, plan_id: planId });
      if (result.confirmation) {
        plan.replaceChildren(planCard(result.confirmation, { origin: state.panel ? "project" : "builtin", onApprove: (id) => start({ question, to }, id) }));
        plan.scrollIntoView({ behavior: "smooth", block: "nearest" });
      } else {
        unsent.clear();
        open(result.run);
        return;
      }
    } catch (error) {
      problem.textContent = error.message;
      problem.hidden = false;
    }
    starting = form.inert = false;
    status.textContent = "";
  }

  box.above(who);
  box.node.append(attachments, chips);
  const form = h("div", { class: "stack" }, box.node, status, roles, more);
  const starters = h("div", { class: "row starters" }, STARTERS.map(([label, words]) => h("button", { type: "button", class: "tiny", onclick: () => {
    box.put(words);
    const gap = words.indexOf("…");
    box.field.focus();
    if (gap >= 0) box.field.setSelectionRange(gap, gap + 1);
  } }, label)));
  const node = page(
    head("New chat", "Ask one agent or several. They read this project and each other’s answers, and never change your files."),
    !known.can_approve ? h("p", { class: "notice" }, "This page is read-only, so it cannot start a chat.") : null,
    !installed.length ? h("p", { class: "notice" }, "No agent is installed on this computer yet. Comitia can talk to ",
      known.tools.map((tool) => tool.name).join(", "), ". Install one and sign in, then reload this page.") : null,
    kept?.text ? h("p", { class: "hint row kept" }, "Kept from before.", h("button", { type: "button", class: "ghost tiny", onclick: () => { unsent.clear(); again(); } }, "Start over")) : null,
    starters, form, problem, plan,
    recent.length ? h("section", { class: "stack" }, h("h2", {}, "Go back to"), h("ul", { class: "card talks" }, recent.map((run) =>
      h("li", {}, h("a", { href: `#/chat/${run.run}` }, run.label))))) : null,
    h("p", { class: "hint" }, "Want a review, a debate or an estimate instead? ", h("a", { href: "#/new" }, "Run a recipe"), "."));
  node.classList.add("starting");
  if (!show(node)) return;
  roles.open = state.agents.some(roleOf);
  more.open = !!state.panel || !!kept?.agents?.some((agent) => agent.model);
  paint();
  if (!kept?.panel) reading.then(() => { if (panels.length && node.isConnected) paintSettings(); });
  box.put(state.text, state.to);
  box.fit();
  if (!known.can_approve || !installed.length) form.inert = true;
  else if (!matchMedia("(pointer: coarse)").matches) box.field.focus({ preventScroll: true });
}
