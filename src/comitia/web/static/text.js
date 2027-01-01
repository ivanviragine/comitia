/**
 * Readable text from a model, a person or a file. Markdown becomes plain elements built
 * with `h()`. Nothing here parses HTML, so a tag in the text stays visible as text.
 */
import {h} from "./ui.js";

const LONGEST = 200_000;
const DEEPEST = 6;
const MARKED = /^ {0,3}(#{1,6} |[-*+] |\d{1,3}[.)] |>|```|~~~|\|.+\|)|\*\*[^\s*]|`[^`\n]+`|\]\(https?:/m;

const FENCE = /^ {0,3}(```+|~~~+)/;
const HEADING = /^ {0,3}(#{1,6}) +(.*?)[ #]*$/;
const RULE = /^ {0,3}([-*_])( *\1){2,} *$/;
const ITEM = /^( *)([-*+]|\d{1,3}[.)]) +(.*)$/;
const DIVIDER = /^ *\|? *:?-{2,}:? *(\| *:?-{2,}:? *)*\|? *$/;

const INLINE = new RegExp([
  "(`+)(.+?)\\1(?!`)",
  "\\*\\*(?=\\S)(.+?)(?<=\\S)\\*\\*",
  "(?<![\\w*])\\*(?=[^\\s*])([^*\\n]+?)(?<=\\S)\\*(?![\\w*])",
  "(?<!\\w)_(?=[^\\s_])([^_\\n]+?)(?<=\\S)_(?!\\w)",
  "\\[([^\\]\\n]+)\\]\\((https?://[^\\s()<>]+)\\)",
].join("|"), "s");

function link(text, address) {
  const source = `[${text}](${address})`;
  let url;
  try { url = new URL(address); } catch { return source; }
  if (url.username || url.password) return source;
  // The words come from a model. Name the site they lead to.
  return [
    h("a", { href: url.href, target: "_blank", rel: "noreferrer noopener", title: url.href }, text),
    text.includes(url.host) ? null : h("span", { class: "hint" }, ` (${url.host})`),
  ];
}

function inline(text, depth = 0) {
  const out = [];
  let rest = text;
  while (rest) {
    const match = depth < DEEPEST ? INLINE.exec(rest) : null;
    if (!match) { out.push(rest); break; }
    if (match.index) out.push(rest.slice(0, match.index));
    const [whole, , code, bold, star, under, label, address] = match;
    if (code !== undefined) out.push(h("code", {}, code));
    else if (bold !== undefined) out.push(h("strong", {}, inline(bold, depth + 1)));
    else if (star !== undefined || under !== undefined) out.push(h("em", {}, inline(star ?? under, depth + 1)));
    else out.push(link(label, address));
    rest = rest.slice(match.index + whole.length);
  }
  return out;
}

const cells = (line) => line.trim().replace(/^\||\|$/g, "").split("|").map((cell) => cell.trim());

function starts(lines, i) {
  const line = lines[i];
  return FENCE.test(line) || HEADING.test(line) || RULE.test(line) || ITEM.test(line) || /^ {0,3}>/.test(line)
    || (line.includes("|") && DIVIDER.test(lines[i + 1] || "") && lines[i + 1].includes("|"));
}

function blocks(lines, depth = 0) {
  const out = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim()) { i += 1; continue; }
    const fence = FENCE.exec(line);
    if (fence) {
      const body = [];
      for (i += 1; i < lines.length && !lines[i].trim().startsWith(fence[1]); i += 1) body.push(lines[i]);
      i += 1;
      out.push(h("pre", { tabindex: 0 }, h("code", {}, body.join("\n"))));
      continue;
    }
    const heading = HEADING.exec(line);
    if (heading) {
      // The page already has a title and section names, so these start below them.
      out.push(h(heading[1].length < 3 ? "h3" : "h4", {}, inline(heading[2])));
      i += 1;
      continue;
    }
    if (RULE.test(line)) { out.push(h("hr", {})); i += 1; continue; }
    if (depth < DEEPEST && /^ {0,3}>/.test(line)) {
      const quoted = [];
      for (; i < lines.length && /^ {0,3}>/.test(lines[i]); i += 1) quoted.push(lines[i].replace(/^ {0,3}> ?/, ""));
      out.push(h("blockquote", {}, blocks(quoted, depth + 1)));
      continue;
    }
    const first = depth < DEEPEST ? ITEM.exec(line) : null;
    if (first) {
      const ordered = /\d/.test(first[2]);
      const items = [];
      while (i < lines.length) {
        const item = ITEM.exec(lines[i]);
        if (!item || item[1].length > first[1].length + 1 || /\d/.test(item[2]) !== ordered) break;
        const body = [item[3]];
        for (i += 1; i < lines.length; i += 1) {
          const next = lines[i];
          const deeper = /^ */.exec(next)[0].length > first[1].length;
          if (next.trim() ? !deeper : !/^ +\S/.test(lines[i + 1] || "") || ITEM.exec(lines[i + 1])?.[1].length <= first[1].length) break;
          body.push(next);
        }
        const margin = Math.min(...body.slice(1).filter((l) => l.trim()).map((l) => /^ */.exec(l)[0].length));
        items.push([body[0], ...body.slice(1).map((l) => l.slice(margin))]);
        // One blank line can separate items of the same list.
        if (!(lines[i] || "").trim() && ITEM.exec(lines[i + 1] || "")) i += 1;
      }
      out.push(h(ordered ? "ol" : "ul", { start: ordered ? parseInt(first[2], 10) : null }, items.map((body) => {
        const inside = blocks(body, depth + 1);
        // A one-paragraph item reads as a line, without a paragraph's spacing.
        const lead = inside[0]?.tagName === "P" ? [...inside[0].childNodes] : inside.slice(0, 1);
        return h("li", {}, lead, inside.slice(1));
      })));
      continue;
    }
    if (line.includes("|") && DIVIDER.test(lines[i + 1] || "") && lines[i + 1].includes("|")) {
      const top = cells(line);
      const rows = [];
      for (i += 2; i < lines.length && lines[i].includes("|"); i += 1) rows.push(cells(lines[i]));
      out.push(h("div", { class: "table" }, h("table", {},
        h("thead", {}, h("tr", {}, top.map((cell) => h("th", {}, inline(cell))))),
        h("tbody", {}, rows.map((row) => h("tr", {}, row.map((cell) => h("td", {}, inline(cell)))))))));
      continue;
    }
    const words = [line];
    for (i += 1; i < lines.length && lines[i].trim() && !starts(lines, i); i += 1) words.push(lines[i]);
    out.push(h("p", {}, inline(words.join("\n"))));
  }
  return out;
}

export const hasMarkdown = (value) => typeof value === "string" && value.length <= LONGEST && MARKED.test(value);

/** Plain text keeps its exact line breaks. Only text that uses Markdown is laid out. */
export function prose(value) {
  if (!hasMarkdown(value)) return h("div", { class: "prose" }, value);
  return h("div", { class: "prose rich" }, blocks(value.replaceAll("\r\n", "\n").replaceAll("\t", "    ").split("\n")));
}
