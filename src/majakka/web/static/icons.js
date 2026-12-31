// Fields for the name of an icon, with suggestions: every input called "icon" in the element with
// data-icon-sources, which also has .icon-list. See core/links.py.
// drawer.js calls this for the contents of each drawer.
window.majakka.setUpIcons = (place) => {
  const root = place.querySelector("[data-icon-sources]");
  if (!root) return;
  // The prefixes, see ICON_SOURCES in core/links.py: {title, names, icon, mono}.
  const sources = JSON.parse(root.dataset.iconSources);
  // Icons that users pasted or uploaded: name -> {url, mono}. See core/my_icons.py.
  const mine = sources.my?.known ?? {};
  const MOST = 40; // suggestions
  const parse = (tag) => {
    const found = tag.match(/^([a-z]+)-([a-z0-9-]+)(?:\.(svg|png|webp))?$/);
    const [, prefix, name, extension] = found ?? [];
    return sources[prefix] && (prefix === "sh" || !extension) ? { source: sources[prefix], name, extension } : null;
  };
  // As _link_icon.html draws it. onerror: there is no such icon, or no internet.
  const draw = (tag, onerror) => {
    const { source, name, extension } = parse(tag);
    const own = source === sources.my ? mine[name] : null;
    const url = own ? own.url : source.icon.replaceAll("{name}", name).replaceAll("{extension}", extension ?? "png");
    const image = new Image();
    image.className = "link-icon";
    image.alt = "";
    if (onerror) image.onerror = onerror;
    image.src = url;
    if (!(own ? own.mono : source.mono)) return image;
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
    else if (tag.startsWith("my-") && !mine[tag.slice(3)]) complain("Not found");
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
    prefix === "my" ? Promise.resolve(Object.keys(mine).map((name) => ({ name, words: "" }))) :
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

  const list = root.querySelector(".icon-list");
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
    if (!lists[prefix] && prefix !== "my") show(input, say("Loading the names..."));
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

  const isIcon = (el) => el.name === "icon" || "icon" in el.dataset;
  // A field filled in by a script, such as the dialog of a link widget: its icon, without suggestions.
  root.addEventListener("icon:show", (e) => isIcon(e.target) && preview(e.target));
  let typing;
  root.addEventListener("input", (e) => {
    if (!isIcon(e.target)) return;
    clearTimeout(typing);
    typing = setTimeout(() => {
      preview(e.target);
      suggest(e.target);
    }, 200);
  });
  root.addEventListener("focusin", (e) => {
    if (isIcon(e.target) && !parse(clean(e.target))) suggest(e.target);
  });
  root.addEventListener("focusout", (e) => {
    if (!isIcon(e.target)) return;
    close();
    clearTimeout(typing);
    setTimeout(preview, 0, e.target); // when it does not have the focus any more
  });
  root.addEventListener("keydown", (e) => {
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
  root.querySelectorAll("[name=icon], [data-icon]").forEach((input) => input.value && preview(input));

  // An SVG of one's own, pasted into the field or uploaded: Majakka keeps it as my-<name>.
  const csrf = root.querySelector("[name=csrf]")?.value ?? "";
  const keep = async (input, form) => {
    const note = input.closest(".field").querySelector(".icon-note");
    const upload = input.closest(".field").querySelector(".icon-upload");
    if (upload) upload.ariaBusy = "true";
    form.set("csrf", csrf);
    note.textContent = "Saving the icon...";
    try {
      const response = await fetch("/icons/my", { method: "POST", body: form });
      const answer = response.headers.get("content-type")?.includes("json") ? await response.json() : {};
      if (!response.ok) throw new Error(answer.detail ?? `HTTP ${response.status}`);
      mine[answer.tag.slice(3)] = { url: answer.url, mono: answer.mono };
      input.value = answer.tag;
      input.dispatchEvent(new Event("change", { bubbles: true }));
      close();
      preview(input);
    } catch (error) {
      note.textContent = error.message;
    } finally {
      if (upload) upload.ariaBusy = null;
    }
  };
  // A remark ends at its first -->: with .*? there are many ways to split a text that has a lot of
  // them, and trying them all freezes the page.
  const isSvg = (text) => /^\s*(<\?xml[^>]*>\s*)?(<!--(?:(?!-->)[\s\S])*-->\s*)*<svg[\s>]/i.test(text);
  root.addEventListener("paste", (e) => {
    if (!isIcon(e.target)) return;
    const text = e.clipboardData?.getData("text/plain") ?? "";
    if (!isSvg(text)) return;
    e.preventDefault();
    const form = new FormData();
    form.set("svg", text);
    keep(e.target, form);
  });
  root.addEventListener("click", (e) => {
    const button = e.target.closest(".icon-upload");
    if (button) button.closest(".field").querySelector(".icon-file").click();
  });
  root.addEventListener("change", (e) => {
    if (!e.target.matches(".icon-file") || !e.target.files.length) return;
    const field = e.target.closest(".field");
    const form = new FormData();
    form.set("file", e.target.files[0]);
    e.target.value = "";
    keep(field.querySelector("[name=icon], [data-icon]"), form);
  });
};
window.majakka.setUpIcons(document);
