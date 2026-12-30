import {outputBody} from "./results.js";
import {responseForm, updateLive} from "./exchange.js";
import {api} from "./api.js";
import {h, page, head, toast, statusTag, when} from "./ui.js";
import {chairAction, composer, draftFor, pretty} from "./panel.js";

function seatProgress(data) {
  return (data.seats || []).map(s => h("p", {}, [s.participant, s.model, s.phase, s.state,
    s.seconds == null ? null : s.seconds + "s", s.failure_code].filter(Boolean).join(" · ")));
}

export function mountRun(id, stage, refreshRecent, navigate, project) {
  let revision = 0, failures = 0, timer, disposed = false, posting = false, rendered = null;
  const ui = {filters:new Map(),details:matchMedia("(min-width: 1100px)").matches};
  let previous;
  function remember() {
    if (!rendered) return;
    const fields = rendered.recover && [...stage.querySelectorAll("textarea, .compose input[type=checkbox]")]
      .map(field => ({label:field.getAttribute("aria-label"),value:field.value,checked:field.checked}));
    const active = document.activeElement;
    const focus = stage.contains(active) && active.matches("textarea") ?
      {label:active.getAttribute("aria-label"),start:active.selectionStart,end:active.selectionEnd} : null;
    previous = {focus,audience:rendered.audience, scroll:stage.scrollTop, fields,
      open:[...stage.querySelectorAll("details[open][data-section]")].map(d => d.dataset.section)};
  }
  function restore(token) {
    const saved = previous;
    previous = null;
    if (!saved || saved.audience !== token.audience) return false;
    for (const node of stage.querySelectorAll("details[data-section]")) {
      if (saved.open.includes(node.dataset.section)) node.open = true;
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
      const field = [...stage.querySelectorAll("textarea")].find(n => n.getAttribute("aria-label") === saved.focus.label);
      if (field) {
        field.focus({preventScroll:true});
        field.setSelectionRange(saved.focus.start, saved.focus.end);
      }
    }
    stage.scrollTop = saved.scroll;
    return true;
  }
  function clear(recent = true) {
    remember();
    rendered = null;
    stage.replaceChildren();
    if (recent) refreshRecent(true);
  }
  async function mutate(path, payload, accepted) {
    if (posting || disposed) return;
    posting = true;
    ++revision;
    clearTimeout(timer);
    clear();
    stage.append(h("p", {role:"status"}, "Updating run…"));
    try {
      await api("POST", "/api/runs/" + id + path, payload);
      if (payload.request_id) accepted();
    } catch (error) {
      toast(disposed ? "Update unconfirmed for run " + id + ". Check before trying again."
        : error.message + " Checking the current request…");
    } finally {
      posting = false;
      await load();
    }
  }
  async function load(manual = false, poll = false) {
    if (disposed || posting) return;
    clearTimeout(timer);
    const ticket = ++revision;
    try {
      const data = await api("GET", "/api/runs/" + id + (poll ? "?poll=1" : ""));
      if (disposed || ticket !== revision) return;
      failures = 0;
      const draft = draftFor(project,data,ui);
      const obsolete = data.pending?.obsolete || data.pending?.blocked;
      const key = JSON.stringify([{...data, seats:undefined, turns:undefined},obsolete]);
      if (rendered?.key === key && !(manual instanceof Event && data.turn_state === "owner" && data.actions.includes("export"))) {
        stage.querySelector(".progress").replaceChildren(...seatProgress(data));
        stage.querySelector(".progress-card").hidden = !!data.pending || !data.seats?.length;
        if (data.turn_state !== "owner" && manual) refreshRecent(true);
      } else {
        const old = rendered;
        const token = {key, status:data.status,
          audience:JSON.stringify([data.turn_state,data.pending?.id,data.pending?.role,data.pending?.obsolete,data.pending?.turn_action?.kind]),
          recover:data.turn_state === "actionable" && data.can_approve && !obsolete && data.format !== "delphi" &&
            !chairAction(data.pending, data.run)};
        const current = () => !disposed && rendered === token;
        clear(!old || old.audience !== token.audience || old.status !== token.status);
        rendered = token;
        stage.append(runPage(data, ui, load, current, navigate, mutate, draft, obsolete));
        if (!restore(token) && data.pending) stage.querySelector(".compose textarea, .compose input[type=number]")?.focus();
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
      clear();
      // Discard the old view on a handoff. Retry reads only, never a submission.
      if ((error.status === 409 || error instanceof TypeError) && ++failures <= 3) {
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

function runPage(data, ui, reload, current, navigate, mutate, draft, obsolete) {
  const base = "/api/runs/" + data.run;
  const complete = ["partial", "done"].includes(data.status);
  function action(label, path, body, enabled = true) {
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
              const list = items => items.join(", ") || "none";
              if (work.anonymous) {
                summary.push("Delphi progress stays private. Original session limit: " + work.max_sessions + ".");
              } else summary.push("Keeps: " + list(work.kept), "May run: " + list(work.todo),
                "Missing: " + list(work.missing), "At most " + work.max_sessions + " more provider sessions.");
              if (payload.uncertain === "retry") summary.push("Retrying may duplicate earlier work.");
              if (payload.uncertain === "skip") summary.push("Skipped calls will stay missing.");
              payload.resume_work = work;
            }
            if (preview.confirm_resume && !confirm(summary.join("\n") + "\nApprove and resume?")) return;
          }
          if (current()) await mutate(path, payload, draft.accepted);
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
  const controls = data.recovery ? h("section", {class:"card stack"},
    h("p", {class:"notice"}, data.recovery),
    data.actions.includes("retry_uncertain")
      ? action("Approve retry within budget", "/resume", () => ({uncertain: "retry"}), data.can_approve)
      : null,
    action("Approve skipping uncertain calls", "/resume", () => ({uncertain: "skip"}), data.can_approve))
    : pending && resumable ? h("section", {class:"stack"},
      pending.notice ? h("p", {class:"notice",role:"alert"}, pending.notice) : null,
      h("details", {class:"card",open:!chair || !!pending.instructions},
        h("summary", {}, data.format === "delphi" ? "Private instructions" : "Request for " + pending.role),
        h("pre", {class:"material"}, pending.instructions, "\n", pending.prompt)),
      obsolete ? action("Continue without a reply", "/resume", () => ({}), data.can_approve)
        : chair ? composer(data,pending,chair,draft,action)
        : responseForm(data,pending,action))
    : resumable && data.turn_state !== "actionable"
      ? action("Resume", "/resume", () => ({}), data.can_approve)
      : data.actions.includes("stop") ? action("Stop", "/stop", () => ({})) : null;
  function inspect(label, url, render) {
    const body = h("div", {class:"stack"});
    let loaded = false;
    return h("details", {class:"card", "data-section":url, ontoggle: async event => {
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

  function finding(item) {
    const reason = h("input", {placeholder:"Reason (optional)", "aria-label":"Dismissal reason for " + item.id});
    const note = action("Add note", "/findings/" + item.id + "/note", () => {
      const text = prompt("What changed for " + item.id + "?");
      return text ? {text} : null;
    }, complete);
    const dismiss = action("Dismiss", "/findings/" + item.id + "/dismiss", () => ({note: reason.value}), complete && data.can_approve);
    const close = action("Close", "/findings/" + item.id + "/close", () => ({note: reason.value}), complete && data.can_approve);
    return h("article", { class: "stack card" },
      h("h3", {}, item.id + (item.provisional ? " · Provisional" : "") + " · " + item.title),
      h("p", { class: "muted" }, item.status + " · " + item.severity + " · " + item.raised_by.join(", ")),
      item.closure ? h("p", {}, "Closed by author", item.closure.text ? " · " + item.closure.text : "") : null,
      h("p", {}, item.detail),
      item.turns.map(ref => inspect(
        `Run ${ref.run} · ${ref.participant} · ${ref.turn}`,
        `/api/runs/${data.run}/turns/${encodeURIComponent(ref.turn)}?source=${ref.run}`,
        turn => h("pre", {class:"material"}, turn.role === ref.participant ? pretty(turn.value) : "Turn unavailable"))),
      h("details", {"data-section":"evidence-"+item.id}, h("summary", {}, "Evidence and history"), h("pre", {class:"material"}, pretty(item))),
      h("div", {class:"row"}, note, item.status === "open" ? [reason, close, dismiss] : null));
  }
  const state = data.recovery ? data.status + " · Choose how to recover"
    : data.turn_state === "queued" ? resumable ? "Reply queued · " + data.status + " · Resume to continue" : "Reply queued · waiting for the worker"
    : pending ? obsolete ? "Request obsolete" : data.format === "delphi" ? "Private request" : "Waiting for " + pending.role
    : data.turn_state === "restricted" ? "Run unavailable · refresh to check again"
    : data.status === "running" ? "Observing the exchange" : data.status;
  const inspector = h("details", {class:"inspector card stack",open:ui.details,ontoggle:e => {ui.details=e.target.open;}},
    h("summary", {}, "Run details"),
    (data.roster || []).map(s => h("p", {}, h("strong", {}, s.id), " · ", s.role, " · ", s.model, data.plan?.spec?.participants[s.id]?.stance ? h("span",{class:"prose"}, " · " + data.plan.spec.participants[s.id].stance) : null)),
    chair ? h("section", {class:"stack"},
      h("h2", {}, chair.kind === "consult" ? "Your consultation" : "Your panel"),
      h("p", {}, chair.authority === "decide" ? "You make the decision" : "You moderate the discussion"),
      (chair.members || chair.recipients).map(id => h("div", {class:"row"},
        h("span", {class:"avatar","aria-hidden":"true"},id.slice(0,2).toUpperCase()),h("strong", {},id)))) : null,
    h("section", {class:"progress-card stack",hidden:!!pending || !data.seats?.length},
      h("h2", {}, "Participant progress"), h("div", {class:"progress"}, seatProgress(data))),
    data.sessions ? h("section", {class:"stack"},
      h("h2", {}, "Session usage"), h("p", {class:"muted"}, data.sessions.description),
      (data.sessions.token_lines || []).map(line => h("p", {}, line)),
      Object.entries(data.sessions.by_role).map(([role, stats]) =>
        h("p", {}, h("strong", {}, role), " · ", stats.description))) : null,
    data.plan?.material?.length ? inspect("Captured material", base + "/material",
      result => h("div", {class:"stack"}, result.files.map(file =>
        h("section", {}, h("strong", {}, file.name), h("pre", {class:"material"}, file.text))))) : null,
    data.plan ? h("details", {}, h("summary", {}, "Approved plan"), h("pre", {class:"material"}, pretty(data.plan))) : null);
  const result = ([name,out]) => {
    const primary = name === data.primary;
    if (!ui.filters.has(name)) ui.filters.set(name,{});
    const source = out.source === "lead" ? "Lead · " + (data.plan?.lead || "lead") : out.source;
    const type = out.type === "answer" ? "Nonbinding answer" : out.type;
    return h("section", {class:"card stack" + (primary ? " outcome" : "")},
      h("h2", {}, primary ? "Primary result · " : "", name),
      h("p", {class:"hint"}, [type,source,out.status,...(out.refs || [])].join(" · ")),
      out.diagnostic ? h("p",{class:"notice"},out.diagnostic) : null,
      (out.groups || []).map(g => h("p", {}, g.id + " · " + g.severity + " · " + g.members.join(", "))),
      outputBody(data,out,finding,ui.filters.get(name)));
  };
  const column = h("div", {class:"stack exchange"},
    h("p", {class:"muted", role:"status"}, state),
    data.reason ? h("p", { class: "notice" }, data.reason) : null,
    data.diagnostics.map(message => h("p", {class:"notice"}, message)),
    !data.can_approve && !complete ? h("p", {class:"notice"}, "This page is read-only.") : null,
    !complete ? h("div", {class:"live-turns","aria-live":"polite"}) : null,
    controls,
    data.termination ? h("p", { class: "hint" }, data.termination) : null,
    complete && data.primary && !Object.hasOwn(data.outputs,data.primary) ? h("p",{class:"notice"}, "Primary result unavailable") : null,
    Object.entries(data.outputs).filter(([,out]) => complete || ["available","partial"].includes(out.status)).sort(([a],[b]) => Number(b===data.primary)-Number(a===data.primary)).map(result),
    data.actions.includes("export") && Array.isArray(data.report.findings) && data.report.findings.length ? postSection(data, reload, current) : null,
    data.repeat ? h("button", {onclick: () => navigate(data.repeat)}, data.repeat.prior ? "Check again" : "Run it again") : null,
    data.actions.includes("reuse") ? h("button", {onclick: () => navigate({exchange:data.run})}, "Reuse this exchange") : null);
  const screen = page(head("Run " + data.run + " · " + data.recipe, data.goal, statusTag(data.status),
    h("button", {onclick: reload}, "Refresh")), h("div", {class:"workspace"}, column, inspector));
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
  if (!open.length) return earlier.length ? h("section", { class: "section" }, h("h2", {}, "Posted"), earlier) : null;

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
      h("div", { class: "card stack" },
        h("p", { class: "label" }, shown.pr ? `Review body, as it will appear on PR #${shown.pr}` : "As Markdown"),
        h("pre", { class: "material" }, shown.pr ? shown.body : shown.markdown)),
      shown.comments.map((comment) =>
        h("div", { class: "card stack" },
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
    return h("div", { class: "row" },
      h("span", { class: "hint" }, "Findings to send:"),
      open.map((f) =>
        h("label", { class: "check", title: f.title },
          h("input", { type: "checkbox", checked: chosen.has(f.id), onchange: (e) => {
            ++version;
            if (e.target.checked) chosen.add(f.id); else chosen.delete(f.id);
            if (chosen.size) paint(); else box.replaceChildren(pick(), h("p", { class: "muted" }, "Choose at least one finding."));
          } }),
          " ", f.id)));
  }

  const start = h("button", { type: "button", onclick: () => { start.hidden = true; paint(); } }, label);
  return h("section", { class: "section" },
    h("h2", {}, pull ? "Post the findings" : "Share the findings"),
    earlier,
    start,
    box);
}
