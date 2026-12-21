// The page to edit a Links panel: add, move and remove links.
(() => {
  const rows = document.getElementById("link-rows");
  const add = () => {
    rows.append(document.getElementById("link-row").content.cloneNode(true));
    rows.lastElementChild.querySelector("input").focus();
  };
  // ---------------------------------------------------------------- icons
  // The prefixes, see ICON_SOURCES in core/links.py: {title, names, icon, mono}.
  const sources = JSON.parse(document.getElementById("links-form").dataset.sources);
  const MOST = 40; // suggestions
  const parse = (tag) => {
    const found = tag.match(/^([a-z]+)-([a-z0-9-]+)(?:\.(svg|png|webp))?$/);
    const [, prefix, name, extension] = found ?? [];
    return sources[prefix] && (prefix === "sh" || !extension) ? { source: sources[prefix], name, extension } : null;
  };
  // As _link_icon.html draws it. onerror: there is no such icon, or no internet.
  const draw = (tag, onerror) => {
    const { source, name, extension } = parse(tag);
    const url = source.icon.replaceAll("{name}", name).replaceAll("{extension}", extension ?? "png");
    const image = new Image();
    image.className = "link-icon";
    image.alt = "";
    if (onerror) image.onerror = onerror;
    image.src = url;
    if (!source.mono) return image;
    const shape = document.createElement("span");
    shape.className = "link-icon mono";
    shape.style.setProperty("--icon", `url("${url}")`);
    return shape;
  };
  const clean = (input) => input.value.trim().toLowerCase();
  // Show the icon next to its name, or say that there is none, but not while someone is typing.
  const preview = (input) => {
    const field = input.closest(".field");
    const place = field.querySelector(".icon-preview");
    const note = field.querySelector(".icon-note");
    const tag = clean(input);
    const complain = (text) => {
      place.replaceChildren();
      note.textContent = document.activeElement === input ? "" : text;
    };
    note.textContent = "";
    if (!tag) place.replaceChildren();
    else if (!parse(tag)) complain("Not an icon name");
    else place.replaceChildren(draw(tag, () => clean(input) === tag && complain("Not found")));
  };

  // The names of a source, with other words to find them by: [{name, words, extensions}].
  const readers = {
    mdi: (all) => all.filter((i) => !i.deprecated).map((i) => ({ name: i.name, words: [...i.aliases, ...i.tags] })),
    si: (all) => all.map((i) => ({ name: i.slug, words: [i.title, ...(i.aliases?.aka ?? [])] })),
    sh: (all) => all.flatMap((i) => {
      const extensions = ["PNG", "SVG", "WebP"].filter((e) => i[e] === "Yes").map((e) => e.toLowerCase());
      const names = [i.Reference, ...["Light", "Dark"].filter((v) => i[v] === "Yes").map((v) => `${i.Reference}-${v.toLowerCase()}`)];
      return names.map((name) => ({ name, words: [i.Name, i.Tags ?? ""], extensions }));
    }),
  };
  const lists = {};
  const namesOf = (prefix) =>
    (lists[prefix] ??= fetch(sources[prefix].names)
      .then((r) => (r.ok ? r.json() : Promise.reject(new Error(`HTTP ${r.status}`))))
      .then((all) => readers[prefix](all).map((i) => ({ ...i, words: i.words.join(" ").toLowerCase() })))
      .catch((error) => {
        delete lists[prefix]; // try again with the next letter
        throw error;
      }));
  // Names that start with what was typed, then those that have it, then those with it in other words.
  const search = (names, typed) => {
    const wanted = typed.split(/[\s-]+/).filter(Boolean);
    const rank = ({ name, words }) => {
      if (name === typed) return 0;
      if (typed && name.startsWith(typed)) return 1;
      const parts = name.split("-");
      if (wanted.every((w) => parts.some((p) => p.startsWith(w)))) return 2;
      if (wanted.every((w) => name.includes(w))) return 3;
      return wanted.every((w) => name.includes(w) || words.includes(w)) ? 4 : 5;
    };
    return names
      .map((i) => [rank(i), i])
      .filter(([r]) => r < 5)
      .sort(([a, x], [b, y]) => a - b || (a > 0 && a < 4 ? x.name.length - y.name.length : 0) || x.name.localeCompare(y.name))
      .slice(0, MOST)
      .map(([, i]) => i);
  };

  const list = document.getElementById("icon-list");
  let current = null; // the field that the list is for
  const close = () => {
    list.hidden = true;
    current?.setAttribute("aria-expanded", "false");
    current?.removeAttribute("aria-activedescendant");
    current = null;
  };
  const activate = (option) => {
    list.querySelector("[aria-selected=true]")?.setAttribute("aria-selected", "false");
    option.setAttribute("aria-selected", "true");
    option.scrollIntoView({ block: "nearest" });
    current.setAttribute("aria-activedescendant", option.id);
  };
  const show = (input, contents) => {
    if (current && current !== input) close();
    current = input;
    input.closest(".field").append(list);
    input.setAttribute("aria-expanded", "true");
    input.removeAttribute("aria-activedescendant");
    list.replaceChildren(...contents);
    list.scrollTop = 0;
    list.hidden = false;
  };
  const option = (number, value, text, icon) => {
    const el = document.createElement("div");
    el.id = `icon-${number}`;
    el.setAttribute("role", "option");
    el.setAttribute("aria-selected", "false");
    el.dataset.value = value;
    const name = document.createElement("span");
    name.textContent = value;
    el.append(...(icon ? [icon] : []), name);
    if (text) {
      const small = document.createElement("small");
      small.textContent = text;
      el.append(small);
    }
    return el;
  };
  const say = (text) => {
    const p = document.createElement("p");
    p.className = "muted";
    p.textContent = text;
    return [p];
  };
  const suggest = async (input) => {
    const typed = clean(input);
    const prefix = Object.keys(sources).find((p) => typed.startsWith(`${p}-`));
    if (!prefix) {
      // Not chosen yet where to look: offer the prefixes, before what was typed.
      const partly = Object.entries(sources).filter(([p]) => p.startsWith(typed));
      const word = partly.length ? "" : typed.replace(/[^a-z0-9-]+/g, "-").replace(/^-+/, "");
      const shown = partly.length ? partly : Object.entries(sources);
      show(input, shown.map(([p, s], n) => option(n, `${p}-${word}`, s.title)));
      return;
    }
    if (!lists[prefix]) show(input, say("Loading the names..."));
    let names;
    try {
      names = await namesOf(prefix);
    } catch {
      if (document.activeElement === input && clean(input) === typed) {
        show(input, say("The list of icons could not be loaded. You can still enter a name."));
      }
      return;
    }
    if (document.activeElement !== input || clean(input) !== typed) return; // changed meanwhile
    let [, word, extension] = typed.slice(prefix.length + 1).match(/^(.*?)(?:\.([a-z]*))?$/);
    if (prefix !== "sh") extension = undefined;
    // Without an extension it is the png version, or the first one that there is.
    const usable = names.filter((i) => !extension || i.extensions.some((e) => e.startsWith(extension)));
    const found = search(usable, word).map((i, n) => {
      const given = extension ? i.extensions.find((e) => e.startsWith(extension)) : i.extensions?.includes("png") ? "" : i.extensions?.[0];
      const tag = `${prefix}-${i.name}${given ? `.${given}` : ""}`;
      return parse(tag) ? option(n, tag, "", draw(tag)) : null;
    }).filter(Boolean);
    show(input, found.length ? found : say("No matching icons."));
  };
  const pick = (value) => {
    const input = current;
    input.value = value;
    preview(input);
    if (parse(value) && list.querySelector(".link-icon")) close();
    else suggest(input); // it was only a prefix
  };

  const isIcon = (el) => el.name === "icon";
  let typing;
  rows.addEventListener("input", (e) => {
    if (!isIcon(e.target)) return;
    clearTimeout(typing);
    typing = setTimeout(() => {
      preview(e.target);
      suggest(e.target);
    }, 200);
  });
  rows.addEventListener("focusin", (e) => {
    if (isIcon(e.target) && !parse(clean(e.target))) suggest(e.target);
  });
  rows.addEventListener("focusout", (e) => {
    if (!isIcon(e.target)) return;
    close();
    clearTimeout(typing);
    setTimeout(preview, 0, e.target); // when it does not have the focus any more
  });
  rows.addEventListener("keydown", (e) => {
    if (!isIcon(e.target)) return;
    const options = [...list.querySelectorAll("[role=option]")];
    const at = options.findIndex((o) => o.getAttribute("aria-selected") === "true");
    const step = { ArrowDown: 1, ArrowUp: -1 }[e.key];
    if (step && list.hidden) suggest(e.target);
    else if (step && options.length) activate(options[at < 0 && step < 0 ? options.length - 1 : (at + step + options.length) % options.length]);
    else if (e.key === "Enter" && !list.hidden && at >= 0) pick(options[at].dataset.value);
    else if (e.key === "Escape" && !list.hidden) close();
    else return;
    e.preventDefault();
  });
  list.addEventListener("pointerdown", (e) => e.preventDefault()); // the field keeps the focus
  list.addEventListener("click", (e) => {
    const chosen = e.target.closest("[role=option]");
    if (chosen) pick(chosen.dataset.value);
  });
  rows.querySelectorAll("[name=icon]").forEach((input) => input.value && preview(input));

  // majakka.js runs after this file.
  document.addEventListener("DOMContentLoaded", () => window.majakka.sortable(rows, "[data-move-link]"));
  document.getElementById("add-link").addEventListener("click", add);
  rows.addEventListener("click", (e) => {
    const row = e.target.closest(".link-row");
    if (!e.target.closest("[data-remove]")) return;
    const next = row.nextElementSibling ?? row.previousElementSibling;
    if (row.contains(list)) rows.after(list);
    row.remove();
    if (next) next.querySelector("input").focus();
    else add();
  });
})();
