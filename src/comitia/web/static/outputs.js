import {h, ask, toast} from "./ui.js";
import {choose, field, kinds, validId, words} from "./settings.js";

const sources = {
  lead:["answer","decision"],
  participants:["responses","findings"],
  exchange:["transcript","artifact","aggregate"],
  synthesizer:["summary","recommendation","comparison","document","ideas","plan","custom"]
};

export function outputEditor(spec, repaint) {
  const outputs = spec.outputs;
  const leadAvailable = !!spec.lead && !["independent","delphi"].includes(spec.exchange.type);
  function allowedSource(source) {
    if (source === "lead") return leadAvailable;
    return source !== "participants" || spec.exchange.type !== "delphi";
  }
  const names = Object.keys(outputs);
  const primary = names.find(name=>outputs[name].primary) || names[0];
  function mark(name) {
    for (const [id,out] of Object.entries(outputs)) {
      if (id === name) out.primary = true;
      else delete out.primary;
    }
  }
  function add() {
    const key = prompt("Output name");
    if (!key) return;
    if (!validId(key) || Object.hasOwn(outputs,key)) return toast("Choose a unique lowercase name.");
    outputs[key] = spec.synthesizer ? {source:"synthesizer",type:"summary"} : {source:"exchange",type:"transcript"};
    mark(primary || key);
    repaint();
  }
  function row(name) {
    const out = outputs[name];
    async function change(source,type) {
      const extra = out.grouping || out.template || out.fields;
      if (extra && !await ask("Change "+name+"?",{body:h("p",{},"Its grouping, template or custom fields will be removed."),yes:"Change"})) return repaint();
      outputs[name]={source,type,...(name===primary ? {primary:true} : {})};
      if (type === "custom") outputs[name].fields={body:"string"};
      repaint();
    }
    function rename() {
      const next = prompt("Output name",name);
      if (!next || next===name) return;
      if (!validId(next) || Object.hasOwn(outputs,next)) return toast("Choose a unique lowercase name.");
      spec.outputs=Object.fromEntries(Object.entries(outputs).map(([key,value])=>[key===name ? next : key,value]));
      repaint();
    }
    const fields = out.fields || {};
    const enabled = type => {
      if (!allowedSource(out.source)) return false;
      if (type==="decision") return spec.lead?.authority==="decide";
      if (type==="artifact") return spec.exchange.type==="critique";
      if (type==="aggregate") return spec.exchange.type==="delphi";
      return true;
    };
    const types=sources[out.source].filter(t=>enabled(t)||t===out.type);
    return h("section",{class:"card stack","data-output":name},
      h("div",{class:"row spread"},h("strong",{},name),
        h("label",{class:"check"},h("input",{type:"radio",name:"primary",checked:name===primary,
          onchange:()=>{mark(name);repaint();}})," Primary"),
        h("div",{class:"row"},h("button",{onclick:rename},"Rename result"),h("button",{disabled:names.length<2,onclick:async ()=>{
          if (!await ask("Remove "+name+"?",{yes:"Remove",danger:true})) return;
          delete outputs[name];
          if (name === primary) mark(Object.keys(outputs)[0]);
          repaint();
        }},"Remove result"))),
      h("div",{class:"grid g2"},
        choose("Source",Object.keys(sources).filter(s=>s===out.source || allowedSource(s)),
          out.source,s=>change(s,sources[s][0])),
        choose("Output type",types,out.type,type=>change(out.source,type))),
      !enabled(out.type) ? h("p",{class:"notice"},"This output is incompatible with the current exchange or lead.") : null,
      out.source==="synthesizer" && !spec.synthesizer ? h("p",{class:"notice"},"Choose the synthesizer above.") : null,
      out.type==="findings" ? h("label",{class:"check"},
        h("input",{type:"checkbox",checked:!!out.grouping,onchange:e=>{
          if(e.target.checked) out.grouping="synthesizer";else delete out.grouping;
        }})," Group with the synthesizer · requires Findings as a synthesizer input") : null,
      out.type==="custom" ? [
        Object.keys(fields).map(key=>h("div",{class:"row"},choose(key,kinds,fields[key],v=>fields[key]=v,words),
          h("button",{onclick:()=>{delete fields[key];repaint();}},"Remove field "+key))),
        h("button",{onclick:()=>{
          const key=prompt("Field name");
          if(!key)return;
          if(!/^[a-z][a-z0-9_]{0,63}$/.test(key)||Object.hasOwn(fields,key))return toast("Choose a unique lowercase field name.");
          fields[key]="string";repaint();
        }},"Add field")] : null,
      ["custom","document"].includes(out.type) ? field("Template",h("textarea",{rows:3,
        placeholder:out.type==="document"?"$body":"Include each $field",value:out.template||"",
        oninput:e=>{if(e.target.value)out.template=e.target.value;else delete out.template;}})) : null);
  }
  return h("section",{class:"stack",id:"outputs","data-area":"outputs"}, h("h2",{},"Named outputs"),
    names.map(row),h("button",{onclick:add},"Add output"));
}
