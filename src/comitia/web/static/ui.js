const PROPS = new Set(["value", "checked", "disabled", "hidden", "selected", "open", "rows"]);

function h(tag, attrs, ...kids) {
  const node = document.createElement(tag);
  const later = {};
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "class") node.className = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (PROPS.has(key)) later[key] = value;
    else node.setAttribute(key, value === true ? "" : value);
  }
  for (const kid of kids.flat(Infinity)) {
    if (kid === null || kid === undefined || kid === false) continue;
    node.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  }
  // After the children, so a <select> already has the option its value names.
  for (const [key, value] of Object.entries(later)) node[key] = value;
  return node;
}

function toast(text) {
  const el = document.getElementById("toast");
  el.textContent = text;
  el.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => { el.hidden = true; }, 2600);
}

const when = (iso) =>
  iso
    ? new Date(iso).toLocaleString(undefined, {
        month: "short", day: "numeric", hour: "2-digit", minute: "2-digit",
      })
    : "";
function statusTag(status) {
  const kind = { done: "resolved", partial: "open", running: "new", starting: "new" }[status] || "blocker";
  return h("span", { class: `tag ${kind}` }, status);
}

function page(...kids) {
  return h("div", { class: "page" }, kids);
}

function head(title, sub, ...actions) {
  return h("header", { class: "head" },
    h("div", {}, h("h1", {}, title), sub ? h("p", { class: "sub" }, sub) : null),
    h("div", { class: "actions" }, actions),
  );
}

export {h, toast, when, statusTag, page, head};
