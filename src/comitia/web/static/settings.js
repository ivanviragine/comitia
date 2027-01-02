import {h,toast} from "./ui.js";

export const kinds = ["string","number","integer","boolean"];
export const validId = name => /^[a-z][a-z0-9_-]{0,31}$/.test(name);
export const evidence = ["goal","material","responses","shared_turns","aggregate","verdict","artifact","claims"];

/** The YAML keeps short names. People choosing from a list read these. */
const WORDS = {
  goal:"Goal", material:"Material", responses:"Responses", shared_turns:"Shared conversation",
  aggregate:"Published estimate", verdict:"Decision", artifact:"Draft", claims:"Findings",
  file_edits:"Editing files", shell_commands:"Running commands", shell_writes:"Writing files through commands",
  hooks:"Hooks", mcp_tools:"MCP tools", connectors:"Connectors", plugins:"Plugins", web:"Web access",
  reads_outside_workspace:"Reading outside this project",
  string:"Text", number:"Number", integer:"Whole number", boolean:"Yes or no",
};
export const words = (name) => WORDS[name] || name;

export function field(label,node) {
  return h("label",{class:"field"},h("span",{},label),node);
}
export function choose(label,values,current,update,title=value=>value) {
  return field(label,h("select",{value:current,onchange:e=>update(e.target.value)},
    values.map(value=>h("option",{value},title(value)))));
}
function number(label,obj,key,initial,min,max) {
  return field(label,h("input",{type:"number",min,max,required:true,value:obj[key]??initial,
    oninput:e=>{if(e.target.value==="")delete obj[key];else obj[key]=e.target.valueAsNumber;}}));
}
export function checklist(label,obj,key,options,defaults=[],enforced=[]) {
  const selected = obj[key] ?? defaults;
  return h("fieldset",{class:"stack"},h("legend",{},label),
    [...new Set([...enforced,...options,...selected])].map(name=>h("label",{class:"check"},
      h("input",{type:"checkbox",disabled:enforced.includes(name),
        checked:enforced.includes(name) || selected.includes(name),onchange:e=>{
        const values=new Set(obj[key] ?? defaults);
        if(e.target.checked) values.add(name); else values.delete(name);
        obj[key]=[...values];
      }}), " ",words(name),enforced.includes(name)?" · already required":options.includes(name)?"":" · unavailable")));
}

export function exchangeControls(spec,paint) {
  const x=spec.exchange;
  const seats=Object.keys(spec.participants).filter(id=>id!==spec.lead?.participant);
  const modes=["independent","consultation","panel","discussion","debate","critique","delphi"];
  const notices=h("div",{class:"stack",role:"status"});
  function refresh() {
    const warnings=[];
    if (["consultation","panel"].includes(x.type) && !spec.lead) warnings.push("Select a lead below.");
    if (x.type==="consultation" && seats.length!==1) warnings.push("Keep one expert besides the lead.");
    if (x.type==="panel" && seats.length<2) warnings.push("Choose at least two members besides the lead.");
    for (const [id,role] of Object.entries(spec.participants)) {
      if (role.stance!=null && (!["discussion","debate"].includes(x.type) || !seats.includes(id)))
        warnings.push("Clear the stance for "+id+". Only discussion and debate speakers use it.");
    }
    if (x.type==="debate" && (seats.length<2 || seats.some(id=>!spec.participants[id].stance?.trim())))
      warnings.push("Give at least two speakers a stance. The lead closes separately.");
    if (["independent","delphi"].includes(x.type) && spec.lead) warnings.push("Remove the lead for this exchange.");
    if (x.type==="critique" && !x.reviser) warnings.push("Choose the participant who will revise the draft.");
    if (x.type==="critique" && x.reviser && !seats.includes(x.reviser)) warnings.push("Choose a reviser other than the lead.");
    if (x.type==="delphi" && seats.length<2) warnings.push("Delphi needs at least two participants.");
    if (x.type==="delphi" && seats.length>=2 && (x.minimum??3)>seats.length)
      warnings.push("Lower Minimum responses or add more participants.");
    if (x.type==="delphi" && x.visibility==="shared") warnings.push("Select private visibility for Delphi.");
    if (notices.textContent!==warnings.join(""))
      notices.replaceChildren(...warnings.map(msg=>h("p",{class:"notice"},msg)));
  }
  refresh();
  const node = h("section",{class:"card stack",id:"exchange","data-area":"exchange"},h("h2",{},"Exchange"),
    h("div",{class:"grid g2"},
      choose("Exchange type",modes,x.type,value=>{
        x.type=value;
        if (value==="delphi" && seats.length<=2 && x.minimum===undefined) x.minimum=2;
        if (value==="debate" && !Object.hasOwn(x,"max_rounds")) x.max_rounds=3;
        paint();
      }),
      choose("Reply visibility",["private","shared"],x.visibility||"private",value=>{x.visibility=value;paint();}),
      !["independent","debate"].includes(x.type) ? number(x.type==="panel" || x.type==="consultation"?"Question limit":"Rounds",x,"max_rounds",4,1) : null,
      x.type==="critique" ? choose("Reviser",["",...seats],x.reviser||"",value=>{if(value)x.reviser=value;else delete x.reviser;paint();},v=>v||"Choose a participant") : null,
      x.type==="delphi" ? [number("Minimum responses",x,"minimum",3,2),
        choose("Statistic",["median","mean"],x.statistic||"median",v=>x.statistic=v),
        number("Precision",x,"precision",2,0,8)] : null),
    x.type==="debate" ? h("p",{},"Three phases · Opening, rebuttal and closing.",
      x.max_rounds!==3 ? h("button",{onclick:()=>{x.max_rounds=3;paint();}},"Set three rounds") : null) : null,
    h("p",{class:"hint"},"Shared exchanges let speakers see earlier turns. Private exchanges limit replies to their intended audience. Published transcripts can still include directed replies."),
    notices);
  return {node,refresh};
}

export function policy(spec,project,paint) {
  const defaults=["responses","shared_turns","aggregate","verdict"];
  return h("section",{class:"card stack","data-area":"policy"},h("h2",{},"Access and limits"),
    h("p",{class:"hint"},"Requested access only. The checked plan applies project policy, earlier restrictions and tool capabilities."),
    h("div",{class:"grid g2"},number("Turn timeout in seconds",spec,"turn_timeout",900,1,21600),
      number("Attempts per turn",spec,"attempts",2,1),
      choose("Approval",["","strict","none"],spec.approval==="host"?"none":spec.approval||"",v=>{if(v)spec.approval=v;else delete spec.approval;},v=>v||"Project default"),
    ),
    h("div",{class:"grid g2"},
      checklist("Required blocks",spec,"require_blocked",project.channels,[],project.always_blocked),
      checklist("Later runs may reuse",spec,"reuse_inputs",evidence,defaults)),
    h("h3",{},"Parameters"),
    Object.entries(spec.parameters||{}).map(([name,type])=>h("div",{class:"row"},
      choose(name,kinds,type,v=>{spec.parameters[name]=v;paint();},words),
      h("button",{onclick:()=>{delete spec.parameters[name];paint();}},"Remove "+name))),
    h("button",{onclick:()=>{
      const name=prompt("Parameter name");
      if(!name)return;
      if(!validId(name)||Object.hasOwn(spec.parameters||{},name))return toast("Choose a unique lowercase name.");
      (spec.parameters??={})[name]="string";paint();
    }},"Add parameter"));
}
