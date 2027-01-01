/**
 * The message box of a chat. It owns the words and who they go to.
 * The page decides what sending means, and answers whether it took the words.
 */
import {h, icon} from "./ui.js";

const touch = matchMedia("(pointer: coarse)");

export function composer({ onsend, onchange = () => {}, tools = [], brief = false }) {
  let members = [];
  let chosen = null; // Null is everyone, so a chat that gains a member keeps meaning everyone.
  let naming = false; // "@a @b hello" adds b to a. A mention in the next message starts over.
  const field = h("textarea", { rows: 1, "aria-label": "Message", oninput: edited, onkeydown: key, onblur: () => setTimeout(() => { people.hidden = true; }, 150) });
  const to = h("div", { class: "to", role: "group", "aria-label": "Who answers" });
  const people = h("div", { class: "mentions", role: "group", "aria-label": "Mention someone", hidden: true });
  const go = h("button", { type: "button", class: "primary send", "aria-label": "Send", title: "Enter sends, Shift + Enter starts a new line", onclick: submit }, icon("send"));
  const end = h("div", { class: "row end" }, go);
  // With nothing else to offer, the button sits beside the words and the box stays one line high.
  const node = h("div", { class: "card writer" }, to, h("div", { class: "writing" }, people, field, tools.length ? null : end),
    tools.length ? h("div", { class: "row spread" }, h("div", { class: "row" }, tools), end) : null);

  const recipients = () => chosen ? members.filter((who) => chosen.has(who)) : members;

  function fit() {
    field.style.height = "auto";
    field.style.height = Math.min(field.scrollHeight + 2, innerHeight * 0.4) + "px";
  }

  function paint() {
    to.hidden = members.length < 2 || (brief && !chosen);
    to.replaceChildren(h("span", { class: "hint" }, "To"),
      h("button", { type: "button", class: "tiny", "aria-pressed": String(!chosen), onclick: () => address(null) }, "Everyone"),
      ...members.map((who) => h("button", { type: "button", class: "tiny", "data-to": who, "aria-pressed": String(!!chosen?.has(who)), onclick: () => {
        const next = new Set(chosen || []);
        if (!next.delete(who)) next.add(who);
        address(next);
        (to.hidden ? field : to.querySelector(`[data-to="${who}"]`)).focus();
      } }, who)));
    field.placeholder = !chosen || members.length < 2 ? (members.length === 1 ? `Message ${members[0]}` : "Message everyone, or start with @ to pick") : `Message ${recipients().join(" and ")}`;
    go.disabled = !field.value.trim() || !members.length;
  }

  /** Nobody, or every member, is the same as everyone. */
  function choose(next) {
    const known = new Set(members.filter((who) => next?.has(who)));
    chosen = known.size && known.size < members.length ? known : null;
    paint();
  }

  /** The person's own choice belongs to the draft, so it is kept with the words. */
  function address(next) {
    choose(next);
    onchange(field.value);
  }

  /** A leading @name picks who answers. Anywhere else it is only a word. */
  function mention() {
    const typed = /^\s*@([\w-]*)(\s?)/.exec(field.value);
    if (!typed || members.length < 2) {
      people.hidden = true;
      return;
    }
    const wanted = typed[1].toLowerCase();
    const options = ["everyone", ...members].filter((who) => who.toLowerCase().startsWith(wanted));
    if (typed[2]) {
      const exact = ["everyone", ...members].find((who) => who.toLowerCase() === wanted);
      if (exact) return pick(exact);
    }
    people.hidden = !!typed[2] || !options.length;
    people.replaceChildren(...options.map((who) => h("button", { type: "button", class: "tiny", onclick: () => pick(who) }, "@" + who)));
  }

  function pick(who) {
    field.value = field.value.replace(/^\s*@[\w-]*\s?/, "");
    people.hidden = true;
    choose(who === "everyone" ? null : new Set([...(naming && chosen ? chosen : []), who]));
    naming = true;
    field.focus();
    edited();
  }

  function edited() {
    mention();
    if (field.value.trim() && !/^\s*@/.test(field.value)) naming = false;
    fit();
    go.disabled = !field.value.trim() || !members.length;
    onchange(field.value);
  }

  function key(event) {
    // An input method uses Enter to accept a word.
    if (event.isComposing || event.keyCode === 229) return;
    if (!people.hidden) {
      if (event.key === "Escape") { people.hidden = true; event.preventDefault(); return; }
      if (event.key === "Enter" || event.key === "Tab") {
        event.preventDefault();
        people.querySelector("button").click();
        return;
      }
    }
    if (event.key !== "Enter" || event.shiftKey) return;
    // On a phone, Enter is the only way to start a new line.
    if (touch.matches && !event.ctrlKey && !event.metaKey) return;
    event.preventDefault();
    submit();
  }

  function submit() {
    const question = field.value.trim();
    if (!question || go.disabled) return;
    if (onsend({ question, to: recipients() }) === false) return;
    put("");
  }

  function put(text, recipient) {
    field.value = text;
    if (recipient !== undefined) choose(recipient && new Set(recipient));
    edited();
  }

  return {
    node, field, end, put, fit,
    get text() { return field.value; },
    get to() { return recipients(); },
    /** Null while the message is for everyone. */
    get picked() { return chosen && [...chosen]; },
    only(who) { address(who ? new Set([who]) : null); field.focus(); },
    members(next) { members = next; choose(chosen); },
    /** Extra rows above the words, such as who takes part in a new chat. */
    above(...kids) { node.prepend(...kids); },
  };
}
