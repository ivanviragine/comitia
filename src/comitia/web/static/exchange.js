import {faces} from "./faces.js";
import {h, countOf, modelText} from "./ui.js";
import {conversation} from "./panel.js";

/**
 * Who is speaking: the position they argue, or else the model behind them. During a private
 * turn the roster is withheld, so `ids` names the people, the lead first.
 */
export function seatsOf(data, ids = []) {
  const roster = data.roster?.length ? data.roster : ids.map(id => ({id, icon: data.icons?.[id], tool: data.tools?.[id]}));
  const spec = data.plan?.spec?.participants || {};
  return {
    ...faces(roster.map(s => ({...s, icon: spec[s.id]?.icon ?? s.icon})), data.plan?.lead ?? ids[0]),
    about: id => {
      const seat = roster.find(s => s.id === id);
      return spec[id]?.stance || seat?.tool && modelText(seat);
    },
  };
}

function heading(row, format) {
  if (row?.id === "closing-lead") return "Lead’s conclusion";
  const round = row?.id?.match?.(/^round-(\d+)-/)?.[1];
  if (!round) return "";
  return format === "debate" ? ["Opening","Rebuttal","Closing"][Number(round)-1] : "Round " + round;
}

export function transcript(turns, data, live = false) {
  const seats = seatsOf(data);
  if (!["debate","discussion"].includes(data.format)) return conversation(turns, data.plan?.lead, live, seats);
  const groups = new Map();
  for (const row of turns) {
    const title = heading(row, data.format) || "Other contributions";
    if (!groups.has(title)) groups.set(title, []);
    groups.get(title).push(row);
  }
  const rounds = [...groups].map(([title,rows]) => h("details", {class:"round", "data-group":title, "data-section":"round-" + title, open:true},
    h("summary", {}, h("h3", {}, title), h("span", {class:"hint"}, countOf(rows.length, "turn"))),
    conversation(rows,data.plan?.lead,live,seats)));
  return h("div", {class:"stack"},
    h("p", {class:"hint"}, data.plan?.visibility === "shared"
      ? "Speakers see earlier rounds. Replies within a round are independent."
      : "Private exchange · speakers did not see peers’ replies."),
    !live && rounds.length > 1 ? roundLinks(rounds) : null,
    rounds);
}

/** A long record is easier to read one round at a time. */
function roundLinks(rounds) {
  const all = h("button", {type:"button", class:"ghost tiny", onclick:() => {
    const open = rounds.every(round => !round.open);
    for (const round of rounds) round.open = open;
  }});
  const label = () => { all.textContent = rounds.some(round => round.open) ? "Collapse all" : "Expand all"; };
  for (const round of rounds) round.addEventListener("toggle", label);
  label();
  return h("nav", {class:"row round-links", "aria-label":"Rounds"},
    rounds.map(round => h("button", {type:"button", class:"tiny", onclick:() => {
      round.open = true;
      round.scrollIntoView({block:"start"});
      round.querySelector("summary").focus({preventScroll:true});
    }}, round.dataset.group)), all);
}

// The service supplies an ordered snapshot. Reuse only unchanged committed nodes.
export function updateLive(stage, data) {
  const host = stage.querySelector(".live-turns");
  if (!host) return;
  if (!data.turns?.length) { host.replaceChildren(); return; }
  const next = transcript(data.turns,data,true);
  // Parallel dispatches can fill an earlier slot after a later reply is selected.
  const key = node => node.dataset.turn || node.dataset.group;
  function patch(parent, fresh) {
    const children = [...fresh.children];
    const remaining = new Set(children.map(key).filter(Boolean));
    for (const [i, node] of children.entries()) {
      remaining.delete(key(node));
      const old = parent.children[i];
      // A round that the reader closed stays closed.
      if (old?.tagName === "DETAILS" && node.tagName === "DETAILS") node.open = old.open;
      if (old?.isEqualNode(node)) continue;
      if (!old) parent.append(node);
      else if (remaining.has(key(old))) parent.insertBefore(node, old);
      else if (old.matches(".stack, .conversation, [data-group]") && old.cloneNode(false).isEqualNode(node.cloneNode(false))) {
        patch(old,node);
      } else old.replaceWith(node);
    }
    while (parent.children.length > children.length) parent.lastElementChild.remove();
  }
  const current = host.firstElementChild;
  if (!current) host.append(next);
  else patch(current,next);
}

export function responseForm(data, request, action) {
  const info = request.turn_action;
  const supported = info?.version === 1 && info.request_id === request.id && info.role === request.role
    && info.run === data.run;
  const reply = value => ({request_id:request.id, role:request.role, reply:value});
  if (supported && info.kind === "revision" && data.format === "critique" && typeof info.base === "string" && typeof info.text === "string")
    return revise(data,info,action,reply);
  if (supported && info.kind === "estimate" && data.format === "delphi" && Number.isFinite(info.maximum))
    return estimate(data,info,action,reply);
  const text = supported && (info.kind === "text" ||
    info.kind === "closing" && ["decide","moderate"].includes(info.authority));
  const name = !text ? "Reply" : info.kind === "closing"
    ? info.authority === "decide" ? "Decision" : "Final answer" : "Contribution";
  const field = h("textarea", {rows:5, "aria-label":name,placeholder:text ? name : "Reply in the requested format"});
  const send = action("Approve reply and resume","/resume",() =>
    field.value.trim() ? reply(field.value) : null,data.can_approve);
  const validate = () => {send.disabled = !data.can_approve || !field.value.trim();};
  field.oninput = validate;
  send.addEventListener("revalidate",validate);
  validate();
  send.classList.add("primary");
  return h("section", {class:"card stack compose"},
    text ? h("h2", {}, [name,info.round && "Round " + info.round,request.phase,info.base,info.stance].filter(Boolean).join(" · ")) : null,
    field,h("div", {class:"row end"}, send));
}

function revise(data, info, action, reply) {
  const text = h("textarea",{rows:9,"aria-label":"Full draft",value:info.text});
  const reason = h("textarea",{rows:2,"aria-label":"Revision reason",placeholder:"What changed and why?"});
  const stop = h("input",{type:"checkbox"});
  const send = action("Approve revision","/resume",() => text.value.trim() && reason.value.trim()
    ? reply(JSON.stringify({base:info.base,text:text.value,reason:reason.value,stop:stop.checked})) : null,data.can_approve);
  const check = () => { send.disabled = !data.can_approve || !text.value.trim() || !reason.value.trim(); };
  check();
  send.addEventListener("revalidate",check);
  send.classList.add("primary");
  return h("section",{class:"card stack compose",oninput:check},h("h2",{},"Revise ",info.base),
    text, reason, h("div",{class:"row spread"},h("label",{class:"check"},stop," Stop after submitting this version"), send));
}

function estimate(data,info,action,reply) {
  const number = h("input",{type:"number",step:"any",autocomplete:"off","aria-label":"Private estimate"});
  const valid = () => Number.isFinite(number.valueAsNumber) && Math.abs(number.valueAsNumber) <= info.maximum;
  const send = action("Approve estimate","/resume",() => valid() ? reply(JSON.stringify(number.valueAsNumber)) : null,data.can_approve);
  send.disabled = true;
  number.oninput = () => { send.disabled = !data.can_approve || !valid(); };
  send.addEventListener("revalidate",number.oninput);
  send.classList.add("primary");
  return h("section",{class:"card stack compose"}, h("h2",{},"Private estimate · Round ",info.round),
    h("p",{class:"hint"},"Enter a finite number with magnitude at most ",info.maximum,". Small groups may reveal individual estimates."),
    h("div",{class:"row"},number,send));
}
