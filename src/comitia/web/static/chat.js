/** Talking with the agents: one page that stays put while they answer. */
import {api, loadPage} from "./api.js";
import {announce, notifyButton} from "./attention.js";
import {composer} from "./composer.js";
import {draft} from "./drafts.js";
import {avatar, seatTones, toolName} from "./faces.js";
import {h, ask, copyButton, countOf, elapsed, head, icon, materialLabel, offline, page, toast} from "./ui.js";
import {prose} from "./text.js";

const list = (names) => names.length < 2 ? names.join("") : names.slice(0, -1).join(", ") + " and " + names.at(-1);
const firstLine = (text) => {
  const line = (text || "").trim().split("\n")[0];
  return line.length <= 90 ? line : line.slice(0, 89).trimEnd() + "…";
};

/** Openings for the next message. They fill the box and are never sent on their own. */
const NUDGES = [
  ["Reply to each other", "Respond to each other’s last answers. Where do you agree, where don’t you, and why?", 2],
  ["Where do you disagree?", "List only the points where you still disagree, with the strongest reason for your side.", 2],
  ["Sum up", "Sum up where we are in five lines or fewer, then give the next step.", 1],
];

const view = draft("chat-view"); // Side by side, or one below the other.

export function mountChat(id, stage, { refreshRecent, named, again }) {
  let data = null, disposed = false, timer, ticket = 0, latest, missed = 0, tone;
  // A message is in one place at a time: the box, waiting above it, in a confirmation, or on its way.
  let held = [], confirming = null, sending = null;
  const unsent = draft("chat", id);
  const title = h("h1", {}), eyebrow = h("p", { class: "eyebrow" }), members = h("div", { class: "people-line" });
  const actions = h("div", { class: "actions" });
  const thread = h("div", { class: "thread" });
  const spoken = h("p", { class: "sr", role: "status" });
  const line = h("div", { class: "row chat-line" });
  const problem = h("p", { class: "error", role: "alert", hidden: true });
  const news = h("button", { type: "button", class: "news", hidden: true }, "New answer", icon("down"));
  const stop = h("button", { type: "button", class: "danger", onclick: halt }, icon("stop"), "Stop");
  const box = composer({ onsend: submit, onchange: remember });
  box.end.prepend(stop);
  const ending = h("div", { class: "card row spread", hidden: true });
  const dock = h("div", { class: "dock" }, news, line, problem, box.node, ending);
  const node = h("div", { class: "page chat" },
    h("header", { class: "head" }, h("div", {}, title, h("div", { class: "row about" }, eyebrow, members)), actions), thread, spoken, dock);

  function remember() {
    const messages = [confirming, unseen(), ...held, { question: box.text, to: box.to }].filter((message) => message?.question.trim());
    if (messages.length) unsent.save(messages); else unsent.clear();
    if (data) paintDock(); // The suggestions make way for the person's own words.
  }

  /** The message on its way, until the record shows it too. */
  const unseen = () => sending && !sending.seen ? sending : null;

  /* ---------- the conversation ---------- */

  const memberOf = (who) => data.members.find((member) => member.id === who) || { id: who };

  function answer(reply, repeat) {
    const member = memberOf(reply.who);
    const card = h("article", { class: `answer ${reply.state}`, "data-who": reply.who },
      h("header", { class: "row" }, avatar(reply.who, tone(reply.who), member.tool), h("div", { class: "grow" }, h("strong", {}, reply.who),
        h("p", { class: "hint" }, [member.tool && toolName(member.tool), member.model, reply.state === "answered" && reply.seconds ? elapsed(reply.seconds) : null].filter(Boolean).join(" · "))),
        reply.state === "answered" && data.members.length > 1
          ? h("button", { type: "button", class: "ghost tiny", "aria-label": `Reply only to ${reply.who}`, onclick: () => box.only(reply.who) }, icon("reply"), h("span", { class: "wide" }, "Reply")) : null,
        reply.state === "answered" ? copyButton(reply.value, "", `Copy the answer from ${reply.who}`) : null));
    if (reply.state === "answered") card.append(prose(reply.value));
    else if (reply.state === "waiting" || reply.state === "working") {
      card.append(h("p", { class: "typing" }, h("i"), h("i"), h("i"), h("span", { class: "hint" }, reply.seconds > 2 ? elapsed(reply.seconds) : "")));
    } else {
      card.append(h("p", { class: reply.state === "failed" ? "error" : "hint" }, reply.reason || "Stopped before answering."));
      if (repeat) card.append(h("div", {}, h("button", { type: "button", class: "tiny", onclick: () => send({ question: repeat, to: [reply.who] }) }, "Ask again")));
    }
    return card;
  }

  function said(question, to, note) {
    return h("div", { class: "said" },
      to.length < data.members.length ? h("p", { class: "hint" }, "To " + list(to)) : null,
      h("div", { class: "bubble" }, prose(question)), note);
  }

  function paintThread() {
    const rounds = [...data.rounds];
    if (unseen()) rounds.push({ ...sending, replies: sending.to.map((who) => ({ who, state: "waiting" })) });
    const fresh = [];
    for (const old of thread.querySelectorAll(".held")) old.remove();
    rounds.forEach((round, index) => {
      let group = thread.children[index];
      const key = JSON.stringify([round.question, round.to]);
      if (!group || group.key !== key) {
        const replacement = h("section", { class: "exchange-turn", "aria-label": `Message ${index + 1}` },
          said(round.question, round.to), h("div", { class: "answers" }));
        replacement.key = key;
        if (group) group.replaceWith(replacement); else thread.append(replacement);
        group = replacement;
      }
      const answers = group.querySelector(".answers");
      // Only the last round offers to ask again, so an old failure stays quiet.
      const again = index === rounds.length - 1 && !sending && ["you", "stopped"].includes(data.turn) && data.left > 0 && data.can_approve;
      round.replies.forEach((reply, place) => {
        const old = answers.children[place];
        const repeat = again && ["failed", "stopped"].includes(reply.state) ? round.question : null;
        const now = JSON.stringify([reply, repeat]);
        if (old?.now === now) return;
        const card = answer(reply, repeat);
        card.now = now;
        if (reply.state === "answered" && old && !old.classList.contains("answered")) fresh.push(card);
        if (old) old.replaceWith(card); else answers.append(card);
      });
    });
    while (thread.children.length > rounds.length) thread.lastChild.remove();
    for (const message of held) {
      const waiting = said(message.question, message.to, h("p", { class: "hint row end" }, message.paused ? "Not sent." : "Sends when they are done.",
        message.paused ? h("button", { type: "button", class: "ghost tiny", "aria-label": `Send to ${list(message.to)}`, onclick: () => release(message) }, "Send") : null,
        h("button", { type: "button", class: "ghost tiny", onclick: () => takeBack(message) }, "Edit")));
      waiting.classList.add("held");
      (rounds.length ? thread.lastChild : thread).append(waiting); // Inside the running exchange, so nothing above it moves.
    }
    if (!rounds.length) thread.append(h("p", { class: "hint empty" }, `Nothing was asked yet. ${list(data.members.map((member) => member.id))} will read the goal and the attached material with your first message.`));
    if (data.closing) thread.append(h("div", { class: "said closing" }, h("p", { class: "hint" }, data.decides ? "Your decision" : "Your closing note"),
      h("div", { class: "bubble" }, prose(data.closing))));
    thread.classList.toggle("beside", !!view.read());
    if (fresh.length) {
      spoken.textContent = list(fresh.map((card) => card.dataset.who)) + " answered.";
      const below = fresh.find((card) => card.getBoundingClientRect().top > dock.getBoundingClientRect().top - 40);
      if (below) {
        news.hidden = false;
        news.onclick = () => { below.scrollIntoView({ block: "start", behavior: "smooth" }); news.hidden = true; };
        news.target = below;
      }
    }
  }

  /** The latest message goes to the top, and the answers fill in below it without moving the page. */
  function toLatest(smooth) {
    thread.querySelector(".exchange-turn:last-of-type")?.scrollIntoView({ block: "start", behavior: smooth ? "smooth" : "auto" });
  }

  function scrolled() {
    if (!news.hidden && news.target && news.target.getBoundingClientRect().top < dock.getBoundingClientRect().top - 40) news.hidden = true;
  }

  /* ---------- around it ---------- */

  function asMarkdown() {
    return [`# ${firstLine(data.goal || data.rounds[0]?.question) || "Chat " + id}`,
      ...data.rounds.flatMap((round) => [`**You** to ${list(round.to)}\n\n${round.question}`,
        ...round.replies.map((reply) => `**${reply.who}**\n\n${reply.value ?? "_No answer._"}`)]),
      data.closing ? `**You, closing**\n\n${data.closing}` : null].filter(Boolean).join("\n\n");
  }

  function paintHead() {
    const name = firstLine(data.goal || data.rounds[0]?.question) || "Chat " + id;
    const key = JSON.stringify([name, data.turn, data.rounds.length, data.members, !!view.read()]);
    if (actions.key === key) return;
    actions.key = key;
    named(name);
    title.textContent = title.title = name;
    const files = data.material.map(materialLabel).filter((file) => file !== `run ${data.about}`);
    eyebrow.replaceChildren(`Chat ${id}`, data.recipe === "chat" ? "" : ` · ${data.recipe}`, files.length ? ` · ${files.slice(0, 2).join(", ")}${files.length > 2 ? ` and ${files.length - 2} more` : ""}` : "",
      ...(data.about ? [" · ", h("a", { href: `#/run/${data.about}` }, `About run ${data.about}`)] : []));
    members.replaceChildren(...data.members.map((member) => h("span", { class: "by" }, avatar(member.id, tone(member.id), member.tool), member.id,
      h("span", { class: "hint" }, [member.model, member.effort].filter(Boolean).join(" · ")))));
    const wide = data.rounds.some((round) => round.to.length > 1);
    actions.replaceChildren(
      wide ? h("button", { type: "button", class: "ghost beside-toggle", "aria-pressed": String(!!view.read()), onclick: () => {
        view.save(!view.read());
        paintHead();
        paintThread();
      } }, icon("compare"), "Side by side") : "",
      data.rounds.length ? copyButton(asMarkdown, "Copy chat") : "",
      ["ended", "stopped"].includes(data.turn) ? h("a", { class: "button ghost", href: `#/run/${id}`, title: "Plan, access, usage and the saved record" }, "Details") : "",
      ["you", "stopped"].includes(data.turn) && data.rounds.length && data.can_approve ? h("button", { type: "button", class: "ghost", onclick: finish }, "Finish") : "");
  }

  function paintDock() {
    const busy = data.turn === "agents" || !!sending;
    const waiting = (unseen() ? sending.to : data.rounds.at(-1)?.replies.filter((reply) => ["waiting", "working"].includes(reply.state)).map((reply) => reply.who)) || [];
    const out = data.left < 1;
    const closed = data.turn === "ended" || (out && !busy) || !data.can_approve;
    box.node.hidden = closed || data.turn === "stuck";
    ending.hidden = !(closed || data.turn === "stuck");
    stop.hidden = !(busy && data.can_stop && waiting.length);
    const key = JSON.stringify([busy, waiting, closed, data.turn, data.left, data.reason, data.notice, !!box.text.trim()]);
    if (line.key === key) return;
    line.key = key;
    line.replaceChildren();
    if (busy) {
      line.append(h("span", { class: "hint" }, waiting.length ? `${list(waiting)} ${waiting.length === 1 ? "is" : "are"} answering` : data.rounds.length ? "Saving…" : "Starting…"), notifyButton() || "");
    } else if (!closed && data.turn !== "stuck") {
      const answered = new Set(data.rounds.flatMap((round) => round.replies).filter((reply) => reply.state === "answered").map((reply) => reply.who)).size;
      if (data.turn === "stopped") line.append(h("span", { class: "hint" }, stoppedWords()));
      if (data.notice) line.append(h("span", { class: "hint" }, data.notice));
      if (!data.rounds.length && data.goal && !box.text.trim()) {
        line.append(h("button", { type: "button", class: "tiny nudge", onclick: () => { box.put(data.goal); box.field.focus(); paintDock(); } }, "Start with the goal"));
      }
      if (!box.text.trim()) line.append(...NUDGES.filter(([, , least]) => answered >= least)
        .map(([label, words, least]) => h("button", { type: "button", class: "tiny nudge", onclick: () => {
          if (least > 1) box.only(null);
          box.put(words);
          box.field.focus();
          paintDock();
        } }, label)));
      if (data.left <= 3) line.append(h("span", { class: "hint" }, `${countOf(data.left, "message")} left in this chat`));
    }
    if (!ending.hidden) {
      const more = h("button", { type: "button", class: "primary", onclick: () => again({ about: Number(id), agents: data.recipe === "chat" ? data.members : null }) }, "Continue in a new chat");
      ending.replaceChildren(...(data.turn === "stuck" ? [
        h("p", {}, data.reason || "Your message is saved, but the agents did not start."),
        h("div", { class: "row" }, h("button", { type: "button", class: "primary", onclick: resend }, "Try again"))]
        : !data.can_approve ? [h("p", {}, "This page is read-only.")]
        : [h("p", {}, data.turn === "ended" ? "This chat is finished." : "This chat has no messages left. The next one can read all of it."),
          h("div", { class: "row" }, more, data.turn === "ended" ? "" : h("button", { type: "button", onclick: finish }, "Finish"))]));
    }
  }

  function stoppedWords() {
    return data.status === "failed" && data.reason ? data.reason : "Stopped. Your next message goes on from here.";
  }

  function paint() {
    if (!data) return;
    tone = seatTones(data.members.map((member) => member.id));
    box.members(data.members.map((member) => member.id));
    paintHead();
    paintThread();
    paintDock();
  }

  /* ---------- sending ---------- */

  function submit(message) {
    if (sending || data.turn === "agents") {
      const last = held.at(-1);
      problem.hidden = true;
      if (last && !last.paused && together(last, message)) last.question += "\n\n" + message.question;
      else if (held.length < data.left - (unseen() ? 1 : 0)) held.push({ ...message });
      else {
        tell("No messages are left in this chat after the ones that are waiting.");
        return false;
      }
      paint();
      [...thread.querySelectorAll(".held")].at(-1).scrollIntoView({ block: "nearest", behavior: "smooth" });
      return true;
    }
    send(message);
    return true;
  }

  function tell(words, reading = false) {
    problem.textContent = words;
    problem.hidden = false;
    problem.reading = reading; // The next reading that works takes it away again.
  }

  /** Messages are joined only when the same agents are to read both. */
  const together = (one, other) => String([...one.to].sort()) === String([...other.to].sort());

  /** Unsent words go back into the box. Those for other agents stay above it until the person decides. */
  function giveBack(messages) {
    const apart = [];
    for (const message of [...messages].reverse()) {
      if (!message.question.trim()) continue;
      if (!box.text.trim()) box.put(message.question, message.to);
      else if (!apart.length && together(message, box)) box.put(message.question + "\n\n" + box.text);
      else apart.unshift({ question: message.question, to: message.to, paused: true });
    }
    held = [...apart, ...held];
    remember();
    paint();
  }

  function takeBack(message) {
    if (box.text.trim() && !together(message, box)) {
      message.paused = true;
      tell("Send or clear what you are writing first. It is for other agents.");
      paint();
      return;
    }
    problem.hidden = true;
    held = held.filter((one) => one !== message);
    giveBack([message]);
    box.field.focus();
  }

  /** After a refusal nothing else goes out by itself. */
  function takeBackAll(...first) {
    const messages = [...first, ...held];
    held = [];
    giveBack(messages);
  }

  function release(message) {
    problem.hidden = true;
    message.paused = false;
    if (data.turn === "agents" || sending || confirming) return paint();
    held = held.filter((one) => one !== message);
    send(message);
  }

  /** Each message waits until the one before it is settled. */
  function sendNext() {
    const due = held.find((message) => !message.paused);
    if (!due || sending || confirming || data.turn === "agents") return;
    if (data.turn !== "you" || data.left < 1) return takeBackAll();
    held = held.filter((message) => message !== due);
    send(due);
  }

  const recorded = ({ question, to, at }) => data.rounds.slice(at).some((round) => round.question === question && together(round, { to }));

  async function send({ question, to }) {
    if (sending || confirming) return;
    problem.hidden = true;
    if (data.confirm) {
      confirming = { question, to };
      remember();
      const agreed = await ask(`Ask ${list(to)}?`, { yes: "Send",
        body: h("p", {}, "This project asks for a confirmation every time agents start. This message starts one session for each of them, or a second one if the first fails.") });
      confirming = null;
      if (disposed) return;
      if (!agreed) return takeBackAll({ question, to });
    }
    const message = sending = { question, to, at: data.rounds.length };
    remember();
    paint();
    toLatest(true);
    let failure = null;
    try {
      const result = await api("POST", `/api/chats/${id}/say`, { request_id: data.request?.id, message: { question, to } });
      if (result.changes.length) toast(result.changes.join(" "));
    } catch (error) { failure = error; }
    if (disposed) return;
    message.accepted = !failure;
    await load(); // Settles an accepted message, now or as soon as the record can be read again.
    if (disposed) return;
    if (failure) {
      sending = null;
      // The answer can get lost after the message arrived. The record decides.
      if (recorded(message)) { remember(); paint(); } else {
        takeBackAll(message);
        tell(failure.message);
      }
      sendNext();
    }
    refreshRecent();
  }

  async function act(path, payload) {
    problem.hidden = true;
    try { await api("POST", path, payload); } catch (error) { tell(error.message); }
    if (disposed) return;
    await load();
    refreshRecent();
  }
  const resend = () => act(`/api/chats/${id}/resend`, {});
  async function halt() {
    stop.disabled = true;
    await act(`/api/runs/${id}/stop`, {});
    stop.disabled = false;
    // The last answer can arrive first. Then there was nothing left to stop.
    if (data.turn !== "agents") problem.hidden = true;
  }

  async function finish() {
    const words = h("textarea", { rows: 4, required: true });
    const label = data.decides ? "What did you decide?" : "What came out of it?";
    if (!await ask("Finish this chat?", { yes: "Finish", body: [
      h("p", {}, "Your words become the result of this run. You can go on later in a new chat."),
      h("label", { class: "field" }, h("span", {}, label), words)] })) return;
    await act(`/api/chats/${id}/say`, { request_id: data.request?.id, final: words.value });
  }

  /* ---------- following ---------- */

  const load = () => latest = read();

  async function read() {
    clearTimeout(timer);
    const mine = ++ticket;
    try {
      const next = await loadPage("GET", `/api/chats/${id}?poll=1`);
      if (disposed) return;
      if (mine !== ticket) return latest;
      missed = 0;
      if (problem.reading) problem.hidden = true;
      stage.querySelector(":scope .offline")?.remove();
      const before = data;
      data = next;
      if (!before) {
        stage.replaceChildren(node);
        paint(); // The box has to know the agents before it can take their messages back.
        // A message that was on its way when the page closed can have arrived since.
        giveBack((unsent.read() || []).filter((message) => message.at === undefined || !recorded(message)));
        box.fit();
        if (data.rounds.length > 1) toLatest(false);
        if (data.turn !== "ended" && !matchMedia("(pointer: coarse)").matches) box.field.focus({ preventScroll: true });
      } else {
        if (sending && (sending.accepted || recorded(sending))) {
          if (sending.accepted) sending = null; else sending.seen = true;
          remember();
        }
        paint();
        if (before.turn === "agents" && data.turn !== "agents") {
          announce(`Chat ${id} ${data.turn === "you" ? "has new answers." : "stopped."}`);
          refreshRecent();
        }
        if (before.turn !== "ended" && data.turn === "ended") thread.lastChild.scrollIntoView({ block: "nearest", behavior: "smooth" });
      }
      sendNext();
    } catch (error) {
      if (disposed) return;
      if (mine !== ticket) return latest;
      if (error.status === 404 && !data) { location.replace(`#/run/${id}`); return; }
      if (!data) throw error;
      if (error.offline) offline(stage, error.message, () => load());
      else tell(error.message, true);
      missed += 1;
    }
    if (!disposed) timer = setTimeout(load, missed ? Math.min(2000 * missed, 15_000) : data.turn === "agents" || sending ? 1000 : 15_000);
  }

  document.addEventListener("scroll", scrolled, { capture: true, passive: true });
  return {
    ready: load(),
    close() {
      disposed = true;
      clearTimeout(timer);
      document.removeEventListener("scroll", scrolled, { capture: true });
    },
  };
}
