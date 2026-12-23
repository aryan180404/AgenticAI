"use strict";
/* Safe rendering. Everything that came from a model or the web is added as text nodes;
   the page never parses it as markup. */
(function () {
  function el(tag, attributes, ...children) {
    const node = document.createElement(tag);
    for (const [name, value] of Object.entries(attributes || {})) {
      if (value === undefined || value === null || value === false) continue;
      if (name === "class") node.className = value;
      else if (name === "text") node.textContent = value;
      else node.setAttribute(name, value === true ? "" : value);
    }
    for (const child of children.flat()) {
      if (child === undefined || child === null || child === false) continue;
      node.append(child instanceof Node ? child : document.createTextNode(String(child)));
    }
    return node;
  }

  function safeAddress(value) {
    if (typeof value !== "string" || !/^https?:\/\//i.test(value.trim())) return null;
    try {
      const address = new URL(value.trim());
      return address.protocol === "http:" || address.protocol === "https:" ? address.href : null;
    } catch {
      return null;
    }
  }

  function link(address, label) {
    const href = safeAddress(address);
    if (!href) return document.createTextNode(label);
    return el("a", { href, target: "_blank", rel: "noopener noreferrer" }, label);
  }

  /* ---------- structured step output ---------- */

  const WORDS = {
    id: "identifier", ids: "identifiers", url: "link", urls: "links", ux: "user experience",
    ui: "interface", api: "application programming interface", apis: "application programming interfaces",
    mvp: "first release", pm: "product manager", req: "requirement", reqs: "requirements",
    rice: "priority", db: "database", auth: "sign-in",
  };

  const KEYS = { table: "Scores and release phases, worked out by code" };
  const names = {};   // step identifier -> the label shown in the diagram, filled in by the page

  function humanise(key) {
    if (KEYS[key]) return KEYS[key];
    const words = String(key).replace(/[_-]+/g, " ").trim().split(/\s+/)
      .map((word) => WORDS[word.toLowerCase()] || word);
    const text = words.join(" ");
    return text.charAt(0).toUpperCase() + text.slice(1);
  }

  const isObject = (value) => value !== null && typeof value === "object" && !Array.isArray(value);
  const isScalar = (value) => value === null || typeof value !== "object";
  const isEmpty = (value) => value === null || value === undefined || value === "" ||
    (Array.isArray(value) && value.length === 0) || (isObject(value) && Object.keys(value).length === 0);
  const isShortToken = (value) => typeof value === "string" && value.length <= 12 && !/\s/.test(value);

  function formatNumber(value) {
    return Number.isInteger(value) ? String(value) : String(Math.round(value * 100) / 100);
  }

  function token(value, sources) {
    if (value.toLowerCase() === "assumption") return el("span", { class: "chip assumption" }, "Assumption");
    const source = Object.prototype.hasOwnProperty.call(sources, value) ? sources[value] : null;
    if (source && safeAddress(source.url)) {
      const anchor = link(source.url, value);
      anchor.className = "chip source";
      anchor.title = "Source cited (search excerpt): " + (source.title || source.url);
      return anchor;
    }
    return el("span", { class: "chip" }, value);
  }

  function renderScalar(value, key, sources) {
    if (value === null || value === undefined || value === "") return el("span", { class: "none" }, "None");
    if (typeof value === "boolean") return el("span", null, value ? "Yes" : "No");
    if (typeof value === "number") return el("span", { class: "number" }, formatNumber(value));
    const text = String(value);
    if (key === "owner" && Object.prototype.hasOwnProperty.call(names, text)) return el("span", null, names[text]);
    if (safeAddress(text) && !/\s/.test(text.trim())) return link(text, text);
    if (/wireframe/i.test(key || "") || /[|+]-{3,}|[┌└│]/.test(text)) {
      return el("pre", { class: "wireframe", tabindex: "0" }, text);
    }
    if (/^(S\d+|assumption)$/i.test(text)) return token(text, sources);
    return el("span", { class: "prose" }, text);
  }

  function fitsTable(items) {
    if (items.length < 2 || !items.every(isObject)) return false;
    const keys = Object.keys(items[0]);
    if (keys.length < 3 || keys.length > 10) return false;
    return items.every((item) => Object.keys(item).length === keys.length && keys.every((key) => {
      const value = item[key];
      if (Array.isArray(value)) return value.length <= 6 && value.every(isShortToken);
      return isScalar(value) && String(value ?? "").length <= 40;
    }));
  }

  function renderTable(items, sources) {
    const keys = Object.keys(items[0]);
    return el("div", { class: "table-scroll", tabindex: "0" }, el("table", null,
      el("thead", null, el("tr", null, keys.map((key) => el("th", { scope: "col" }, humanise(key))))),
      el("tbody", null, items.map((item) => el("tr", null,
        keys.map((key) => el("td", null, renderValue(item[key], key, sources))))))));
  }

  function renderRecord(item, sources) {
    const idKey = ["id", "identifier", "requirement_id"].find((key) => isScalar(item[key]) && item[key]);
    const nameKey = ["name", "title", "screen", "component", "requirement", "layer"].find(
      (key) => typeof item[key] === "string" && item[key] && item[key].length <= 90);
    const textKey = !nameKey && ["statement", "problem", "risk"].find((key) => typeof item[key] === "string" && item[key]);
    const rest = Object.entries(item).filter(([key]) => ![idKey, nameKey, textKey].includes(key));
    const heading = [idKey && el("span", { class: "record-id" }, item[idKey]),
      nameKey && el("span", null, item[nameKey])].filter(Boolean);
    return el("li", { class: "record" },
      heading.length ? el("p", { class: "record-title" }, heading) : null,
      textKey ? el("p", { class: "record-text" }, item[textKey]) : null,
      rest.length ? renderFields(rest, sources) : null);
  }

  function renderFields(entries, sources) {
    return el("dl", { class: "fields" }, entries.map(([key, value]) =>
      el("div", { class: isScalar(value) && String(value ?? "").length <= 24 ? "field short" : "field" },
        el("dt", null, label(key, value)),
        el("dd", null, renderValue(value, key, sources)))));
  }

  // Research claims carry source identifiers; an empty list means nothing supports the claim.
  function label(key, value) {
    return key === "evidence" && !isEmpty(value) ? "Source cited (search excerpt)" : humanise(key);
  }

  function renderValue(value, key, sources) {
    if (key === "evidence" && isEmpty(value)) return token("assumption", sources);
    if (isEmpty(value)) return el("span", { class: "none" }, "None");
    if (isScalar(value)) return renderScalar(value, key, sources);
    if (Array.isArray(value)) {
      if (value.every(isShortToken)) {
        return el("span", { class: "chips" }, value.map((item) => token(item, sources)));
      }
      if (value.every(isScalar)) {
        return el("ul", { class: "plain" }, value.map((item) => el("li", null, renderScalar(item, key, sources))));
      }
      if (fitsTable(value)) return renderTable(value, sources);
      return el("ul", { class: "records" }, value.map((item) => isObject(item)
        ? renderRecord(item, sources)
        : el("li", { class: "record" }, renderValue(item, key, sources))));
    }
    return renderFields(Object.entries(value), sources);
  }

  /* ---------- a small Markdown reader for the finished plan ---------- */

  const INLINE = new RegExp([
    "(`[^`]+`)",                                                  // 1 code
    "(\\*\\*[^*]+\\*\\*)",                                       // 2 bold
    "(\\[[^\\]\\n]*\\]\\([^()\\s]+\\))",                          // 3 named link
    "(<https?:\\/\\/[^\\s<>]+>)",                                  // 4 link in angle brackets
    "(https?:\\/\\/[^\\s<>()\\[\\]]+[^\\s<>()\\[\\].,;:!?])",         // 5 bare link
    "(\\*[^*\\s][^*]*\\*)",                                         // 6 emphasis with stars
    "((?<![A-Za-z0-9_])_(?!\\s)[^_\\n]+(?<!\\s)_(?![A-Za-z0-9_]))",   // 7 emphasis with underscores
  ].join("|"), "g");

  function inline(text) {
    const parts = [];
    let last = 0;
    for (const match of text.matchAll(INLINE)) {
      if (match.index > last) parts.push(text.slice(last, match.index));
      const found = match[0];
      if (match[1]) parts.push(el("code", null, found.slice(1, -1)));
      else if (match[2]) parts.push(el("strong", null, inline(found.slice(2, -2))));
      else if (match[3]) {
        const split = found.indexOf("](");
        parts.push(link(found.slice(split + 2, -1), found.slice(1, split)));
      } else if (match[4]) parts.push(link(found.slice(1, -1), found.slice(1, -1)));
      else if (match[5]) parts.push(link(found, found));
      else parts.push(el("em", null, inline(found.slice(1, -1))));
      last = match.index + found.length;
    }
    if (last < text.length) parts.push(text.slice(last));
    return parts;
  }

  const ITEM = /^(\s*)([-*+]|\d+[.)])\s+(.*)$/;
  const cells = (line) => line.trim().replace(/^\||\|$/g, "").split(/(?<!\\)\|/)
    .map((cell) => cell.trim().replace(/\\\|/g, "|"));

  function markdown(source) {
    const lines = String(source).replace(/\r\n?/g, "\n").split("\n");
    const output = document.createDocumentFragment();
    let i = 0;
    while (i < lines.length) {
      const line = lines[i];
      const heading = line.match(/^(#{1,6})\s+(.*)$/);
      if (!line.trim()) i += 1;
      else if (/^\s*```/.test(line)) {
        const block = [];
        for (i += 1; i < lines.length && !/^\s*```/.test(lines[i]); i += 1) block.push(lines[i]);
        i += 1;
        output.append(el("pre", { class: "wireframe", tabindex: "0" }, block.join("\n")));
      } else if (heading) {
        output.append(el("h" + Math.min(6, heading[1].length + 2), null, inline(heading[2])));
        i += 1;
      } else if (/^\s*([-*_])(\s*\1){2,}\s*$/.test(line)) {
        output.append(el("hr"));
        i += 1;
      } else if (line.trim().startsWith("|") && /^\s*\|[\s:|-]+\|?\s*$/.test(lines[i + 1] || "")) {
        const head = cells(line);
        const rows = [];
        for (i += 2; i < lines.length && lines[i].trim().startsWith("|"); i += 1) rows.push(cells(lines[i]));
        output.append(el("div", { class: "table-scroll", tabindex: "0" }, el("table", null,
          el("thead", null, el("tr", null, head.map((cell) => el("th", { scope: "col" }, inline(cell))))),
          el("tbody", null, rows.map((row) => el("tr", null, row.map((cell) => el("td", null, inline(cell)))))))));
      } else if (ITEM.test(line)) {
        const stack = [];
        for (; i < lines.length; i += 1) {
          const match = lines[i].match(ITEM);
          if (!match) {
            if (/^\s{2,}\S/.test(lines[i]) && stack.length) {
              const item = stack[stack.length - 1].list.lastElementChild;
              const more = lines[i].trim();
              if (more.startsWith(">")) item.append(el("blockquote", null, inline(more.replace(/^>\s?/, ""))));
              else item.append(" ", ...inline(more));
              continue;
            }
            break;
          }
          const indent = match[1].length;
          const tag = /\d/.test(match[2]) ? "ol" : "ul";
          while (stack.length > 1 && indent < stack[stack.length - 1].indent) stack.pop();
          let top = stack[stack.length - 1];
          if (!top || indent > top.indent) {
            const list = el(tag);
            if (top) top.list.lastElementChild.append(list);
            else output.append(list);
            top = { indent, list };
            stack.push(top);
          }
          top.list.append(el("li", null, inline(match[3])));
        }
      } else if (/^\s*>/.test(line)) {
        const quoted = [];
        for (; i < lines.length && /^\s*>/.test(lines[i]); i += 1) quoted.push(lines[i].replace(/^\s*>\s?/, ""));
        output.append(el("blockquote", null, inline(quoted.join(" "))));
      } else {
        const paragraph = [line.trim()];
        for (i += 1; i < lines.length && lines[i].trim() &&
          !/^(#{1,6}\s|\s*```|\s*>|\s*\|)/.test(lines[i]) && !ITEM.test(lines[i]); i += 1) {
          paragraph.push(lines[i].trim());
        }
        output.append(el("p", null, inline(paragraph.join(" "))));
      }
    }
    return output;
  }

  window.Render = { el, link, safeAddress, humanise, value: renderValue, markdown, names, isObject, isEmpty };
})();
