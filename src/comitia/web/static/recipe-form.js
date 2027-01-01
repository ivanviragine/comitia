import {avatar,seatTones} from "./faces.js";
import {outputEditor} from "./outputs.js";
import {field,choose,exchangeControls,policy,validId,checklist,evidence} from "./settings.js";
import {h,ask,toast} from "./ui.js";

export function recipeForm(spec, repaint, project) {
  function set(role, key, value) {
    if (value) role[key] = value;
    else delete role[key];
  }

  function choices(label, role, key, available) {
    const selected = role[key] || [];
    const names = [...new Set([...available, ...selected])];
    const input = h("input", {placeholder:"Enter a name", "aria-label":label + " custom name"});
    function toggle(name, on) {
      if (!name) return;
      const next = new Set(role[key] || []);
      if (on) next.add(name); else next.delete(name);
      set(role, key, next.size ? [...next] : null);
    }
    function add() {
      const name = input.value.trim();
      if (!name) return;
      toggle(name, true);
      // Refresh only these choices. Sibling JSON editors may have unfinished drafts.
      const replacement = choices(label,role,key,available);
      group.replaceWith(replacement);
      replacement.dispatchEvent(new Event("change",{bubbles:true}));
    }
    const group = h("div", {class:"stack"},
      h("strong", {}, label),
      names.map(name => h("label", {class:"row"},
        h("input", {type:"checkbox", checked:selected.includes(name),
          onchange:e=>toggle(name, e.target.checked)}), name)),
      h("div", {class:"row"}, input, h("button", {type:"button",
        onclick:add}, "Add")));
    return group;
  }

  function settingsFor(role, participant, id) {
    const speaker = participant && ["discussion","debate"].includes(spec.exchange.type)
      && spec.lead?.participant !== id;
    const info = project.tools.find(t => t.id === role.tool);
    const tools = [...new Set(["human", ...project.tools.map(t=>t.id), role.tool].filter(Boolean))];
    const occupant = choose("Occupant", tools, role.human ? "human" : role.tool, value => {
      if (value === "human") {
        for (const key of ["tool","model","effort","skills","mcp","persona","capacity_candidates"]) delete role[key];
        role.human = true;
      } else {
        delete role.human;
        role.tool = value;
        const next = project.tools.find(t => t.id === value);
        if (next && !next.models.some(m=>m.id===role.model)) delete role.model;
        if (next && (!next.efforts.includes(role.effort) || (next.effort_requires_model && !role.model))) delete role.effort;
      }
      repaint();
    }, value => {
      const tool = project.tools.find(t=>t.id===value);
      return tool ? tool.name + (tool.installed ? "" : " (not installed)") : "Human";
    });
    const agent = !role.human;
    const models = info?.models || [];
    const custom = role.model && !models.some(m=>m.id===role.model);
    function updateEffort() {
      const select = effort.querySelector("select");
      select.disabled = !!info?.effort_requires_model && !role.model;
      select.title = select.disabled ? "Choose a model before setting effort" : "";
    }
    function setModel(value) {
      set(role,"model",value);
      if (!value && info?.effort_requires_model) {
        delete role.effort;
        effort.querySelector("select").value = "";
      }
      updateEffort();
    }
    const modelText = field("Custom model ID", h("input", {value:custom ? role.model : "",
      oninput:e=>setModel(e.target.value.trim())}));
    modelText.hidden = !custom;
    const model = choose("Model", ["", ...models.map(m=>m.id), "@custom"],
      custom ? "@custom" : role.model || "", value => {
        modelText.hidden = value !== "@custom";
        const input = modelText.querySelector("input");
        setModel(modelText.hidden ? value : input.value.trim());
        if (!modelText.hidden) input.focus();
      }, value => {
        const tier = models.find(m=>m.id===value)?.tier;
        return value === "@custom" ? "Custom model…" : !value ? "Tool default" : tier ? value + " · " + tier : value;
      });
    const efforts = info?.efforts || [];
    const effort = choose("Effort", [...new Set(["", ...efforts, role.effort || ""])],
      role.effort || "", value=>set(role, "effort", value),
      value => !value ? "Tool default" : efforts.includes(value) ? value : value + " (unsupported)");
    updateEffort();
    const persona = h("input", {value:role.persona || "", placeholder:"Folder with instructions.md"});
    const instructions = h("textarea", {rows:4, value:role.instructions || ""});
    persona.disabled = Boolean(role.instructions);
    instructions.disabled = Boolean(role.persona);
    persona.oninput = () => {
      set(role, "persona", persona.value.trim());
      instructions.disabled = Boolean(role.persona);
    };
    instructions.oninput = () => {
      set(role, "instructions", instructions.value);
      persona.disabled = Boolean(role.instructions);
    };
    const folders = document.createElement("datalist");
    folders.id = "personas-" + Object.values(spec.participants).indexOf(role);
    persona.setAttribute("list", folders.id);
    for (const name of project.personas) folders.append(h("option", {value:name}));
    return [
      h("div", {class:"grid g2"}, occupant,
        agent && (info?.takes_model !== false || role.model) ? model : null,
        agent ? modelText : null,
        agent && (efforts.length || role.effort) ? effort : null,
        speaker || role.stance != null ? field("Stance", h("input", {value:role.stance||"",
          oninput:e=>set(role,"stance",e.target.value)})) : null,
        participant && agent ? [field("Persona folder", persona), folders] : null),
      field("Instructions", instructions),
      agent && role.capacity_candidates?.length
        ? h("p", {class:"hint"}, "Quota alternatives (edit in YAML): ",
            role.capacity_candidates.map(c => [c.tool, c.model, c.effort].filter(Boolean).join(" · ")).join(", ")) : null,
      participant && agent ? h("div", {class:"grid g2"},
        choices("Skills", role, "skills", project.skills),
        choices("MCP servers", role, "mcp", project.mcp)) : null,
    ];
  }

  const tone = seatTones(Object.keys(spec.participants), spec.lead?.participant);

  function seat(id, role) {
    const ids=Object.keys(spec.participants);
    const pos=ids.indexOf(id);
    function move(delta) {
      const entries=Object.entries(spec.participants);
      entries.splice(pos+delta,0,entries.splice(pos,1)[0]);
      spec.participants=Object.fromEntries(entries);
      repaint();
    }
    function rename() {
      const next=prompt("Participant ID",id);
      if (!next || id===next) return;
      if (!validId(next) || ["all","synthesizer","lead"].includes(next) || Object.hasOwn(spec.participants,next)) return toast("Choose a unique lowercase ID.");
      call(next);
    }
    function call(next) {
      spec.participants=Object.fromEntries(Object.entries(spec.participants).map(([name,r])=>[name===id?next:name,r]));
      if (spec.lead?.participant===id)spec.lead.participant=next;
      if (spec.exchange.reviser===id)spec.exchange.reviser=next;
      repaint();
    }
    const ready = project.roles.find(one => one.instructions === role.instructions);
    /** A ready-made role is a name, which picks the picture, and instructions to start from. */
    async function become(wanted) {
      const next = project.roles.find(one => one.id === wanted);
      if ((role.persona || role.instructions && !ready) && !await ask(`Replace the instructions of ${id}?`,
        {yes:"Replace", body:h("p", {}, `The ${next.name} role brings its own. You can edit them afterwards.`)})) return repaint();
      delete role.persona;
      if (!next) {
        delete role.instructions;
        return repaint();
      }
      role.instructions = next.instructions;
      let name = next.id;
      for (let n = 2; name !== id && Object.hasOwn(spec.participants, name); n += 1) name = `${next.id}-${n}`;
      call(name);
    }
    return h("section", {class:"card stack", "data-role":id},
      h("div",{class:"row spread"},h("div",{class:"row"},avatar(id,tone(id),role.human ? "human" : role.tool),h("h3",{},id)),h("div",{class:"row"},
        h("button",{onclick:rename},"Rename"),
        h("button",{disabled:!pos,onclick:()=>move(-1)},"Move up"),
        h("button",{disabled:pos===ids.length-1,onclick:()=>move(1)},"Move down"))),
      choose("Ready-made role", ["", ...project.roles.map(one => one.id)], ready?.id || "", become,
        value => value ? project.roles.find(one => one.id === value).name : role.instructions || role.persona ? "Custom" : "None"),
      settingsFor(role,true,id),
      h("button",{onclick:async ()=>{
        const reviser = spec.exchange.reviser===id;
        if(spec.lead?.participant===id || (reviser && spec.exchange.type==="critique"))
          return toast("Choose another lead or reviser first.");
        if(await ask("Remove "+id+"?",{yes:"Remove",danger:true})) {
          if(reviser) delete spec.exchange.reviser;
          delete spec.participants[id];
          repaint();
        }
      }},"Remove participant"));
  }

  function special(key, label) {
    const role = spec[key];
    const lead = key === "lead";
    const options = ["", "@own", ...(lead ? Object.keys(spec.participants) : [])];
    return h("section", {class:"card stack",id:key,"data-area":key},
      choose(label, options, role ? role.participant || "@own" : "", value => {
        if (!value) delete spec[key];
        else if (!lead) spec[key] = {tool:"claude",inputs:spec.exchange.type==="delphi"?["aggregate"]:["goal","shared_turns","responses"]};
        else spec[key] = {authority:role?.authority || "moderate",
          ...(value==="@own" ? {tool:"claude"} : {participant:value})};
        repaint();
      }, value => !value ? "None" : value==="@own" ? "Dedicated role" : "Participant · " + value),
      role && lead ? choose("Authority", ["moderate","decide"], role.authority, value=>{role.authority=value;repaint();}) : null,
      role && !role.participant ? settingsFor(role,false) : null,
      role && !lead ? [
        checklist("Synthesizer inputs",role,"inputs",spec.exchange.type==="delphi" ? ["goal","material","aggregate"] : evidence,["goal","shared_turns","responses"]),
        h("p",{class:"hint"},"One writer handles all authored outputs. Private replies and individual estimates are withheld. The checked plan determines access.")
      ] : null);
  }
  const exchange=exchangeControls(spec,repaint);
  // A stance or numeric limit can change without repainting the active field.
  return h("div",{class:"stack",oninput:exchange.refresh},
    field("When to use it",h("input",{value:spec.description||"",maxlength:300,placeholder:"Shown in the recipe lists. Optional.",
      oninput:e=>set(spec,"description",e.target.value.trim())})),
    h("h2",{id:"participants"},"Participants"),
    Object.entries(spec.participants).map(([id,role])=>seat(id,role)),
    h("button",{onclick:()=>{
      const name=prompt("New participant ID");
      if (!name) return;
      if(!/^[a-z][a-z0-9_-]{0,31}$/.test(name) || ["all","lead","synthesizer"].includes(name) || Object.hasOwn(spec.participants,name)) return toast("Choose a unique lowercase ID.");
      spec.participants[name]={tool:"claude"};repaint();
    }},"Add participant"),
    exchange.node,
    h("section",{class:"card stack"},h("h2",{},"Roles and results"),
      special("lead","Lead"),
      special("synthesizer","Synthesizer")),
    outputEditor(spec,repaint),
    policy(spec,project,repaint));
}
