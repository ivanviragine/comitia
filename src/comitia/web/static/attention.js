/** The tab's title, and a word when something finishes while the person is somewhere else. */
import {h, icon} from "./ui.js";

const PRODUCT = "comitia";
let name = "", waiting = 0, project = "", mark = "";

function paint() {
  document.title = (mark || (waiting ? `(${waiting}) ` : "")) + [name, PRODUCT, project].filter(Boolean).join(" · ");
}

export const setPage = (text) => { name = text; paint(); };
export const setWaiting = (count) => { waiting = count; paint(); };
export const setProject = (text) => { project = text; paint(); };

document.addEventListener("visibilitychange", () => {
  if (document.hidden) return;
  mark = "";
  paint();
});

/** `text` never holds private words. It can appear on a locked screen. */
export function announce(text) {
  if (!document.hidden) return;
  mark = "● ";
  paint();
  if (window.Notification?.permission !== "granted") return;
  const note = new Notification(PRODUCT, { body: text, tag: location.hash });
  note.onclick = () => { window.focus(); note.close(); };
}

/** Offered only where it can still be granted, next to something worth waiting for. */
export function notifyButton() {
  if (window.Notification?.permission !== "default") return null;
  const button = h("button", { type: "button", class: "ghost tiny", onclick: async () => {
    await Notification.requestPermission();
    button.remove();
  } }, icon("bell"), "Notify me");
  return button;
}
