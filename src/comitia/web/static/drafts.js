/**
 * Unfinished words. They survive leaving a page and reloading it, in this tab only.
 * The token changes with every `comitia ui`, so one server never restores another's text.
 */
import {TOKEN} from "./api.js";

const memory = new Map();

export function draft(...parts) {
  const key = "comitia.draft." + JSON.stringify([TOKEN.slice(0, 8), ...parts]);
  return {
    read() {
      try {
        const saved = JSON.parse(sessionStorage.getItem(key));
        if (saved !== null) return saved;
      } catch { /* Storage may be blocked or damaged. */ }
      return memory.get(key) ?? null;
    },
    save(value) {
      memory.set(key, value);
      try { sessionStorage.setItem(key, JSON.stringify(value)); } catch { /* Kept until the page reloads. */ }
    },
    clear() {
      memory.delete(key);
      try { sessionStorage.removeItem(key); } catch { /* Nothing was stored. */ }
    },
  };
}
