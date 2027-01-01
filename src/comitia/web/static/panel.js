import {avatar} from "./faces.js";
import {h, copyButton, countOf} from "./ui.js";
import {prose} from "./text.js";

export const pretty = value => typeof value === "string" ? value : JSON.stringify(value, null, 2);

/** `seats` supplies what the page knows about each speaker: a color, a tool, a stance or model. */
export function conversation(turns, chair, live = false, seats = {}) {
  if (!Array.isArray(turns)) return h("p", {class:"notice"}, "Record unavailable");
  const missing = new Set();
  function gaps() {
    const notes = [...missing].map(role => h("p", {class:"muted"}, "No reply from " + role));
    missing.clear();
    return notes;
  }
  const rows = turns.map(turn => {
    if (!turn || typeof turn.role !== "string" || !("value" in turn)) {
      return h("p", {class:"notice"}, "Turn unavailable");
    }
    const leading = turn.role === chair;
    const before = leading ? gaps() : [];
    if (leading && Array.isArray(turn.to)) turn.to.forEach(id => missing.add(id));
    missing.delete(turn.role);
    const about = Array.isArray(turn.to) ? "asked " + turn.to.join(" and ") : seats.about?.(turn.role);
    return [before, h("article", {class:"message" + (leading ? " leading" : ""), "data-turn":turn.id},
      avatar(turn.role, leading ? "lead" : seats.tone?.(turn.role) ?? "writer", seats.tool?.(turn.role)),
      h("div", {}, h("div", {class:"row"}, h("strong", {}, turn.role),
        h("span", {class:"hint grow"}, about),
        copyButton(() => pretty(turn.value), "", "Copy the turn from " + turn.role)),
        prose(pretty(turn.value))))];
  });
  return h("div", {class:"conversation"}, rows, live ? null : gaps());
}

export function chairAction(pending, run) {
  const ids = list => Array.isArray(list) && list.every(id => typeof id === "string" && id.trim())
    && new Set(list).size === list.length;
  const a = pending?.turn_action;
  return a?.version === 1 && ["chair","consult"].includes(a.kind) && a.run === run && ids(a.recipients)
    && (a.kind !== "consult" || a.recipients.length === (a.remaining ? 1 : 0))
    && (a.members === undefined || ids(a.members) && a.recipients.every(id => a.members.includes(id)))
    && a.request_id === pending.id && a.role === pending.role
    && ids(a.actions) && a.actions.includes("close") && a.actions.every(k => ["ask","close"].includes(k))
    && ["private","shared"].includes(a.visibility) && (a.actions.includes("ask") === (a.remaining > 0))
    && (!!a.recipients.length === (a.remaining > 0)) && Number.isInteger(a.remaining)
    && a.remaining >= 0 && ["moderate","decide"].includes(a.authority)
    && Array.isArray(a.history) ? a : null;
}

// Never restore while merely loading a run. The current request must opt in.
export function draftFor(project, data, memory) {
  const request = data.pending, action = chairAction(request, data.run);
  const key = "comitia.panel." + JSON.stringify([project,data.run]);
  // Consultation edits survive a failed request in this view only.
  const persistent = action?.kind === "chair" && action.allow_client_draft === true;
  const allowed = (persistent || action?.kind === "consult") && data.turn_state === "actionable"
    && data.can_approve && !request.obsolete && !request.blocked;
  const identity = allowed ? JSON.stringify([project,data.run,request.role,request.id,action.kind,
    action.recipients,action.remaining,action.authority,action.actions,action.visibility]) : null;
  let value;
  function discard() {
    memory.draft = undefined;
    try { sessionStorage.removeItem(key); } catch { /* Storage may be blocked. */ }
  }
  let raw;
  try { raw = sessionStorage.getItem(key); } catch { /* In-memory only. */ }
  if (raw !== null && raw !== undefined || memory.draft) {
    try {
      const saved = memory.draft ?? (persistent ? JSON.parse(raw) : null);
      if (allowed && saved?.identity === identity && typeof saved.text === "string" &&
          typeof saved.other === "string" && typeof saved.closing === "boolean" && Array.isArray(saved.to) &&
          saved.to.every(id => action.recipients.includes(id))) value = saved;
      else discard();
    } catch { discard(); }
  }
  // The response may arrive after navigation. A newer turn can already own this key.
  function accepted() {
    if (!allowed) return;
    if (memory.draft?.identity === identity) memory.draft = undefined;
    try {
      const saved = JSON.parse(sessionStorage.getItem(key));
      if (saved?.identity === identity) sessionStorage.removeItem(key);
    } catch { /* Nothing readable to restore. */ }
  }
  return {value, discard, accepted, save(fields) {
    if (!allowed) return;
    if (!fields.text && !fields.other && !fields.to.length && (!fields.closing || !action.remaining)) return discard();
    memory.draft = {...fields,identity};
    if (!persistent) return;
    try { sessionStorage.setItem(key, JSON.stringify(memory.draft)); } catch {
      try { sessionStorage.removeItem(key); } catch { /* Storage may be blocked. */ }
    }
  }};
}

export function composer(data, request, a, draft, action, seats) {
  const solo = a.kind === "consult";
  const targets = new Set(solo ? a.recipients : draft.value?.to);
  const field = h("textarea", {rows:3, value:draft.value?.text || "", oninput:paint});
  const to = h("div", {class:"row"});
  const suggestions = h("div", {class:"row"});
  const final = a.authority === "decide" ? "Decision" : "Final answer";
  let closing = !a.remaining || draft.value?.closing === true;
  let other = draft.value?.other || "";
  const switchMode = h("button", {type:"button", hidden:!a.remaining, onclick:() => {
    [field.value, other] = [other, field.value];
    closing = !closing;
    paint();
    field.focus();
  }});
  const send = action("", "/resume", () => {
    if (!valid()) return null;
    const value = closing ? {final:field.value} : {question:field.value,to:[...targets]};
    return {role:request.role, request_id:request.id, reply:JSON.stringify(value)};
  }, data.can_approve);
  send.classList.add("primary");
  send.addEventListener("revalidate", () => {send.disabled = !valid();});
  const discard = h("button", {onclick:() => {
    field.value = other = ""; if (!solo) targets.clear(); closing = !a.remaining;
    draft.discard(); paint(); field.focus();
  }}, "Discard");
  const prefix = () => solo || closing ? undefined : field.value.match(/^@([^\s]*)$/)?.[1];
  function valid() {
    return data.can_approve && !request.obsolete && !request.blocked && field.value.trim() &&
      (closing || (targets.size && prefix() === undefined));
  }
  function toggle(id, index) {
    if (targets.has(id)) targets.delete(id);
    else {
      targets.add(id);
      if (prefix() !== undefined) field.value = "";
    }
    paint();
    if (Number.isInteger(index)) to.querySelectorAll("button")[index].focus();
    else field.focus();
  }
  function paint() {
    const query = prefix();
    to.hidden = closing; suggestions.hidden = closing || solo;
    if (solo) to.replaceChildren(h("strong", {}, "Consult " + (a.recipients[0] || "")));
    else to.replaceChildren(h("strong", {}, "To"), ...a.recipients.map((id,index) =>
      h("button", {type:"button", class:"recipient tone-" + seats.tone(id), "aria-pressed":String(targets.has(id)), onclick:() => toggle(id,index)},
        "@" + id, targets.has(id) ? " ×" : " +")));
    const matches = typeof query === "string" ? a.recipients.filter(id => !targets.has(id) && id.startsWith(query)) : [];
    suggestions.replaceChildren(...(matches.length ? matches.map(id => h("button", {onclick:() => toggle(id)}, "Add @" + id)) :
      [h("span", {class:"hint"}, typeof query === "string" ? "Choose an available recipient." : "Only selected people answer. Mentions in text don’t invite anyone.")]));
    field.onkeydown = e => {
      if (e.key === "Enter" && !e.isComposing && typeof query === "string") {
        e.preventDefault(); if (matches.length === 1) toggle(matches[0]);
      } else if (e.key === "Enter" && (e.ctrlKey || e.metaKey) && !e.isComposing) {
        e.preventDefault(); send.click(); // A disabled button ignores this.
      }
    };
    field.setAttribute("aria-label", closing ? final : "Question");
    field.setAttribute("aria-keyshortcuts", "Control+Enter Meta+Enter");
    field.placeholder = closing ? "Write your " + final.toLowerCase() + "…" : solo ? "Ask a question…" : "Ask a question, or type @ to choose someone…";
    switchMode.textContent = closing ? "Back to question" : solo ? "Close consultation" : "Close panel";
    send.textContent = closing ? "Approve " + final.toLowerCase() : "Approve and ask";
    send.disabled = !valid();
    draft.save({text:field.value,other,to:[...targets],closing});
  }
  paint();
  return h("section", {class:"stack"},
    a.history.length ? h("div", {class:"card"}, conversation(a.history, request.role, false, seats)) : null,
    h("div", {class:"card stack compose"},
      h("div", {class:"row spread"}, h("h2", {}, a.remaining ? "Your turn" : "Time to close"),
        h("span", {class:"hint"}, countOf(a.remaining, "question") + " left · " +
          (solo ? "Only the selected expert answers" : a.visibility === "shared" ? "Shared with the panel on later turns" : "Directed replies visible to you and their author"))),
      to, field, suggestions,
      h("div", {class:"row spread"}, discard, h("div", {class:"row"},
        h("span", {class:"hint keys"}, h("kbd", {}, "Ctrl"), " or ", h("kbd", {}, "⌘"), " + ", h("kbd", {}, "Enter")), switchMode, send))));
}
