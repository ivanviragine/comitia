import {api} from "./api.js";
import {h} from "./ui.js";

export function draftFlow() {
  const graph = h("div",{class:"flow"});
  const description = h("p",{class:"hint",role:"status"});
  const toggle = h("button",{type:"button","aria-pressed":"false",onclick:()=>{
    toggle.setAttribute("aria-pressed",String(graph.classList.toggle("linear")));
  }},"List view");
  const node = h("section",{class:"card stack"},
    h("div",{class:"row spread"},h("h2",{},"Draft flow"),toggle),description,graph);
  let timer,revision=0;
  function update(input,active,select) {
    clearTimeout(timer);
    const ticket = ++revision;
    description.textContent = "Validating the draft…";
    graph.inert=true;
    timer=setTimeout(async()=>{
      if(!active())return;
      try {
        const result=await api("POST","/api/recipes/validate",input);
        if(ticket!==revision || !active())return;
        if(result.error){graph.replaceChildren();description.textContent=result.error;return;}
        graph.inert=false;
        description.textContent="Select a step to edit it. The checked plan determines actual access and session limits.";
        graph.replaceChildren(...result.flow.map((step,i)=>h("button",{type:"button",
          onclick:()=>select(step.target)},h("strong",{},i+1," · ",step.title),h("span",{},step.detail))));
      } catch(error) {
        if(ticket===revision && active()){graph.replaceChildren();description.textContent=error.message;}
      }
    },250);
  }
  return {node,update};
}
