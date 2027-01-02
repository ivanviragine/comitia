import {announce, notifyButton} from "./attention.js";
import {draft as savedDraft} from "./drafts.js";
import {findingMarkdown, outputBody, resultText} from "./results.js";
import {responseForm, seatsOf, updateLive} from "./exchange.js";
import {api} from "./api.js";
import {
  h, ask, offline, copyButton, countOf, elapsed, materialLabel, modelText, page, sentence, statusTag, toast, when,
} from "./ui.js";
import {chairAction, composer, draftFor, pretty} from "./panel.js";
import {requestView} from "./request.js";
import {hasMarkdown, prose} from "./text.js";

const ACTIVE = ["starting", "running"];
const PHASES = {
  claims:"finding issues", dispatch:"leading", reply:"answering", response:"answering", synthesis:"writing", verdict:"deciding",
};

/** Why a call failed, in place of the code the record keeps. */
const FAILURES = {
  action_denied:"an action was denied", cancelled:"cancelled", failed:"the session failed", invalid_output:"unreadable answer",
  model_unavailable:"model unavailable", not_signed_in:"not signed in", rate_limited:"usage limit reached",
  timed_out:"timed out", uncertain:"no confirmed result", untrusted_folder:"folder not trusted", workspace:"no workspace",
};

/** The goal is how people remember a run. A private turn has neither goal nor material. */
function nameOf(data) {
  const line = (data.goal || "").trim().split("\n")[0].trim();
  if (line) return line.length <= 140 ? line : line.slice(0,139).trimEnd() + "…";
  const files = (data.plan?.material || []).map(file => materialLabel(file.path));
  return files.length ? files.slice(0,2).join(", ") + (files.length > 2 ? ` and ${files.length - 2} more` : "") : data.recipe;
}

/** What a participant is doing, in words that stay true after the run stops. */
function seatState(seat, active) {
  const time = seat.seconds == null ? "" : " · " + elapsed(seat.seconds);
  if (seat.state === "committed") return ["Done" + time, "done"];
  if (seat.state === "started") return active
    ? [sentence(PHASES[seat.phase] || seat.phase || "working") + time, "working"] : ["Not confirmed" + time, "failed"];
  if (seat.state === "failed") return ["Failed" + (seat.failure_code ? " · " + (FAILURES[seat.failure_code] || seat.failure_code.replaceAll("_"," ")) : "") + time, "failed"];
  if (seat.state === "waiting") return [active ? "Waiting" : "No turn yet", "idle"];
  return [sentence(String(seat.state)) + time, "idle"];
}

/** One line per participant: who they are, what they use and how far they got. */
function people(data) {
  const {face} = seatsOf(data);
  const active = ACTIVE.includes(data.status);
  const complete = ["done", "partial"].includes(data.status);
  const spec = data.plan?.spec?.participants || {};
  // With one agent, its usage is the run's total, which has its own section.
  const split = Object.values(data.sessions?.by_role || {}).filter(one => one.count !== 0).length > 1;
  return (data.roster || []).map(member => {
    const seat = (data.seats || []).find(s => s.participant === member.id);
    const [state, mark] = seat ? seatState(seat, active) : ["", "idle"];
    const usage = split && data.sessions.by_role[member.id]?.description;
    return h("div", {class:"person"},
      face(member.id),
      h("div", {}, h("p", {}, h("strong", {}, member.id),
          member.role === "lead" ? h("span", {class:"tag plain"}, "lead") : null),
        h("p", {class:"hint"}, modelText(member)),
        spec[member.id]?.stance ? h("p", {class:"small"}, spec[member.id].stance) : null,
        complete && mark === "done" && usage ? h("p", {class:"hint"}, usage)
          : state ? h("p", {class:"seat-state " + mark}, state) : null));
  });
}

/** Finds a control again after the page is drawn from newer data. */
const controlKey = node => [node.closest("[data-finding]")?.dataset.finding, node.tagName,
  node.getAttribute("aria-label") || node.textContent].join("|");

export function mountRun(id, stage, refreshRecent, navigate, project, named, talk) {
  let revision = 0, failures = 0, missed = 0, timer, disposed = false, posting = 0, ahead = null, rendered = null;
  const ui = {filters:new Map(),details:matchMedia("(min-width: 1100px)").matches};
  let previous;
  function remember() {
    if (!rendered) return;
    const fields = rendered.recover && [...stage.querySelectorAll("textarea, .compose input[type=checkbox]")]
      .map(field => ({label:field.getAttribute("aria-label"),value:field.value,checked:field.checked}));
    const active = document.activeElement;
    const focus = stage.contains(active) && active.matches("textarea, input, button") ?
      {key:controlKey(active),start:active.selectionStart,end:active.selectionEnd} : null;
    previous = {focus,audience:rendered.audience, scroll:stage.scrollTop, fields,
      sections:Object.fromEntries([...stage.querySelectorAll("details[data-section]")].map(d => [d.dataset.section,d.open]))};
  }
  function restore(token) {
    const saved = previous;
    previous = null;
    if (!saved || saved.audience !== token.audience) return false;
    for (const node of stage.querySelectorAll("details[data-section]")) {
      if (Object.hasOwn(saved.sections,node.dataset.section)) node.open = saved.sections[node.dataset.section];
    }
    if (token.recover && saved.fields) {
      stage.querySelectorAll("textarea, .compose input[type=checkbox]").forEach((field,index) => {
        const old = saved.fields[index];
        if (!old || old.label !== field.getAttribute("aria-label")) return;
        field.value = old.value;
        if (field.type === "checkbox") field.checked = old.checked;
        field.dispatchEvent(new Event("input",{bubbles:true}));
      });
    }
    if (saved.focus && document.activeElement === document.body) {
      const field = [...stage.querySelectorAll("textarea, input, button")].find(n => controlKey(n) === saved.focus.key);
      field?.focus({preventScroll:true});
      if (field && Number.isInteger(saved.focus.start)) field.setSelectionRange(saved.focus.start, saved.focus.end);
    }
    stage.scrollTop = saved.scroll;
    return true;
  }
  // After one finding is settled, open the next one that still needs a decision.
  function advance(data) {
    const back = ui.reopened && stage.querySelector(`[data-finding="${ui.reopened}"]`);
    ui.reopened = null;
    if (back) {
      back.open = true;
      back.querySelector("summary").focus({preventScroll:true});
      back.scrollIntoView({block:"nearest"});
    }
    const id = ui.settled;
    ui.settled = null;
    const item = id && data.report.findings.find(f => f.id === id);
    if (!item || item.status === "open") return;
    const rows = [...stage.querySelectorAll(".finding")];
    const settled = rows.find(row => row.dataset.finding === id);
    const open = rows.filter(row => row.classList.contains("open") && !row.hidden);
    const at = rows.indexOf(settled);
    const next = open.find(row => rows.indexOf(row) > at) || open[0];
    if (settled) settled.open = false;
    if (!next) return;
    next.open = true;
    next.querySelector("summary").focus({preventScroll:true});
    next.scrollIntoView({block:"nearest"});
  }
  function clear(recent = true) {
    remember();
    rendered = null;
    stage.replaceChildren();
    if (recent) refreshRecent(true);
  }
  async function mutate(path, payload, accepted) {
    // Findings are often settled in a row, so each decision waits for the one before it.
    // Anywhere else a second submission belongs to a request that is already answered.
    if (disposed || (posting && !rendered?.owner)) return;
    posting += 1;
    const before = ahead;
    let next;
    ahead = new Promise(done => { next = done; });
    ++revision;
    clearTimeout(timer);
    // A reply can hand the run to someone else, so that view goes away at once.
    // The owner's page has nobody to hand over to and stays until the new one is ready.
    const keep = rendered?.owner;
    if (!keep) {
      clear();
      stage.append(h("p", {role:"status"}, "Updating run…"));
    }
    try {
      await before;
      await api("POST", "/api/runs/" + id + path, payload);
      accepted?.();
    } catch (error) {
      ui.settled = ui.reopened = null;
      toast(disposed ? "Update unconfirmed for run " + id + ". Check before trying again."
        : error.message + (keep ? "" : " Checking the current request…"));
    } finally {
      posting -= 1;
      next();
      if (!posting) await load();
    }
  }
  /** Take back a close or a dismissal, even from another page. */
  const undo = finding => ({label:"Undo", run:async () => {
    const path = "/findings/" + finding + "/reopen";
    if (!disposed) {
      ui.reopened = finding;
      return mutate(path, {});
    }
    try {
      await api("POST", "/api/runs/" + id + path, {});
      toast(`${finding} in run ${id} is open again.`);
    } catch (error) { toast(error.message); }
  }});
  async function load(manual = false, poll = false) {
    if (disposed || posting) return;
    clearTimeout(timer);
    const ticket = ++revision;
    try {
      const data = await api("GET", "/api/runs/" + id + (poll ? "?poll=1" : ""));
      if (disposed || ticket !== revision) return;
      failures = missed = 0;
      stage.querySelector(":scope > .offline")?.remove();
      named(data.turn_state === "owner" && data.goal !== null ? nameOf(data) : "Run " + data.run);
      if (ACTIVE.includes(rendered?.status) && !ACTIVE.includes(data.status)) {
        announce("Run " + data.run + (data.status === "waiting" ? " needs a reply." : " ended · " + data.status + "."));
      }
      const draft = draftFor(project,data,ui);
      const obsolete = data.pending?.obsolete || data.pending?.blocked;
      const key = JSON.stringify([{...data, seats:undefined, turns:undefined},obsolete]);
      if (rendered?.key === key && !(manual instanceof Event && data.turn_state === "owner" && data.actions.includes("export"))) {
        stage.querySelector(".progress")?.replaceChildren(...people(data));
        const card = stage.querySelector(".progress-card");
        if (card) card.hidden = !!data.pending || !data.seats?.length;
        if (data.turn_state !== "owner" && manual) refreshRecent(true);
      } else {
        const old = rendered;
        const token = {key, status:data.status, owner:data.turn_state === "owner", anonymous:data.format === "delphi",
          audience:JSON.stringify([data.turn_state,data.pending?.id,data.pending?.role,data.pending?.obsolete,data.pending?.turn_action?.kind]),
          recover:data.turn_state === "actionable" && data.can_approve && !obsolete && data.format !== "delphi" &&
            !chairAction(data.pending, data.run)};
        const current = () => !disposed && rendered === token;
        clear(!old || old.audience !== token.audience || old.status !== token.status);
        rendered = token;
        stage.append(runPage(data, ui, load, current, navigate, mutate, draft, obsolete, undo, talk));
        // On a phone, focus would scroll past the goal and open the keyboard over it.
        if (!restore(token) && data.pending && matchMedia("(min-width: 821px)").matches) stage.querySelector(".compose textarea, .compose input[type=number]")?.focus();
        advance(data);
      }
      const feed = JSON.stringify(data.turns);
      if (feed !== rendered.feed) {
        updateLive(stage,data);
        rendered.feed = feed;
      }
      if (["starting","running","waiting"].includes(data.status) || ["actionable","queued"].includes(data.turn_state)) {
        timer = setTimeout(() => load(false, true), 1800);
      }
    } catch (error) {
      if (disposed || ticket !== revision) return;
      // No answer says nothing new about the run. Keep what this person already sees and
      // may be typing into. A private estimate is the exception: it never stays unattended.
      if (error.offline && rendered && !rendered.anonymous) {
        offline(stage, error.message, () => load());
        timer = setTimeout(() => load(false, true), Math.min(2000 * ++missed, 15_000));
        return;
      }
      clear();
      // Discard the old view on a handoff. Retry reads only, never a submission.
      if ((error.status === 409 || error.offline) && ++failures <= 3) {
        stage.append(h("p",{role:"status"},"Refreshing run…"));
        timer = setTimeout(load,400 * failures);
        return;
      }
      failures = 0;
      stage.append(h("p", {class:"error", role:"alert"}, error.message));
      if (error.status !== 410) stage.append(h("button", {onclick:load}, "Retry"));
    }
  }
  load();
  return () => { disposed = true; clearTimeout(timer); };
}

function runPage(data, ui, reload, current, navigate, mutate, draft, obsolete, undo, talk) {
  const base = "/api/runs/" + data.run;
  const complete = ["partial", "done"].includes(data.status);
  function action(label, path, body, enabled = true, accepted = null) {
    return h("button", { type: "button", disabled: !enabled, onclick: async event => {
      const button = event.currentTarget;
      const form = button.closest(".compose");
      if (form?.inert) return;
      if (form) form.inert = true;
      button.disabled = true;
      try {
        const payload = body();
        if (payload !== null && current()) {
          if (path === "/resume") {
            const choice = payload.uncertain ? "?uncertain=" + encodeURIComponent(payload.uncertain) : "";
            const preview = await api("GET", base + path + choice);
            if (!current()) return;
            if (preview.pending?.id !== data.pending?.id || preview.pending?.role !== data.pending?.role || preview.turn_state !== data.turn_state) {
              await reload();
              return;
            }
            const changes = preview.version_changes;
            const work = preview.resume_work;
            if (!preview.confirm_resume && changes.length) toast(changes.join(" "));
            const summary = [...changes];
            if (work) {
              const words = preview.resume_words;
              const list = items => items.join(", ") || "none";
              if (work.anonymous) {
                summary.push("Delphi progress stays private. Original session limit: " + work.max_sessions + ".");
              } else summary.push("Keeps: " + list(words.kept), "May run: " + list(words.todo),
                "Stays missing: " + list(words.missing), "At most " + work.max_sessions + " more provider sessions.");
              if (payload.uncertain === "retry") summary.push("Retrying may duplicate earlier work.");
              if (payload.uncertain === "skip") summary.push("Skipped calls will stay missing.");
              payload.resume_work = work;
            }
            if (preview.confirm_resume && !await ask("Approve and resume?",
              {body:summary.map(line => h("p", {}, line)), yes:"Approve and resume"})) return;
          }
          if (current()) await mutate(path, payload, accepted || (payload.request_id ? draft.accepted : null));
        }
      } catch (error) {
        if (current()) {
          toast(error.message);
          if (path === "/resume") await reload(true);
        }
      } finally {
        if (form) form.inert = false;
        if (button.isConnected) {
          button.disabled = !enabled;
          button.dispatchEvent(new Event("revalidate"));
        }
      }
    } }, label);
  }
  const pending = data.pending, chair = chairAction(pending, data.run);
  const resumable = data.actions.includes("resume");
  const seats = chair ? seatsOf(data, [pending.role, ...(chair.members || chair.recipients)]) : null;
  const controls = data.recovery ? h("section", {class:"card stack"},
    h("h2", {}, "Choose how to recover"),
    h("p", {}, data.recovery),
    h("div", {class:"row"},
      data.actions.includes("retry_uncertain")
        ? action("Approve retry within budget", "/resume", () => ({uncertain: "retry"}), data.can_approve)
        : null,
      action("Approve skipping uncertain calls", "/resume", () => ({uncertain: "skip"}), data.can_approve)))
    : pending && resumable ? h("section", {class:"stack"},
      pending.notice ? h("p", {class:"notice",role:"alert"}, pending.notice) : null,
      requestView(data, {chair}),
      obsolete ? h("div", {}, action("Continue without a reply", "/resume", () => ({}), data.can_approve))
        : chair ? composer(data,pending,chair,draft,action,seats)
        : responseForm(data,pending,action))
    : resumable && data.turn_state !== "actionable" ? h("section", {class:"card row spread"},
      h("p", {}, "Resuming keeps every finished turn."),
      action("Resume", "/resume", () => ({}), data.can_approve)) : null;
  controls?.querySelector(".card.row > button")?.classList.add("primary");
  function inspect(label, url, render) {
    const body = h("div", {class:"stack"});
    let loaded = false;
    return h("details", {class:"fold", "data-section":url, ontoggle: async event => {
      if (loaded || !event.currentTarget.open) return;
      loaded = true;
      body.textContent = "Loading…";
      try {
        const result = await api("GET", url);
        if (current() && body.isConnected) body.replaceChildren(render(result));
      } catch (error) {
        if (!current() || !body.isConnected) return;
        body.textContent = error.message;
        loaded = false;
      }
    }}, h("summary", {}, label), body);
  }

  const {face} = seatsOf(data);
  function finding(item, open) {
    const path = "/findings/" + item.id;
    // Settling another finding, or leaving the page, never costs a half-written note.
    const unsaved = savedDraft("note", data.run, item.id);
    const words = h("input", {placeholder:"Note or reason", "aria-label":"Note or reason for " + item.id, value:unsaved.read() || "",
      oninput:() => words.value ? unsaved.save(words.value) : unsaved.clear(),
      onkeydown:event => { if (event.key === "Enter" && !event.isComposing) note.click(); }});
    // Words typed while the last ones are on their way are a new note.
    let sent = null;
    const delivered = () => { if (unsaved.read() === sent) unsaved.clear(); };
    const note = action("Add note", path + "/note", () => {
      if (words.value.trim()) return {text:sent = words.value};
      toast("Write the note first.");
      words.focus();
      return null;
    }, complete, delivered);
    const settle = (label, verb, title, past) => {
      const button = action(label, path + verb, () => {
        ui.settled = item.id;
        return {note:sent = words.value};
      }, complete && data.can_approve, () => {
        delivered();
        toast(item.id + past, undo(item.id));
      });
      button.title = title;
      return button;
    };
    const reopen = action("Reopen", path + "/reopen", () => {
      ui.reopened = item.id;
      return {};
    }, complete && data.can_approve);
    reopen.title = "Take back your decision";
    const remark = (label, text) => h("p", {class:"remark"}, h("strong", {}, label), text ? [" · ", text] : null);
    return h("details", {class:`finding ${item.status} ${item.severity}`, "data-section":"finding-" + item.id, "data-finding":item.id, open:open || !!unsaved.read()},
      h("summary", {},
        h("span", {class:"title"}, h("span", {class:"fid"}, item.id), item.provisional ? " · Provisional" : "", " · ", item.title),
        h("span", {class:"facts"},
          h("span", {class:"tag " + item.severity}, sentence(item.severity)),
          item.status === "open" ? null : h("span", {class:"tag " + item.status}, sentence(item.status)),
          item.raised_by.map(id => h("span", {class:"by"}, face(id), id)))),
      h("div", {class:"body stack"},
        item.closure ? remark("Closed by author", item.closure.text) : null,
        item.dismissal ? remark("Dismissed", item.dismissal.note) : null,
        item.detail ? prose(item.detail) : null,
        (item.quotes || []).map(quote => h("blockquote", {class:"quote"}, quote)),
        item.evidence ? h("div", {}, remark(item.evidence.kind === "deletion" ? "Removed from the material" : "Evidence"),
          h("blockquote", {class:"quote"}, item.evidence.text)) : null,
        (item.objections || []).map(o => remark("Objection from " + o.participant, o.text)),
        (item.remarks || []).map(text => h("p", {class:"remark"}, text)),
        (item.notes || []).map(n => h("p", {class:"remark"}, h("strong", {}, "Note"), " · ", n.text, " ", h("span", {class:"hint"}, when(n.at)))),
        item.history?.length > 1 ? h("p", {class:"hint"}, item.history.map(entry => `Run ${entry.run} · ${entry.status}`).join("  →  ")) : null,
        complete ? h("div", {class:"row annotate"}, words, note, item.status === "open" ? [
          settle("Close", "/close", "You fixed it or it no longer applies", " closed."),
          settle("Dismiss", "/dismiss", "It is not a problem. Later runs keep it dismissed", " dismissed. Later runs keep it dismissed.")]
          : item.dismissal || item.closure ? reopen : null) : null,
        h("div", {class:"row sources"},
          copyButton(() => findingMarkdown(item, data.run), "Copy finding", "Copy finding " + item.id)),
        item.turns.map(ref => inspect(
          `Full answer from ${ref.participant}${ref.run === data.run ? "" : " in run " + ref.run}`,
          `/api/runs/${data.run}/turns/${encodeURIComponent(ref.turn)}?source=${ref.run}`,
          turn => h("pre", {class:"material"}, turn.role === ref.participant ? pretty(turn.value) : "Turn unavailable"))),
        h("details", {class:"fold", "data-section":"evidence-" + item.id}, h("summary", {}, "Full record"), h("pre", {class:"material"}, pretty(item)))));
  }

  const state = data.recovery ? "Some calls have an unknown outcome"
    : data.turn_state === "queued" ? resumable ? "Reply queued · " + data.status + " · Resume to continue" : "Reply queued · waiting for the worker"
    : pending ? obsolete ? "Request obsolete" : data.format === "delphi" ? "Private request" : "Waiting for " + pending.role
    : data.turn_state === "restricted" ? "Run unavailable · refresh to check again"
    : ACTIVE.includes(data.status) ? "This page follows the run. You can leave and come back." : null;

  const titles = (data.plan?.material || []).map(file => materialLabel(file.path));
  const title = nameOf(data);
  const whole = data.goal?.trim() === title;
  const about = [data.goal && titles.length ? titles.join(", ") : null,
    data.prior != null ? h("span", {}, "Checks ", h("a", {href:"#/run/" + data.prior}, "run " + data.prior), " again") : null,
    data.source ? h("span", {}, "Reuses the exchange of ", h("a", {href:"#/run/" + data.source}, "run " + data.source)) : null].filter(Boolean);
  const heading = h("header", {class:"head"},
    h("div", {},
      h("p", {class:"eyebrow"}, "Run " + data.run, title === data.recipe ? null : " · " + data.recipe),
      h("h1", {}, title),
      about.length ? h("p", {class:"sub about"}, about) : null),
    h("div", {class:"actions"}, statusTag(data.status),
      h("button", {class:"ghost", onclick: reload}, "Refresh"),
      data.chat ? h("a", {class:"button", href:"#/chat/" + data.run}, "Open chat")
        : complete && data.turn_state === "owner" && data.format !== "delphi" && data.can_approve
          ? h("button", {title:"Ask agents about this result in a new chat.", onclick: () => talk({about:data.run})}, "Chat about it") : null,
      data.actions.includes("reuse") ? h("button", {title:"Produce new outputs from the saved turns. No participant is called again.",
        onclick: () => navigate({exchange:data.run})}, "Reuse this exchange") : null,
      data.repeat ? h("button", {onclick: () => navigate(data.repeat)}, data.repeat.prior ? "Check again" : "Run it again") : null,
      !data.recovery && !pending && !(resumable && data.turn_state !== "actionable") && data.actions.includes("stop")
        ? Object.assign(action("Stop", "/stop", () => ({})), {className:"danger"}) : null));

  const progress = h("section", {class:"progress-card stack" + (complete ? "" : " card"),hidden:!!pending || !data.seats?.length},
    h("div", {class:"row spread"}, h("h2", {}, complete ? "Participants" : "Progress"), complete ? null : notifyButton()),
    h("div", {class:"progress"}, people(data)));
  const tokens = (data.sessions?.token_lines || []).filter(line => line.split(" unavailable").length < 5);
  const details = [
    chair ? h("section", {class:"stack"},
      h("h2", {}, chair.kind === "consult" ? "Your consultation" : "Your panel"),
      h("p", {}, chair.authority === "decide" ? "You make the decision" : "You moderate the discussion"),
      (chair.members || chair.recipients).map(id => h("div", {class:"person"}, seats.face(id), h("strong", {}, id)))) : null,
    complete && data.seats?.length ? progress : null,
    data.sessions ? h("section", {class:"stack"},
      h("h2", {}, "Usage"), h("p", {class:"small"}, data.sessions.description),
      tokens.length ? tokens.map(line => h("p", {class:"hint"}, line)) : h("p", {class:"hint"}, "The tools reported no token counts.")) : null,
    data.plan?.material?.length ? inspect("Captured material", base + "/material",
      result => h("div", {class:"stack"}, result.files.map(file =>
        h("section", {}, h("strong", {}, file.name), h("pre", {class:"material"}, file.text))))) : null,
    data.plan ? h("details", {class:"fold", "data-section":"plan"}, h("summary", {}, "Approved plan"), h("pre", {class:"material"}, pretty(data.plan))) : null,
  ].filter(Boolean);
  const inspector = details.length ? h("details", {class:"inspector card stack",open:ui.details,ontoggle:e => {ui.details=e.target.open;}},
    h("summary", {}, "Run details"), details) : null;

  const result = ([name,out]) => {
    const primary = name === data.primary;
    if (!ui.filters.has(name)) ui.filters.set(name,{});
    const source = {lead:"by " + (data.plan?.lead || "the lead"), participants:"from each participant", exchange:"from the exchange",
      synthesizer:"by the synthesizer"}[out.source] || out.source;
    const type = out.type === "answer" ? "Nonbinding answer" : sentence(out.type);
    const text = resultText(out);
    const box = h("div", {}, outputBody(data,out,finding,ui.filters.get(name)));
    const raw = text !== null && hasMarkdown(text) ? h("button", {type:"button", class:"ghost tiny", "aria-pressed":"false", onclick:() => {
      const on = raw.getAttribute("aria-pressed") !== "true";
      raw.setAttribute("aria-pressed", String(on));
      box.replaceChildren(on ? h("pre", {class:"material"}, text) : outputBody(data,out,finding,ui.filters.get(name)));
    }}, "Source") : null;
    return h("section", {class:"card stack result" + (primary ? " outcome" : "")},
      h("header", {class:"row spread"},
        h("div", {}, primary ? h("p", {class:"eyebrow"}, "Primary result") : null, h("h2", {}, sentence(name)),
          h("p", {class:"hint"}, [type,source].join(" · "))),
        h("div", {class:"row"},
          out.status === "available" ? null : h("span", {class:"tag warn"}, sentence(out.status)),
          raw, text !== null ? copyButton(text, "Copy", "Copy " + name) : null)),
      out.diagnostic ? h("p",{class:"notice"},out.diagnostic) : null,
      box);
  };
  // A written summary of many findings is the quickest way in, so it comes before them.
  const listing = data.outputs[data.primary]?.type === "findings";
  const place = ([name,out]) => name === data.primary ? 1 : listing && out.status === "available" && resultText(out) !== null ? 0 : 2;
  const shown = Object.entries(data.outputs).filter(([,out]) => complete || ["available","partial"].includes(out.status))
    .sort((a,b) => place(a) - place(b));
  /** Findings that start further down get their counts at the top, with a way to jump to them. */
  function digest() {
    const [name] = Object.entries(data.outputs).find(([,out]) => out.type === "findings");
    const open = data.report.findings.filter(f => f.status === "open");
    const count = key => open.filter(f => f.severity === key).length;
    const jump = (text, severity, status) => h("button", {type:"button", class:"tiny", onclick:() => {
      const list = ui.filters.get(name);
      list.show(severity, status);
      list.node.scrollIntoView({block:"start"});
      list.node.querySelector(".finding:not([hidden]) > summary")?.focus({preventScroll:true});
    }}, text);
    return h("div", {class:"row digest", role:"group", "aria-label":"Findings at a glance"},
      h("strong", {}, countOf(data.report.findings.length, "finding")),
      count("blocker") ? jump(countOf(count("blocker"), "open blocker"), "blocker", "open") : null,
      count("advice") ? jump(count("advice") + " open advice", "advice", "open") : null,
      open.length < data.report.findings.length ? h("span", {class:"hint"}, data.report.findings.length - open.length + " settled") : null);
  }
  const notices = data.diagnostics.map(message => h("li", {}, message));
  const column = h("div", {class:"stack exchange"},
    state ? h("p", {class:"muted", role:"status"}, state) : null,
    data.goal && !whole ? h("details", {class:"card fold", "data-section":"goal", open:data.goal.length < 700}, h("summary", {}, "Goal"), prose(data.goal)) : null,
    // A finished run only has routine notices. Anything else explains what went wrong.
    data.status === "done"
      ? [data.reason ? h("p", {class:"notice"}, data.reason) : null, notices.length
        ? h("details", {class:"fold quiet", "data-section":"notices"}, h("summary", {}, "Notices · " + notices.length), h("ul", {class:"small"}, notices)) : null]
      : data.reason || notices.length ? h("div", {class:"notice"}, data.reason, notices.length ? h("ul", {}, notices) : null) : null,
    !data.can_approve && !complete ? h("p", {class:"notice"}, "This page is read-only.") : null,
    controls,
    complete ? null : progress,
    !complete ? h("div", {class:"live-turns","aria-live":"polite"}) : null,
    complete && data.primary && !Object.hasOwn(data.outputs,data.primary) ? h("p",{class:"notice"}, "Primary result unavailable") : null,
    complete && Array.isArray(data.report.findings) && data.report.findings.length && shown[0][1].type !== "findings" ? digest() : null,
    shown.map(result),
    data.termination ? h("p", { class: "hint" }, data.termination) : null,
    data.actions.includes("export") && Array.isArray(data.report.findings) && data.report.findings.length ? postSection(data, reload, current) : null);
  const screen = page(heading, h("div", {class:"workspace" + (inspector ? "" : " single")}, column, inspector));
  screen.classList.add("run-screen");
  return screen;
}

/** Sending the findings out: a review on the pull request this run read, or Markdown. */
function postSection(data, reload, current) {
  const open = data.report.findings.filter((f) => f.status === "open");
  const pull = Object.values(data.sources || {}).find((origin) => origin && origin.pr);
  const earlier = (data.posts || []).map((entry) =>
    h("p", { class: "small muted" }, `Posted to ${entry.where} on ${when(entry.at)}: `,
      entry.url ? h("a", { href: entry.url, target: "_blank", rel: "noreferrer" }, "open the review") : "no link returned",
      ` · ${entry.findings.length} findings, ${entry.comments} on lines · approved in ${entry.approved_via}`));
  if (!open.length) return earlier.length ? h("section", { class: "card stack" }, h("h2", {}, "Posted"), earlier) : null;

  const chosen = new Set(open.map((f) => f.id));
  const box = h("div", { class: "stack" });
  const label = pull ? `Post to PR #${pull.pr}…` : "Show as Markdown…";

  let version = 0;
  async function paint() {
    const ticket = ++version;
    const valid = () => current() && ticket === version && box.isConnected;
    box.replaceChildren(h("p", { class: "muted" }, "Preparing…"));
    let shown;
    try {
      shown = await api("POST", `/api/runs/${data.run}/post/preview`, { findings: [...chosen] });
    } catch (error) {
      if (valid()) box.replaceChildren(pick(), h("p", { class: "error" }, error.message));
      return;
    }
    if (!valid()) return;
    const send = h("button", { class: "primary", type: "button", disabled: !shown.can_approve, onclick: async () => {
      if (!valid()) return;
      send.disabled = true;
      box.querySelectorAll("input").forEach(node => {node.disabled = true;});
      try {
        const done = await api("POST", `/api/runs/${data.run}/post`, { findings: shown.findings, digest: shown.digest });
        if (!valid()) {
          toast("Review posted for run " + data.run + ". Open the run to verify delivery.");
          return;
        }
        toast(`Posted to ${done.to}`);
        reload();
      } catch (error) {
        if (!valid()) {
          toast("Check delivery for run " + data.run + " before trying again.");
          return;
        }
        const refused = error.status >= 400 && error.status < 500;
        const reset = h("button",{onclick:async () => {
          reset.disabled = true;
          await reload(true);
          if (valid()) {
            box.replaceChildren();
            start.hidden = false;
            start.focus();
          }
        }}, "Refresh findings");
        box.replaceChildren(h("p",{class:"notice",role:"alert"},error.message,
          refused ? " Check the findings before preparing another preview." : " Verify delivery on GitHub before trying again."), reset);
        reset.focus();
      }
    } }, `Post this review to PR #${shown.pr}`);
    const copy = h("button", { type: "button", onclick: async () => {
      try { await navigator.clipboard.writeText(shown.markdown); toast("Copied as Markdown"); } catch (error) { toast("Could not copy; select the text instead"); }
    } }, "Copy as Markdown");
    // h() flattens lists of nodes; replaceChildren alone would print them as text.
    box.replaceChildren(...h("div", {},
      pick(),
      shown.pr ? h("p", { class: "notice" }, "Posting to ", h("strong", {}, shown.to)) : null,
      shown.warnings.map((warning) => h("div", { class: "notice" }, warning)),
      h("div", { class: "card stack inset" },
        h("p", { class: "label" }, shown.pr ? `Review body, as it will appear on PR #${shown.pr}` : "As Markdown"),
        h("pre", { class: "material" }, shown.pr ? shown.body : shown.markdown)),
      shown.comments.map((comment) =>
        h("div", { class: "card stack inset" },
          h("p", { class: "label" }, `Comment on ${comment.path} line ${comment.line}${comment.side === "LEFT" ? " (removed line)" : ""}`),
          h("pre", { class: "material" }, comment.body))),
      h("div", { class: "row" },
        shown.pr ? send : null,
        copy,
        shown.pr
          ? h("span", { class: "hint" }, shown.can_approve
              ? "Posts a comment review under your GitHub login. It never approves or requests changes."
              : "Posting is unavailable from this page.")
          : h("span", { class: "hint" }, "Local Markdown only. Posting is unavailable.")),
    ).childNodes);
  }

  function pick() {
    return h("div", { class: "stack picks" },
      h("p", { class: "hint" }, "Findings to send:"),
      open.map((f) =>
        h("label", { class: "check" },
          h("input", { type: "checkbox", checked: chosen.has(f.id), onchange: (e) => {
            ++version;
            if (e.target.checked) chosen.add(f.id); else chosen.delete(f.id);
            if (chosen.size) paint(); else box.replaceChildren(pick(), h("p", { class: "muted" }, "Choose at least one finding."));
          } }),
          h("span", { class: "fid" }, f.id), " ", f.title)));
  }

  const start = h("button", { type: "button", onclick: () => { start.hidden = true; paint(); } }, label);
  return h("section", { class: "card stack" },
    h("div", { class: "row spread" }, h("h2", {}, pull ? "Post the findings" : "Share the findings"), start),
    earlier,
    box);
}
