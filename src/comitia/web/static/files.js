/** Browse the project and mark files. `chosen` belongs to the caller, which changes it in `toggle`. */
import {api} from "./api.js";
import {h, icon} from "./ui.js";

const size = (bytes) =>
  bytes < 1024 ? `${bytes} B` : bytes < 1048576 ? `${(bytes / 1024).toFixed(1)} KB` : `${(bytes / 1048576).toFixed(1)} MB`;

export function fileBrowser(chosen, toggle, projectName) {
  const node = h("div", { class: "browser", hidden: true });

  async function browse(path) {
    let listing;
    try {
      listing = await api("GET", `/api/files?path=${encodeURIComponent(path)}`);
    } catch (error) {
      node.replaceChildren(h("p", { class: "error" }, error.message));
      return;
    }
    node.replaceChildren(
      h("div", { class: "browser-head" },
        h("button", { type: "button", class: "tiny", disabled: listing.parent === null, title: "Parent folder", "aria-label": "Parent folder", onclick: () => browse(listing.parent || "") }, "↑"),
        h("span", {}, `${projectName() || "Project"}/${listing.path}`),
      ),
      h("ul", {},
        listing.entries.map((entry) =>
          h("li", {},
            entry.kind === "folder"
              ? h("button", { type: "button", onclick: () => browse(entry.path) }, h("span", { class: "mark" }, "▸"), entry.name + "/")
              : h("button", { type: "button", "data-file": entry.path, "aria-pressed": String(chosen().includes(entry.path)), onclick: () => toggle(entry.path) },
                  h("span", { class: "mark" }, icon(chosen().includes(entry.path) ? "check" : "plus")), entry.name, h("span", { class: "size" }, size(entry.bytes))),
          ),
        ),
        listing.entries.length ? null : h("li", { class: "empty small" }, "Nothing here."),
      ),
    );
  }

  return {
    node,
    open() {
      node.hidden = !node.hidden;
      if (!node.hidden && !node.childElementCount) browse("");
    },
    paint() {
      for (const button of node.querySelectorAll("button[data-file]")) {
        const on = chosen().includes(button.dataset.file);
        button.setAttribute("aria-pressed", String(on));
        button.querySelector(".mark").replaceChildren(icon(on ? "check" : "plus"));
      }
    },
  };
}

/** What is attached, each with a way to take it off again. */
export const fileChips = (names, remove) => names.map((name) =>
  h("span", { class: "chip" }, name,
    h("button", { type: "button", "aria-label": `Remove ${name}`, onclick: () => remove(name) }, "×")));
