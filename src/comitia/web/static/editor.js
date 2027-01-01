import {draftFlow} from "./flow.js";
import {api, loadPage} from "./api.js";
import {draft} from "./drafts.js";
import {h, ask, diffView, head, page, toast} from "./ui.js";
import {recipeForm} from "./recipe-form.js";

const BLANK = {
  participants: {expert:{tool:"claude"}}, exchange:{type:"independent"}, outputs:{views:{type:"responses",source:"participants"}}
};

export async function editor(rawName,project,active,openRun,planCard) {
  let creating = rawName === "+new";
  const loaded = creating ? await loadPage("POST","/api/recipes/validate",{recipe:BLANK})
    : await loadPage("GET","/api/recipes/"+encodeURIComponent(rawName));
  let mine = loaded.source === "project";
  let original = loaded.text || "";
  const flow = draftFlow();
  const preview = h("div",{class:"stack"});
  const goal = h("textarea",{rows:2,placeholder:"Goal for this run only","aria-label":"Run goal"});
  const files = h("textarea",{rows:2,placeholder:"One project file per line","aria-label":"Run files"});
  const parameters = h("div",{class:"grid g2"});
  const inputs = new Map();
  function runParameters() {
    const entries=Object.entries(state.recipe?.parameters || {});
    parameters.replaceChildren(...entries.map(([id,type])=>{
      if (inputs.get(id)?.type!==type) {
        const field=h("input",{type:["integer","number"].includes(type)?"number":type==="boolean"?"checkbox":"text",
          step:type==="integer"?1:"any"});
        inputs.set(id,{field,type});
      }
      return h("label",{class:"field"},h("span",{},id," · ",type),inputs.get(id).field);
    }));
  }
  const state = {
    recipe:structuredClone(loaded.recipe), text:original, mode:loaded.recipe ? "form" : "yaml",
    baseline:JSON.stringify(loaded.recipe), name:mine ? loaded.name : ""
  };
  // Leaving the editor keeps the edits. They stay bound to the revision they started from,
  // so a file that changed meanwhile still needs a reload or a copy before it can be saved.
  let unsaved = draft("recipe", rawName);
  const earlier = unsaved.read();
  if (earlier) {
    Object.assign(state,earlier.state);
    loaded.revision = earlier.revision ?? loaded.revision;
    goal.value = earlier.goal;
    files.value = earlier.files;
  }
  let version = 0, saving = false, switching;
  const notice = h("div",{class:"error prose",role:"alert",hidden:!loaded.error},loaded.error);
  const status = h("span",{class:"hint",role:"status"});
  const body = h("section",{class:"stack"});
  const name = h("input",{value:state.name,placeholder:"my-recipe",oninput:e => {state.name=e.target.value.trim();}});
  const structural = () => state.mode === "form" && state.baseline !== JSON.stringify(state.recipe);
  const changed = () => !!body.querySelector(":invalid") || structural() || state.text !== original || state.name !== (mine ? loaded.name : "");
  function update(event) {
    ++version;
    preview.replaceChildren();
    if (!event || body.contains(event.target)) flow.update(state.mode==="form" ? {recipe:state.recipe} : {text:state.text},active,async target=>{
      if (state.mode!=="form") await switchMode("form");
      const section=body.querySelector("#"+target);
      if (!section)return;
      section.tabIndex=-1;
      section.focus();
      section.scrollIntoView({block:"center"});
    });
    status.textContent = changed() ? "Unsaved changes" : "No changes";
    if (changed() || goal.value || files.value) {
      unsaved.save({state, revision:loaded.revision, goal:goal.value, files:files.value});
    } else unsaved.clear();
    notice.hidden = true;
  }
  function fail(message, location=[]) {
    // Pydantic locations identify a role, output or field. Cross-field failures
    // stay beside the full draft, including when the user is editing YAML.
    const [area,id] = location;
    const attr = area === "participants" ? "role" : area === "outputs" ? "output" : "area";
    const key = attr === "area" ? area : id;
    const target = [...body.querySelectorAll("[data-"+attr+"]")].find(el=>el.getAttribute("data-"+attr)===key);
    const section = target || (area === "outputs" && body.querySelector('[data-area="outputs"]'))
      || (["turn_timeout","attempts","approval","parameters","require_blocked","reuse_inputs"].includes(area)
      ? body.querySelector('[data-area="policy"]') : null);
    if (section) section.prepend(notice);
    else body.before(notice);
    notice.hidden = false;
    notice.textContent = message;
    notice.scrollIntoView({block:"nearest"});
  }
  async function originalDraft() {
    if (changed() && !await ask("Discard your edits?",{body:h("p",{},"The recipe goes back to how it was when you opened it."),yes:"Discard edits",danger:true})) return;
    name.value = state.name = mine ? loaded.name : "";
    Object.assign(state,{recipe:structuredClone(loaded.recipe),text:original,baseline:JSON.stringify(loaded.recipe),
      mode:loaded.recipe ? "form" : "yaml"});
    paint();
    if (loaded.error) fail(loaded.error);
  }
  const tabs = ["form","yaml"].map(mode => h("button",{role:"tab",onclick:() => switchMode(mode)},mode==="yaml"?"YAML":"Form"));
  function paint() {
    tabs.forEach((button,i) => button.setAttribute("aria-selected",String(state.mode === (i ? "yaml" : "form"))));
    body.before(notice);
    body.replaceChildren(state.mode === "form"
      ? recipeForm(state.recipe,paint,project)
      : h("textarea",{class:"code",rows:24,"aria-label":"Recipe YAML",spellcheck:"false",value:state.text,oninput:e=>{state.text=e.target.value;}}));
    runParameters();
    update();
  }
  async function validate(forYaml=false) {
    const issue = body.querySelector(":invalid");
    if (issue) {issue.reportValidity();return false;}
    const ticket = ++version;
    const normalize = structural();
    const result = await api("POST","/api/recipes/validate",normalize
      ? {recipe:state.recipe, original:state.text} : {text:state.text});
    if (!active()) return false;
    if (ticket !== version) {
      if (saving) toast("The draft changed during validation. Save the current draft again.");
      return false;
    }
    if (result.error && (!forYaml || !result.text)) {
      fail(result.error,result.location);
      return false;
    }
    if (normalize && (!creating || state.text !== original) && result.diff &&
        !await ask("Apply your changes to the YAML?",{body:[h("p",{},"The form writes the whole file again. Comments in it are not kept."),
          diffView(result.diff)],yes:"Apply changes"})) return false;
    if (!active()) return false;
    return result;
  }
  function accept(result) {
    state.recipe = result.recipe;
    state.text = result.text;
    state.baseline = JSON.stringify(state.recipe);
  }
  function switchMode(mode) {
    return switching = changeMode(mode);
  }
  async function changeMode(mode) {
    if (state.mode === mode || saving) return;
    try {
      const result = await validate(mode === "yaml");
      if (!result) return;
      accept(result);
      state.mode = mode;
      paint();
      if (result.error) fail(result.error);
    } catch(error) { if (active()) fail(error.message); }
  }
  async function save(check=false) {
    // Validating for a save would cancel a tab switch that is still validating.
    await switching;
    if (saving || !active()) return;
    if (!state.name) return fail("Give this project copy a name.");
    const overwrite = mine && state.name === loaded.name;
    let checking;
    preview.replaceChildren();
    notice.hidden=true;
    try {
      saving = true;
      const target = state.name;
      const result = await validate();
      if (!result) return;
      const ticket = version;
      node.inert = true;
      const catalog = !overwrite && await api("GET","/api/recipes");
      if (!active() || ticket !== version) return;
      const shadow = !overwrite && catalog.recipes.some(r=>r.name===target && r.source==="builtin");
      if (shadow && !await ask("Replace the built-in "+target+" here?",
        {body:h("p",{},"Your copy hides the built-in recipe in this project. Delete your copy to get it back."),yes:"Save my copy"})) return;
      const receipt = await api("PUT","/api/recipes/"+encodeURIComponent(target),{
        text:result.text, new:!overwrite, shadow, expected_revision:overwrite ? loaded.revision : undefined
      });
      if (!active() || version !== ticket) return;
      Object.assign(loaded,result,receipt,{source:"project"});
      original = result.text;
      accept(result);
      unsaved.clear();
      unsaved = draft("recipe", target);
      if (!overwrite) {
        mine = true;
        creating = false;
        history.replaceState(null,"","#/recipe/"+encodeURIComponent(target));
        node.firstElementChild.replaceWith(header());
        reload.hidden = false;
      }
      const priorNames=[...parameters.querySelectorAll("input")];
      paint();
      status.textContent = "Saved · "+target;
      toast("Saved " + target);
      if (check) {
        const params={};
        for (const key of Object.keys(state.recipe.parameters || {})) {
          const {field,type}=inputs.get(key);
          if (!priorNames.includes(field)) return fail("Complete the new run parameters and check again.");
          if (!field.checkValidity() || (["integer","number"].includes(type) && !Number.isFinite(field.valueAsNumber))) {
            return fail("Enter a valid "+type+" for "+key+".");
          }
          if (["integer","number"].includes(type) && Number.isInteger(field.valueAsNumber) && !Number.isSafeInteger(field.valueAsNumber)) {
            return fail("The browser cannot represent "+key+" safely. Use the CLI for large integers.");
          }
          params[key]=type==="boolean" ? field.checked : type==="string" ? field.value : field.valueAsNumber;
        }
        const input={recipe:target,origin:"project",expected_revision:receipt.revision,
          goal:goal.value, material:files.value.split("\n").map(f=>f.trim()).filter(Boolean),params};
        checking = version;
        node.inert = saving = false;
        preview.append(h("p",{role:"status"},"Checking this saved revision…"));
        const result=await api("POST","/api/check",input);
        if(!active() || checking!==version)return;
        preview.replaceChildren(planCard(result,{origin:"project",onApprove:async (plan_id,button)=>{
          if (checking!==version || !active() || button.disabled) return;
          node.inert=button.disabled=true;
          try {
            const run=await api("POST","/api/runs",{...input,plan_id});
            unsaved.clear();
            if(active())location.hash="#/run/"+run.run;
          } catch(error) {
            if(active()) {preview.replaceChildren();fail(error.message);}
          } finally {node.inert=false;}
        }}));
        preview.scrollIntoView({block:"start"});
        return;
      }
    } catch(error) {
      if (active() && (checking === undefined || checking === version)) {
        preview.replaceChildren();
        fail(error.message);
      }
    } finally {
      // A late result must not unlock a newer save.
      if (checking === undefined) node.inert = saving = false;
    }
  }
  async function remove() {
    if (saving || !await ask("Delete "+loaded.name+"?",{body:h("p",{},"The file is removed from recipes/. Past runs keep their plans."),yes:"Delete recipe",danger:true})) return;
    ++version;
    preview.replaceChildren();
    saving=true;
    node.inert=true;
    try {
      await api("DELETE","/api/recipes/"+encodeURIComponent(loaded.name),{expected_revision:loaded.revision});
      unsaved.clear();
      if (active()) location.hash="#/recipes";
    } catch(error) {if (active()) fail(error.message);}
    finally {saving=false;node.inert=false;}
  }
  function header() {
    return head(creating ? "New recipe" : loaded.name,
      mine ? "Project recipe · Rename to save a separate copy" : creating ? "New project recipe" : "Built-in recipe · Name your project copy",
      mine ? h("button",{class:"danger",onclick:remove},"Delete") : null,
      !creating ? h("button",{onclick:async () => {
        if (!changed() || await ask("Use the saved recipe?",{body:h("p",{},"Your edits are not saved yet. They stay here for when you come back."),yes:"Use the saved recipe"})) openRun({recipe:loaded.name});
      }},"Use in a run") : null,
      h("button",{class:"primary",onclick:()=>save()},mine?"Save":"Save as mine"));
  }
  const reload = h("button",{hidden:!mine,onclick:async ()=>{
    if (changed() && !await ask("Reload from disk?",{body:h("p",{},"Your unsaved edits are discarded."),yes:"Discard and reload",danger:true})) return;
    unsaved.clear();
    location.reload();
  }},"Reload");
  const node=page(header(),
    h("label",{class:"field"},h("span",{},"Name"),name),
    h("div",{class:"row spread"},h("div",{class:"tabs",role:"tablist"},tabs),
      status,h("button",{onclick:originalDraft},"Revert"),
      reload),
    notice,flow.node,body,
    h("section",{class:"card stack"},h("h2",{},"Check a run"),
      h("p",{class:"hint"},"These inputs stay out of the recipe. Checking starts no models."),
      goal,files,parameters,h("button",{class:"primary",onclick:()=>save(true)},"Save and check")),preview);
  node.addEventListener("input",update);
  node.addEventListener("change",event=>{
    // Text and number inputs already updated on input. Revalidating on blur
    // would make the flow inert between pointerdown and click.
    if (event.target.matches("textarea") || ["text","number"].includes(event.target.type)) return;
    update(event);
  });
  paint();
  if (loaded.error && !earlier) fail(loaded.error);
  if (earlier) status.textContent = "Unsaved changes, kept from before";
  return node;
}
