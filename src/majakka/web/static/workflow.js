// The workflow editor, on a page of its own. Actions and conditions are added from a dialog, and are rows
// to drag into order. The one that is selected has its fields in the panel beside them, for values or
// for the variables of the workflow. A variable is chosen from the list that opens while someone types.
// The name, the variables and what starts it are in a drawer of the page. See core/workflow_spec.py for what is saved.
// drawer.js calls setUpWorkflow for each drawer that it shows, for the form before a run.
(() => {
  // Text goes in as text: names come from plugins and users.
  const html = (tag, className = "", text = "") => {
    const el = document.createElement(tag);
    if (className) el.className = className;
    if (text) el.textContent = text;
    return el;
  };
  const button = (text, label, onClick, className = "secondary") => {
    const el = html("button", className, text);
    el.type = "button";
    el.title = label;
    el.setAttribute("aria-label", label);
    el.addEventListener("click", onClick);
    return el;
  };
  const options = (select, pairs, value) => {
    select.replaceChildren(...pairs.map(([v, text]) => new Option(text, v)));
    // What was chosen before stays, also if it is gone.
    if (value && !pairs.some(([v]) => v === value)) select.append(new Option(`${value} (not available)`, value));
    select.value = value ?? pairs[0]?.[0] ?? "";
  };
  const WHOLE = /^\{\{\s*([a-z][a-z0-9_.]*)\s*\}\}$/;
  const refOf = (value) => (typeof value === "string" ? (value.trim().match(WHOLE)?.[1] ?? "") : "");
  const token = (ref) => `{{${ref}}}`;

  // ---------------------------------------------------------------- suggestions
  const asked = new Map(); // address -> the promise of its values
  const fetchValues = ({ plugin, action, field, hosts }) => {
    const query = new URLSearchParams({ plugin, action, field });
    for (const id of hosts) query.append("host", id);
    const address = `/workflows/suggestions?${query}`;
    if (!asked.has(address)) {
      asked.set(address, fetch(address).then((r) => (r.ok && !r.redirected ? r.json() : [])).catch(() => []));
      setTimeout(() => asked.delete(address), 30_000); // it may have changed by then
    }
    return asked.get(address);
  };

  // One list for all fields, below the one that has the focus.
  const list = html("div", "icon-list suggest-list");
  list.setAttribute("role", "listbox");
  list.setAttribute("aria-label", "Suggestions");
  list.id = "suggest-list";
  list.hidden = true;
  let current = null; // {input, pick}
  const close = () => {
    list.hidden = true;
    current?.input.setAttribute("aria-expanded", "false");
    current?.input.removeAttribute("aria-activedescendant");
    current = null;
  };
  const show = (input, items, pick) => {
    if (current && current.input !== input) close();
    if (!items.length) return close();
    current = { input, pick };
    list.replaceChildren(
      ...items.slice(0, 60).map(({ value, label }, number) => {
        const el = html("div");
        el.id = `suggest-${number}`;
        el.setAttribute("role", "option");
        el.setAttribute("aria-selected", "false");
        el.dataset.value = value;
        el.append(html("span", WHOLE.test(value) ? "chip" : "", value));
        if (label) el.append(html("small", "", label));
        return el;
      }),
    );
    input.closest(".field").append(list);
    input.setAttribute("aria-expanded", "true");
    list.scrollTop = 0;
    list.hidden = false;
  };
  list.addEventListener("pointerdown", (e) => e.preventDefault()); // the field keeps the focus
  list.addEventListener("click", (e) => {
    const chosen = e.target.closest("[role=option]");
    if (chosen) choose(chosen.dataset.value);
  });
  const choose = (value) => {
    const { pick } = current;
    close();
    pick(value);
  };
  const onKey = (e) => {
    if (list.hidden || current?.input !== e.currentTarget) return false;
    const all = [...list.children];
    const at = all.findIndex((o) => o.getAttribute("aria-selected") === "true");
    const step = { ArrowDown: 1, ArrowUp: -1 }[e.key];
    if (step) {
      const next = all[at < 0 && step < 0 ? all.length - 1 : (at + step + all.length) % all.length];
      all[at]?.setAttribute("aria-selected", "false");
      next.setAttribute("aria-selected", "true");
      next.scrollIntoView({ block: "nearest" });
      e.currentTarget.setAttribute("aria-activedescendant", next.id);
    } else if (e.key === "Enter" && at >= 0) choose(all[at].dataset.value);
    else if (e.key === "Escape") close();
    else return false;
    e.preventDefault();
    return true;
  };

  // Suggestions for a text field. `variables()`: [{value: "{{name}}", label}]. `values()`: a promise of
  // others, that come before the variables with `valuesFirst`. `several`: values separated by commas,
  // each with suggestions.
  const suggest = (input, { variables = () => [], values = async () => [], several = false, valuesFirst = false }) => {
    input.setAttribute("role", "combobox");
    input.setAttribute("aria-autocomplete", "list");
    input.setAttribute("aria-expanded", "false");
    input.setAttribute("aria-controls", list.id);
    input.autocomplete = "off";
    // The part that is being typed: [where it starts, where it ends, what it is].
    const part = () => {
      const caret = input.selectionStart ?? input.value.length;
      const before = input.value.slice(0, caret);
      const open = before.match(/\{\{\s*([a-z0-9_.]*)$/);
      if (open) return { from: open.index, to: caret, typed: open[1], variable: true };
      if (!several) return { from: 0, to: input.value.length, typed: input.value.trim() };
      const from = before.lastIndexOf(",") + 1;
      const next = input.value.indexOf(",", caret);
      const to = next < 0 ? input.value.length : next;
      return { from, to, typed: input.value.slice(from, to).trim() };
    };
    const lines = input.tagName === "TEXTAREA"; // its arrow keys go from line to line
    const look = async (all = false) => {
      const { typed, variable } = part();
      if (lines && !variable) return close();
      const wanted = all || WHOLE.test(typed) ? "" : typed.toLowerCase();
      const fits = ({ value, label }) => `${value} ${label ?? ""}`.toLowerCase().includes(wanted);
      const draw = (others) => {
        const [vars, rest] = [variables().filter(fits), variable ? [] : others.filter(fits)];
        const found = valuesFirst ? [...rest, ...vars] : [...vars, ...rest];
        const only = found.length === 1 && found[0].value === typed;
        show(input, only ? [] : found, pick);
      };
      draw([]);
      if (variable) return;
      const others = await values();
      if (document.activeElement === input && part().typed === typed) draw(others);
    };
    const pick = (value) => {
      const { from, to } = part();
      const space = several && from && !WHOLE.test(input.value.slice(from, to)) ? " " : "";
      const lead = part().variable ? "" : space;
      input.setRangeText(lead + value, from, to, "end");
      input.dispatchEvent(new Event("input", { bubbles: true }));
      close();
    };
    input.addEventListener("focus", () => look());
    input.addEventListener("click", () => list.hidden && look());
    input.addEventListener("input", (e) => e.isTrusted && look());
    input.addEventListener("blur", close);
    input.addEventListener("keydown", (e) => {
      if (!onKey(e) && e.key === "ArrowDown" && !lines) {
        e.preventDefault();
        look(true);
      }
    });
  };

  // ---------------------------------------------------------------- the editor
  const setUpEditor = (source) => {
    const data = JSON.parse(source.textContent);
    const form = document.getElementById("workflow-form");
    const board = document.getElementById("steps");
    const settings = document.getElementById("workflow-settings");
    const varList = document.getElementById("variables");
    const triggerList = document.getElementById("triggers");
    const steps = new Map(); // <li> -> step
    const hostNames = Object.fromEntries(data.all_hosts.map((h) => [h.id, h.name]));
    const elements = () => [...board.querySelectorAll("li.step")]; // in the order in which they are read
    const inOrder = () => elements().map((li) => steps.get(li));
    // What has fields: the step itself, and before it the checks in its condition.
    const partsOf = (step) => [...(step.condition?.checks() ?? []), step];
    const same = (a, b) => JSON.stringify([...a].sort()) === JSON.stringify([...b].sort());
    let ids = 0;
    // Conditions name steps by their ids, so one that was used is not used again.
    let lastStep = 0;
    const newStepId = () => `s${(lastStep += 1)}`;
    const noteId = (id) => (lastStep = Math.max(lastStep, Number(id?.slice(1)) || 0));

    // -------------------------------------------------------------- variables
    const TYPES = { text: "Text", number: "Number", bool: "Yes or no", select: "One of a list", host: "Host", hosts: "Hosts" };
    let variables = []; // {el, get()}, in order
    // What is in a list of a plugin, as it was when the page opened: [{value, label}].
    const inList = (source) => data.lists.find((l) => l.source === source)?.values ?? [];
    const known = () => variables.map((v) => v.get()).filter((v) => /^[a-z][a-z0-9_]{0,31}$/.test(v.name));
    const aboutVar = (v) => v.label || TYPES[v.type];
    // Those that fit a field, as suggestions. `kind`: that of the field.
    const fitting = (kind, usesHosts = false) => {
      const found = [];
      for (const v of known()) {
        const fits = { bool: ["bool"], number: ["number", "text", "select"], hosts: ["host", "hosts"], select: ["select", "text"] }[kind];
        if (!fits || fits.includes(v.type)) found.push({ value: token(v.name), label: aboutVar(v) });
        if (v.type === "host" && kind === "text") found.push({ value: token(`${v.name}.address`), label: `Address of ${v.label || v.name}` });
      }
      if (usesHosts && kind === "text") {
        found.push({ value: token("this_host.name"), label: "The host it runs on" }, { value: token("this_host.address"), label: "Its address" });
      }
      return found;
    };
    // Where a variable is used, for the suggestions of its value: the same as those of that field.
    const usedBy = (name) => {
      for (const step of inOrder().flatMap(partsOf)) {
        const field = step.fields?.find((f) => f.def.suggest && refOf(f.get()) === name);
        if (field) return { step, field };
      }
      return null;
    };
    const chosenHosts = (step) => (step.hosts?.get() ?? []).flatMap((id) => {
      const ref = refOf(id);
      if (!ref) return [id];
      const value = known().find((v) => v.name === ref)?.value;
      return Array.isArray(value) ? value : value ? [value] : [];
    });
    const valuesFor = (step, field) =>
      fetchValues({ plugin: step.spec.plugin, action: step.spec.short_name, field: field.def.name, hosts: chosenHosts(step) });

    const labelled = (text, control, className = "field") => {
      const el = html("div", className);
      const label = html("label", "", text);
      control.id = label.htmlFor = `w-${++ids}`;
      el.append(label, control);
      return el;
    };
    const tickBox = (text, checked) => {
      const el = html("div", "field bool");
      const input = html("input");
      input.type = "checkbox";
      input.checked = checked;
      const label = html("label");
      label.append(input, ` ${text}`);
      el.append(label);
      return { el, input };
    };
    const textBox = (value = "", placeholder = "", type = "text") => {
      const input = html("input");
      input.type = type;
      input.value = value ?? "";
      input.placeholder = placeholder;
      input.autocomplete = "off";
      input.spellcheck = false;
      return input;
    };
    const pickHosts = (chosen) => {
      const box = html("div", "pick-list");
      box.setAttribute("role", "group");
      box.setAttribute("aria-label", "Hosts");
      const gone = chosen.filter((id) => !(id in hostNames)).map((id) => ({ id, name: `${id} (not available)` }));
      for (const { id, name } of [...data.all_hosts, ...gone]) {
        const input = html("input");
        input.type = "checkbox";
        input.value = id;
        input.checked = chosen.includes(id);
        const label = html("label");
        label.append(input, html("span", "", name));
        box.append(label);
      }
      return { el: box, get: () => [...box.querySelectorAll("input:checked")].map((i) => i.value) };
    };

    // A new name goes everywhere the old one was.
    const rename = (from, to) => {
      const pattern = new RegExp(`\\{\\{\\s*${from}(?=[.\\s}])`, "g");
      const renamed = (text) => text.replace(pattern, `{{${to}`);
      for (const part of inOrder().flatMap(partsOf)) {
        for (const f of part.fields ?? []) if (typeof f.get() === "string") f.set(renamed(f.get()));
        part.hosts?.set(part.hosts.get().map(renamed));
        part.condition?.rename(from, to, renamed);
      }
      for (const row of triggerList.children) row.rename?.(from, to);
    };

    const addVariable = (saved = null) => {
      const el = html("details", "var");
      const summary = html("summary");
      const chip = html("span", "chip");
      const about = html("small");
      summary.append(chip, " ", about);
      const name = textBox(saved?.name, "domain");
      name.maxLength = 32;
      name.pattern = "[a-z][a-z0-9_]*";
      name.title = "Lower case letters, digits and _";
      const label = textBox(saved?.label, "Domain of the site");
      label.maxLength = 80;
      const type = html("select");
      options(type, Object.entries(TYPES), saved?.type ?? "text");
      const choices = textBox((saved?.choices ?? []).join(", "), "small, large");
      const choicesField = labelled("Choices, separated by commas", choices);
      const from = html("select");
      options(from, [["", "Choices that you enter"], ...data.lists.map((l) => [l.source, l.name])], saved?.source ?? "");
      const fromField = labelled("List", from);
      const aboutList = html("p", "help");
      fromField.append(aboutList);
      const ask = tickBox("Ask for it at each run", saved?.ask ?? false);
      const required = tickBox("Required", saved?.required ?? true);
      const place = html("div");
      const listed = () => choices.value.split(",").map((c) => c.trim()).filter(Boolean);
      const offered = () => (from.value ? inList(from.value).map((v) => [v.value, v.label ? `${v.value} (${v.label})` : v.value]) : listed().map((c) => [c, c]));
      let read = () => null; // the value
      const drawValue = (value) => {
        const text = ask.input.checked ? "Value filled in at first" : "Value";
        if (type.value === "bool") {
          const tick = tickBox(ask.input.checked ? "Ticked at first" : "Yes", value === true);
          place.replaceChildren(tick.el);
          read = () => tick.input.checked;
        } else if (type.value === "hosts") {
          const picked = pickHosts(Array.isArray(value) ? value : value ? [value] : []);
          const field = html("div", "field");
          field.append(html("span", "label", text), picked.el);
          place.replaceChildren(field);
          read = picked.get;
        } else if (type.value === "host" || type.value === "select") {
          const select = html("select");
          const pairs = type.value === "host" ? data.all_hosts.map((h) => [h.id, h.name]) : offered();
          options(select, [["", ""], ...pairs], typeof value === "string" ? value : "");
          place.replaceChildren(labelled(text, select));
          read = () => select.value;
        } else {
          const input = textBox(typeof value === "string" || typeof value === "number" ? value : "", "", type.value === "number" ? "number" : "text");
          place.replaceChildren(labelled(text, input));
          if (type.value === "text") {
            suggest(input, {
              values: async () => {
                const used = usedBy(name.value);
                return used ? valuesFor(used.step, used.field) : [];
              },
            });
          }
          read = () => input.value.trim();
        }
      };
      const remove = button("Remove", "Remove this variable", () => {
        variables = variables.filter((v) => v !== entry);
        el.remove();
        changed();
      });
      const body = html("div");
      body.append(labelled("Name", name), labelled("Label, for the form before a run", label), labelled("Kind", type), fromField, choicesField, ask.el, required.el, place, remove);
      el.append(summary, body);
      const entry = {
        el,
        get: () => {
          const value = read();
          return {
            name: name.value.trim(), label: label.value.trim(), type: type.value,
            choices: type.value === "select" && !from.value ? listed() : [],
            source: type.value === "select" ? from.value : "",
            ask: ask.input.checked, required: required.input.checked,
            value: value === "" || (Array.isArray(value) && !value.length) ? null : value,
          };
        },
      };
      const refresh = () => {
        chip.textContent = name.value.trim() || "no name yet";
        about.textContent = [label.value.trim() || TYPES[type.value], ask.input.checked ? "asked at each run" : ""].filter(Boolean).join(", ");
        fromField.hidden = type.value !== "select";
        choicesField.hidden = type.value !== "select" || Boolean(from.value);
        const list = data.lists.find((l) => l.source === from.value);
        const now = list?.values.length ? `Now: ${list.values.slice(0, 10).map((v) => v.value).join(", ")}${list.values.length > 10 ? `, and ${list.values.length - 10} more` : ""}.` : "It is empty now.";
        aboutList.textContent = list ? [list.description, now, "Each run uses what is in it then."].filter(Boolean).join(" ") : "";
      };
      let was = name.value.trim();
      name.addEventListener("change", () => {
        const now = name.value.trim();
        if (was && now && now !== was && name.checkValidity()) rename(was, now);
        if (now) was = now;
        sync();
      });
      type.addEventListener("change", () => drawValue(null));
      from.addEventListener("change", () => drawValue(null));
      ask.input.addEventListener("change", () => drawValue(read()));
      choices.addEventListener("change", () => drawValue(read()));
      el.addEventListener("input", refresh);
      el.addEventListener("change", () => {
        refresh();
        sync();
      });
      drawValue(saved?.value);
      refresh();
      variables.push(entry);
      varList.append(el);
      if (!saved) {
        el.open = true;
        name.focus();
      }
    };
    document.getElementById("add-variable").addEventListener("click", () => {
      addVariable();
      changed();
    });

    // -------------------------------------------------------------- fields
    // `touched`: a person chose the value, so it is not filled in any more.
    // `key`: inputs with the same one are the same input, whatever the plugin.
    const makeInput = (def, step) => {
      const bool = def.type === "bool";
      const el = html("div", bool ? "field bool" : "field");
      const head = html("div", "field-head");
      const label = html("label");
      let input;
      if (bool) {
        input = html("input");
        input.type = "checkbox";
        label.append(input, ` ${def.label}`);
      } else {
        input = html(def.type === "select" ? "select" : def.lines > 1 ? "textarea" : "input");
        if (def.type === "select") {
          options(input, [...(def.required ? [] : [["", ""]]), ...Object.entries(def.choices)]);
        } else {
          if (def.lines > 1) input.rows = def.lines;
          else input.type = def.type === "number" ? "number" : "text";
          input.placeholder = def.placeholder;
          input.spellcheck = false;
          if (def.min !== null) input.min = def.min;
          if (def.max !== null) input.max = def.max;
        }
        input.id = label.htmlFor = `w-${++ids}`;
        label.append(def.label);
        if (def.required) label.append(" ", html("span", "req", "*"));
      }
      const text = !bool && def.type !== "select" && def.type !== "number";
      const kind = text ? "text" : def.type;
      const usesHosts = Boolean(step.spec.uses_hosts);
      // Only text fields can show a reference. The others are a chip in its place.
      let bound = "";
      const chip = html("div", "bound");
      chip.hidden = true;
      const chipText = html("span", "chip");
      const bind = (value) => {
        bound = value;
        chipText.textContent = value;
        chip.hidden = !value;
        if (!bool) input.hidden = Boolean(value);
        input.disabled = Boolean(value);
      };
      const touch = () => {
        field.touched = true;
        sync();
      };
      const take = (value) => {
        if (text) {
          // Between what is there, where the caret was.
          if (!input.value.trim() || WHOLE.test(input.value.trim())) input.value = value;
          else input.setRangeText(value, input.selectionStart, input.selectionEnd, "end");
        } else bind(value);
        touch();
        input.dispatchEvent(new Event("change", { bubbles: true }));
      };
      const use = button("{ }", `Use a variable for ${def.label}`, () => {
        if (!list.hidden && current?.input === use) return close();
        const found = fitting(kind, usesHosts);
        show(use, found.length ? found : [{ value: "", label: "No variable fits yet. Add one in Workflow Settings." }], (v) => v && take(v));
      }, "use-var");
      use.addEventListener("blur", close);
      use.addEventListener("keydown", onKey);
      chip.append(chipText, button("×", `Do not use a variable for ${def.label}`, () => {
        bind("");
        touch();
        input.dispatchEvent(new Event("change", { bubbles: true }));
        input.focus();
      }));
      head.append(label, use);
      el.append(head);
      if (!bool) el.append(input);
      el.append(chip);
      if (def.help) el.append(html("p", "help", def.help));
      const note = html("p", "help filled");
      el.append(note);
      const field = {
        def, el, note, key: `${def.type}:${def.name}`, touched: false,
        get: () => bound || (bool ? input.checked : input.value.trim()),
        set: (value) => {
          if (!text) bind(refOf(value) ? value : "");
          if (bound) return;
          if (bool) input.checked = value === true;
          else input.value = value ?? "";
        },
        accepts: (value) => def.type !== "select" || Boolean(refOf(value)) || value in def.choices,
      };
      if (text) {
        suggest(input, {
          variables: () => fitting("text", usesHosts),
          values: () => (def.suggest ? valuesFor(step, field) : Promise.resolve([])),
          several: def.several,
        });
      }
      input.addEventListener("input", touch);
      return field;
    };

    const makeHosts = (usableIds, saved) => {
      const isUsable = (id) => Boolean(refOf(id)) || usableIds.includes(id);
      const el = html("div", "field wide");
      const title = html("span", "label", "Hosts ");
      title.append(html("span", "req", "*"));
      const box = html("div", "pick-list");
      box.setAttribute("role", "group");
      box.setAttribute("aria-label", "Hosts");
      const note = html("p", "help filled");
      el.append(title, box, note);
      let chosen = saved;
      const draw = () => {
        const offered = fitting("hosts").map((v) => v.value);
        // Ones that cannot be used now stay visible, so they can be unticked.
        const gone = chosen.filter((id) => !offered.includes(id) && !usableIds.includes(id));
        const rows = [...offered, ...usableIds, ...gone].map((id) => {
          const tick = html("input");
          tick.type = "checkbox";
          tick.value = id;
          tick.checked = chosen.includes(id);
          const label = html("label");
          const name = refOf(id) ? id : (hostNames[id] ?? id);
          label.append(tick, html("span", offered.includes(id) ? "chip" : "", gone.includes(id) ? `${name} (not available)` : name));
          return label;
        });
        if (rows.length) box.replaceChildren(...rows);
        else box.replaceChildren(html("p", "muted", "This plugin has no hosts yet. Choose it on a host, or give a host its tag."));
      };
      const field = {
        el, note, touched: false,
        get: () => chosen,
        set: (now) => {
          chosen = [...now];
          draw();
        },
        draw,
        usable: (some) => some.filter(isUsable),
      };
      box.addEventListener("change", () => {
        chosen = [...box.querySelectorAll("input:checked")].map((t) => t.value);
        field.touched = true;
        sync();
      });
      draw();
      return field;
    };

    // Whether to back up the hosts before updates: at first as the settings of the plugins say.
    const makeBackup = (chosen) => {
      const input = html("select");
      options(input, [["", `As in the plugin settings (now: ${data.backs_up ? "yes" : "no"})`], ["yes", "Yes, with every plugin that can"], ["no", "No"]], chosen);
      const el = labelled("Backup before the updates", input);
      el.append(html("p", "help", "Such as a snapshot, or with Restic. If it fails, nothing is installed on that host."));
      return { el, get: () => input.value };
    };

    // -------------------------------------------------------------- items
    // A step or a condition: a row that says what it is, and its fields, in the panel beside the
    // steps while the row is selected. A block (If, And, Or, Not) has a frame below its row, with
    // the items that are in it.
    const icon = (name) => {
      const found = document.querySelector(`template[data-icon="${CSS.escape(name)}"]`);
      return found?.content.firstElementChild.cloneNode(true) ?? html("span", "icon");
    };
    const iconButton = (name, label, onClick) => {
      const el = button("", label, onClick, "icon-button quiet");
      el.append(icon(name));
      return el;
    };
    const items = new Map(); // <li> -> item
    const columns = form.querySelector(".builder");
    const panel = document.getElementById("editor");
    const panelTitle = document.getElementById("editor-title");
    const panelKind = document.getElementById("editor-kind");
    const panelBody = document.getElementById("editor-body");
    let selected = null; // its <li>
    const drawPanel = () => {
      const item = items.get(selected);
      if (!item) return;
      panelTitle.textContent = item.title();
      panelKind.textContent = item.kind();
    };
    const select = (li, focus = false) => {
      close();
      for (const [other, item] of items) {
        other.classList.toggle("selected", other === li);
        item.editor.hidden = other !== li;
        item.opener.setAttribute("aria-pressed", String(other === li));
      }
      selected = li;
      panel.hidden = !li;
      columns.classList.toggle("editing", Boolean(li));
      if (!li) return;
      drawPanel();
      panelBody.scrollTop = 0;
      for (let block = li.parentElement.closest("li"); block; block = block.parentElement.closest("li")) items.get(block).fold(false);
      items.get(li).row.scrollIntoView({ block: "nearest" });
      if (focus) (items.get(li).editor.querySelector("input, select, textarea") ?? panelTitle).focus({ preventScroll: true });
    };
    document.getElementById("editor-close").addEventListener("click", () => {
      const opener = items.get(selected)?.opener;
      select(null);
      opener?.focus();
    });

    // What can be done with an item: one menu for all of them.
    const menu = html("div", "item-menu");
    menu.popover = "auto";
    menu.setAttribute("role", "menu");
    document.body.append(menu);
    let menuFor = null;
    const openMenu = (opener, li) => {
      const entry = (name, label, onClick, className = "") => {
        const el = html("button", `with-icon ${className}`);
        el.type = "button";
        el.setAttribute("role", "menuitem");
        el.append(icon(name), label);
        el.addEventListener("click", () => {
          menu.hidePopover();
          onClick();
        });
        return el;
      };
      menu.replaceChildren(
        entry("up", "Move up", () => move(li, -1)),
        entry("down", "Move down", () => move(li, 1)),
        entry("copy", "Duplicate", () => duplicate(li)),
        entry("delete", "Delete", () => remove(li), "delete"),
      );
      menuFor = opener;
      menu.showPopover();
      const [at, size] = [opener.getBoundingClientRect(), menu.getBoundingClientRect()];
      menu.style.left = `${Math.max(8, at.right - size.width)}px`;
      menu.style.top = `${at.bottom + size.height + 8 > window.innerHeight ? Math.max(8, at.top - size.height - 4) : at.bottom + 4}px`;
      menu.firstElementChild.focus();
    };
    menu.addEventListener("keydown", (e) => {
      const step = { ArrowDown: 1, ArrowUp: -1 }[e.key];
      if (!step) return;
      e.preventDefault();
      const all = [...menu.children];
      all[(all.indexOf(document.activeElement) + step + all.length) % all.length].focus();
    });
    const menuButton = (label, about) => {
      let wasOpen = false; // a press outside the menu closes it, before the click
      const el = iconButton("more", label, () => {
        if (!wasOpen) openMenu(el, about());
        wasOpen = false;
      });
      el.setAttribute("aria-haspopup", "menu");
      el.addEventListener("pointerdown", () => (wasOpen = menuFor === el && menu.matches(":popover-open")));
      return el;
    };
    document.getElementById("editor-close").before(menuButton("More", () => selected));

    // `title`, `kind`, `code`, `chips`, `about` and `problem` are functions, as they change with the fields.
    // `body`: what is in a block. `uses`: the plugins that are used in it, as [id, name].
    const makeItem = (li, { name, title, kind, code = "", chips = () => [], about = () => "", problem = () => "", uses = () => [], fields = [], body = null }) => {
      const row = html("div", "item-row");
      row.draggable = true;
      const sign = html("span", body ? "item-sign gate" : "item-sign");
      const text = html("div", "item-text");
      const line = html("div", "item-line");
      // Not a <button>: Firefox does not drag what is one.
      const opener = html("span", "item-title");
      opener.tabIndex = 0;
      opener.setAttribute("role", "button");
      opener.setAttribute("aria-pressed", "false");
      const small = html("small", "item-about");
      const wrong = html("small", "warn");
      const chipBox = html("span", "item-chips");
      line.append(opener);
      if (code) line.append(html("code", "", code));
      line.append(chipBox);
      text.append(line, small, wrong);
      const grip = html("span", "item-grip");
      grip.title = "Drag to move";
      grip.append(icon("grip"));
      let folds = null;
      const fold = (folded) => {
        if (!folds) return;
        li.classList.toggle("folded", folded);
        folds.setAttribute("aria-expanded", String(!folded));
      };
      if (body) {
        folds = html("button", "fold");
        folds.type = "button";
        folds.title = "Show or hide what is in it";
        folds.setAttribute("aria-label", folds.title);
        folds.addEventListener("click", () => {
          fold(!li.classList.contains("folded"));
          if (li.classList.contains("folded") && selected && selected !== li && li.contains(selected)) select(null);
        });
        row.append(folds);
      }
      const used = html("span", "item-uses");
      row.append(sign, text, used, grip, menuButton("More", () => li));
      row.addEventListener("click", (e) => e.target.closest("button") || select(li));
      opener.addEventListener("keydown", (e) => {
        if (e.key !== "Enter" && e.key !== " ") return;
        e.preventDefault();
        select(li, true);
      });
      row.addEventListener("dragstart", (e) => startDrag(e, li, row));
      row.addEventListener("dragend", endDrag);
      li.classList.add("item");
      li.append(row);
      if (body) {
        li.classList.add("block");
        const frame = html("div", "block-body");
        frame.append(...body);
        li.append(frame);
        fold(false);
      }
      const editor = html("div", "fields");
      editor.hidden = true;
      editor.append(...fields);
      panelBody.append(editor);
      let shown = "";
      let usedNow = "";
      const item = {
        li, row, editor, opener, title, kind, fold,
        draw: (number) => {
          opener.textContent = number ? `${number}. ${title()}` : title();
          const names = chips();
          chipBox.replaceChildren(...names.slice(0, 3).map((n) => html("span", refOf(n) ? "chip" : "tag", n)));
          if (names.length > 3) chipBox.append(html("span", "tag", `+${names.length - 3}`));
          chipBox.title = names.length > 3 ? names.join(", ") : "";
          small.textContent = small.title = about();
          wrong.textContent = problem();
          const now = name();
          if (now !== shown) sign.replaceChildren(icon((shown = now)));
          const plugins = uses();
          if (String(plugins) === usedNow) return;
          usedNow = String(plugins);
          used.replaceChildren(...plugins.map(([id, label]) => {
            const el = html("span");
            el.title = label;
            el.setAttribute("role", "img");
            el.setAttribute("aria-label", label);
            el.append(icon(`plugin:${id}`));
            return el;
          }));
        },
      };
      items.set(li, item);
      return item;
    };
    const drawItems = () => {
      const numbers = new Map(elements().map((li, i) => [li, i + 1]));
      for (const [li, item] of items) item.draw(numbers.get(li));
      drawPanel();
    };
    // Of a step or a check: what to say about its fields in its row.
    const hostChips = (part) => (part.hosts?.get() ?? []).map((id) => (refOf(id) ? id : (hostNames[id] ?? id)));
    const valuesOf = (part) => part.fields
      .filter((f) => !f.el.hidden && f.def.type !== "bool" && f.get() !== "" && f.get() !== null)
      .slice(0, 3)
      .map((f) => `${f.def.label}: ${f.def.choices?.[f.get()] ?? String(f.get()).split("\n")[0]}`);
    const missing = (part) => {
      if (part.hosts && !part.hosts.get().length) return "Choose at least one host";
      const field = part.fields.find((f) => f.def.required && !f.el.hidden && f.get() === "");
      return field ? `Fill in: ${field.def.label}` : "";
    };
    const addButton = (text, onClick, className = "outline") => {
      const el = html("button", `with-icon add-item ${className}`);
      el.type = "button";
      el.append(icon("add"), text);
      el.addEventListener("click", onClick);
      return el;
    };

    // -------------------------------------------------------------- conditions
    const STATUS = ["succeeded", "partial", "failed", "skipped"];
    const NUMBERS = ["lt", "le", "gt", "ge"];
    const upper = (text) => text.slice(0, 1).toUpperCase() + text.slice(1);
    const conditions = new Map(); // <li> -> node
    const nodesIn = (ol) => [...ol.children].filter((li) => conditions.has(li)).map((li) => conditions.get(li));
    // What plugins can look up when the condition is reached: actions with `answers`.
    const CHECKS = data.actions.filter((a) => a.answers);
    const MATCH = {
      all: { name: "And", icon: "gate_and", description: "Holds if all of its conditions hold.", choice: "All of them (AND)" },
      any: { name: "Or", icon: "gate_or", description: "Holds if any of its conditions holds.", choice: "Any of them (OR)" },
      none: { name: "Not", icon: "gate_not", description: "Holds if none of its conditions holds.", choice: "None of them (NOT)" },
    };
    // The steps that come before the one that has this in it.
    const stepsBefore = (el) => {
      const own = elements().indexOf(el.closest("li.step"));
      return inOrder().slice(0, own < 0 ? undefined : own);
    };
    const partsOfStep = (s) => ["status", "message", ...(s.spec ? ["output"] : [])];

    const makeCheck = (saved) => {
      const li = html("li", "condition");
      const spec = CHECKS.find((a) => a.plugin === saved.plugin && a.short_name === saved.action);
      const part = { spec, fields: [], hosts: null };
      const shown = [];
      if (spec) {
        if (spec.uses_hosts) {
          part.hosts = makeHosts(data.hosts[spec.plugin], saved.hosts ?? []);
          shown.push(part.hosts.el);
        }
        for (const def of spec.inputs.filter((f) => f.name !== spec.fails_with)) {
          const field = makeInput(def, part);
          if (saved.inputs) field.set(saved.inputs[def.name]);
          part.fields.push(field);
          shown.push(field.el);
        }
        shown.push(html("p", "help", "Looked up when the workflow gets here. If that does not work, this step fails, and nothing in it runs."));
      } else {
        shown.push(html("p", "warn", "No enabled plugin can look this up now. It stays as it is until you delete it."));
      }
      makeItem(li, {
        name: () => (spec ? `plugin:${spec.plugin}` : "alert"),
        title: () => (spec ? upper(spec.answers) : `${saved.plugin}.${saved.action}`),
        kind: () => (spec ? `Condition, looked up by ${spec.plugin_name}` : "Condition"),
        code: spec?.label,
        chips: () => hostChips(part),
        about: () => valuesOf(part).join(" · "),
        problem: () => (spec ? missing(part) : "Not available now"),
        fields: shown,
      });
      conditions.set(li, {
        draw: () => {},
        rename: () => {}, // as the fields of a step
        checks: () => [part],
        get: () => {
          if (!spec) return saved;
          const given = part.fields.filter((f) => !f.el.hidden && f.get() !== "").map((f) => [f.def.name, f.get()]);
          return { kind: "check", plugin: spec.plugin, action: spec.short_name, hosts: part.hosts?.get() ?? [], inputs: Object.fromEntries(given) };
        },
      });
      return li;
    };
    const makeComparison = (saved) => {
      const li = html("li", "condition");
      const left = html("select");
      const op = html("select");
      const right = textBox(saved.right);
      const leftField = labelled("What to compare", left);
      const place = labelled("With", right);
      const typeOf = () => known().find((v) => v.name === left.value);
      const possible = () => {
        const v = typeOf();
        if (left.value.endsWith(".status")) return STATUS;
        if (v?.type === "bool") return ["yes", "no"];
        if (v?.type === "select") return v.source ? inList(v.source).map((x) => x.value) : v.choices;
        return v?.type === "host" || v?.type === "hosts" ? data.all_hosts.map((h) => h.name) : [];
      };
      suggest(right, {
        variables: () => fitting("text").filter((v) => refOf(v.value) !== left.value),
        values: async () => possible().map((value) => ({ value })),
        valuesFirst: true,
      });
      const draw = (value = left.value) => {
        const pairs = known().flatMap((v) => [[v.name, v.label || v.name], ...(v.type === "host" ? [[`${v.name}.address`, `Address of ${v.label || v.name}`]] : [])]);
        stepsBefore(li).forEach((s, i) => {
          for (const what of partsOfStep(s)) pairs.push([`steps.${s.id}.${what}`, `${upper(what)} of step ${i + 1}, ${s.title}`]);
        });
        options(left, [["", "Choose..."], ...pairs], value);
        const kind = typeOf()?.type;
        const fits = Object.entries(data.ops).filter(([o]) => !NUMBERS.includes(o) || kind === "number" || kind === "text" || kind === "select" || op.value === o);
        options(op, fits, op.value || saved.op);
        place.hidden = ["empty", "not_empty"].includes(op.value);
      };
      draw(saved.left);
      op.value = saved.op;
      place.hidden = ["empty", "not_empty"].includes(op.value);
      const value = () => (place.hidden ? "" : right.value.trim());
      makeItem(li, {
        name: () => (left.value.startsWith("steps.") ? "history" : "equals"),
        title: () => {
          if (!left.value) return "Compare a value";
          return [left.selectedOptions[0].textContent, op.selectedOptions[0].textContent, place.hidden ? "" : value() || "(nothing)"].join(" ").trim();
        },
        kind: () => "Condition",
        problem: () => (left.value ? "" : "Choose what to compare"),
        fields: [leftField, labelled("How", op), place],
      });
      conditions.set(li, {
        draw,
        checks: () => [],
        get: () => ({ kind: "compare", left: left.value, op: op.value, right: value() }),
        rename: (from, to, renamed) => {
          draw(left.value.split(".")[0] === from ? to + left.value.slice(from.length) : left.value);
          right.value = renamed(right.value);
        },
      });
      return li;
    };
    // The conditions of a block, with how many of them have to hold.
    const makeConditions = (saved) => {
      const el = html("div", "conditions");
      const ol = html("ol", "condition-list");
      ol.append(...saved.conditions.map(loadCondition));
      el.append(ol, addButton("Add condition", () => adder.open("condition", ol)));
      const match = html("select");
      options(match, Object.entries(MATCH).map(([value, m]) => [value, m.choice]), saved.match ?? "all");
      const count = () => nodesIn(ol).length;
      return {
        el,
        field: labelled("How many of its conditions have to hold", match),
        match: () => MATCH[match.value],
        title: () => {
          const n = count();
          if (!n) return "";
          if (match.value === "none") return n === 1 ? "If 1 condition does not match" : `If none of ${n} conditions matches`;
          if (n === 1) return "If 1 condition matches";
          return match.value === "any" ? `If any of ${n} conditions matches` : `If all ${n} conditions match`;
        },
        problem: () => (count() ? "" : "Add at least one condition"),
        draw: () => nodesIn(ol).forEach((n) => n.draw()),
        checks: () => nodesIn(ol).flatMap((n) => n.checks()),
        get: () => ({ kind: "group", match: match.value, conditions: nodesIn(ol).map((n) => n.get()) }),
        rename: (...names) => nodesIn(ol).forEach((n) => n.rename(...names)),
      };
    };
    const makeGroup = (saved) => {
      const li = html("li", "condition");
      const node = makeConditions(saved);
      makeItem(li, {
        name: () => node.match().icon,
        title: () => node.title() || node.match().name,
        kind: () => `Block of conditions: ${node.match().name}`,
        problem: node.problem,
        fields: [node.field],
        body: [node.el],
      });
      conditions.set(li, node);
      return li;
    };
    function loadCondition(c) {
      if (c.kind === "group") return makeGroup(c);
      return c.kind === "check" ? makeCheck(c) : makeComparison(c);
    }

    // -------------------------------------------------------------- filling in
    const isShown = (step, field) =>
      Object.entries(field.def.when).every(([name, value]) =>
        step.fields.some((f) => f.def.name === name && !f.el.hidden && (f.get() === value || refOf(f.get()))));

    // `loading`: only find out which of the saved values were filled in. Those are
    // the ones equal to what an earlier step gives; the others stay what they are.
    const sync = (loading = false) => {
      const given = new Map(); // key -> value, and where it comes from
      for (const v of known()) if (v.type !== "select") given.set(`${v.type}:${v.name}`, { value: token(v.name), from: "the variable" });
      let hosts = null;
      const everything = inOrder().flatMap((step, index) => partsOf(step).map((part) => [part, `step ${index + 1}`]));
      everything.forEach(([step, here]) => {
        step.hosts?.draw();
        step.condition?.draw();
        for (const f of step.fields ?? []) {
          const found = given.get(f.key);
          const from = found && f.accepts(found.value) ? found : null;
          if (loading) f.touched = from?.value !== f.get();
          else if (!f.touched) f.set(from ? from.value : f.def.default);
          const filled = !f.touched && from;
          f.el.hidden = !isShown(step, f);
          f.note.textContent = filled && from.value !== (f.def.default ?? "") ? `Filled in from ${from.from}` : "";
          const value = f.get();
          if (!f.el.hidden && value !== "") given.set(f.key, { value, from: filled ? from.from : here });
        }
        const h = step.hosts;
        if (!h) return;
        const usable = hosts ? h.usable(hosts.ids) : [];
        if (loading) h.touched = !usable.length || !same(usable, h.get());
        else if (!h.touched) h.set(usable);
        const filled = !h.touched && usable.length > 0;
        h.note.textContent = filled ? `Filled in from ${hosts.from}` : "";
        const chosen = h.get();
        if (chosen.length) hosts = { ids: chosen, from: filled ? hosts.from : here };
      });
      for (const ol of [board, ...board.querySelectorAll(".step-list, .condition-list")]) {
        ol.classList.toggle("empty", !ol.querySelector(":scope > .item"));
      }
      for (const row of triggerList.children) row.draw?.();
      drawItems();
    };

    // -------------------------------------------------------------- steps
    const changed = () => {
      sync();
      board.dispatchEvent(new Event("change", { bubbles: true }));
    };
    const branchesOf = (li) => [...li.querySelectorAll(":scope > .block-body > .branch > .step-list")];
    // The lists in a block that can take items of the same kind.
    const listsIn = (li) => (steps.has(li) ? branchesOf(li) : [...li.querySelectorAll(":scope > .block-body > .conditions > .condition-list")]);
    // One place up or down, also into and out of blocks.
    const move = (li, by) => {
      const up = by < 0;
      const other = up ? li.previousElementSibling : li.nextElementSibling;
      const place = li.parentElement;
      if (other) {
        const inside = listsIn(other);
        if (inside.length) up ? inside.at(-1).append(li) : inside[0].prepend(li);
        else up ? other.before(li) : other.after(li);
      } else {
        const around = place.closest("li.item");
        if (!around || steps.has(around) !== steps.has(li)) return; // conditions stay with their step
        const all = listsIn(around);
        const next = all[all.indexOf(place) + by];
        if (next) up ? next.append(li) : next.prepend(li);
        else up ? around.before(li) : around.after(li);
      }
      changed();
      select(li);
    };
    const remove = async (li) => {
      const title = items.get(li).title();
      if (li.querySelector("li.item") && (await window.majakka.ask(`Delete "${title}", with everything in it?`, [], [], { danger: true })) === null) return;
      for (const inside of [li, ...li.querySelectorAll("li.item")]) {
        items.get(inside).editor.remove();
        if (selected === inside) select(null);
        items.delete(inside);
        steps.delete(inside);
        conditions.delete(inside);
      }
      li.remove();
      changed();
    };
    // Its values were chosen, so they are not filled in from earlier steps.
    const keepValues = (li) => {
      const parts = [li, ...li.querySelectorAll("li.item")].flatMap((x) => (steps.has(x) ? partsOf(steps.get(x)) : (conditions.get(x)?.checks() ?? [])));
      for (const part of parts) for (const f of [...part.fields, ...(part.hosts ? [part.hosts] : [])]) f.touched = true;
    };
    const duplicate = (li) => {
      let copy;
      if (steps.has(li)) {
        // The copies get ids of their own, also where they refer to each other.
        const own = new Map([li, ...li.querySelectorAll("li.step")].map((x) => [steps.get(x).id, newStepId()]));
        const text = JSON.stringify(steps.get(li).get())
          .replace(/"id":"(s\d+)"/g, (all, id) => (own.has(id) ? `"id":"${own.get(id)}"` : all))
          .replace(/\bsteps\.(s\d+)\./g, (all, id) => (own.has(id) ? `steps.${own.get(id)}.` : all));
        copy = load(JSON.parse(text));
      } else copy = loadCondition(structuredClone(conditions.get(li).get()));
      keepValues(copy);
      li.after(copy);
      changed();
      select(copy);
    };
    const IF = { kind: "if", name: "If", icon: "branch", description: "Go one way or the other, by the variables, by what came of earlier steps, or by what a plugin looks up, such as a DNS record." };
    const BACKUP = { kind: "backup", name: "Back up hosts", icon: "cat_archive", plugin_name: "Any plugin", uses_hosts: true, description: "With every plugin that can: a backup on the host, such as with Restic, or a snapshot of the virtual machine that it is." };

    const makeStep = (spec, saved = null) => {
      const li = html("li", "step");
      const kind = saved?.kind ?? spec?.kind ?? "action";
      const title = spec ? spec.name : `${saved.plugin}.${saved.action}`;
      noteId(saved?.id);
      const step = { kind, spec: kind === "action" ? spec : null, saved, title, id: saved?.id || newStepId(), fields: [], hosts: null, condition: null };
      steps.set(li, step);
      let goOn = null;
      if (kind === "if") {
        const condition = makeConditions(saved?.condition ?? { match: "all", conditions: [] });
        step.condition = condition;
        const body = [html("p", "block-label", "Conditions"), condition.el];
        for (const [branch, name] of [["then", "Then do"], ["otherwise", "Otherwise do"]]) {
          const part = html("div", `branch ${branch}`);
          const ol = html("ol", "step-list");
          part.append(html("p", "block-label", name), ol, addButton("Add action", () => adder.open("action", ol)));
          body.push(part);
          for (const s of saved?.[branch] ?? []) ol.append(load(s));
        }
        makeItem(li, {
          name: () => IF.icon,
          title: () => condition.title() || IF.name,
          kind: () => "If, with what to do then and otherwise",
          problem: condition.problem,
          uses: () => {
            const specs = [li, ...li.querySelectorAll("li.step")].flatMap((x) => partsOf(steps.get(x))).map((part) => part.spec).filter(Boolean);
            return [...new Map(specs.map((s) => [s.plugin, s.plugin_name]))].sort(([, a], [, b]) => a.localeCompare(b));
          },
          fields: [condition.field, html("p", "help", "For AND, OR and NOT within it, add a block with Add condition.")],
          body,
        });
      } else {
        const shown = [];
        if (!spec) {
          shown.push(html("p", "warn", "No enabled plugin offers this action now. The step stays as it is until you delete it."));
        } else {
          if (spec.description) shown.push(html("p", "help", spec.description));
          if (spec.uses_hosts) {
            step.hosts = makeHosts(kind === "backup" ? data.all_hosts.map((h) => h.id) : data.hosts[spec.plugin], saved?.hosts ?? []);
            shown.push(step.hosts.el);
          }
          for (const def of spec.inputs ?? []) {
            const field = makeInput(def, step);
            if (saved) field.set(saved.inputs?.[def.name]);
            step.fields.push(field);
            shown.push(field.el);
          }
          // Without a plugin that can make backups, what was chosen before stays.
          if (spec.patches && data.backs_up !== null) {
            step.backup = makeBackup(saved?.backup ?? "");
            shown.push(step.backup.el);
          }
          goOn = tickBox("Go on with the next steps if this fails", saved?.on_failure === "continue");
          shown.push(goOn.el);
        }
        makeItem(li, {
          name: () => (spec ? (spec.icon ?? `plugin:${spec.plugin}`) : "alert"),
          title: () => title,
          kind: () => (kind === "backup" ? "Action, with any plugin that can" : spec ? `Action of ${spec.plugin_name}` : "Action"),
          code: spec?.label,
          chips: () => hostChips(step),
          about: () => [...valuesOf(step), ...(goOn?.input.checked ? ["Goes on if it fails"] : [])].join(" · "),
          problem: () => (spec ? missing(step) : "Not available now"),
          fields: shown,
        });
      }
      step.get = () => {
        const all = { kind, id: step.id, on_failure: goOn?.input.checked ? "continue" : "stop" };
        if (kind === "if") {
          const [then, otherwise] = branchesOf(li).map(serialize);
          return { ...all, on_failure: saved?.on_failure ?? "stop", condition: step.condition.get(), then, otherwise };
        }
        if (kind === "backup") return { ...all, hosts: step.hosts.get() };
        if (!spec) return { ...saved, id: step.id };
        const given = step.fields.filter((f) => !f.el.hidden && f.get() !== "").map((f) => [f.def.name, f.get()]);
        return {
          ...all,
          plugin: spec.plugin,
          action: spec.short_name,
          hosts: step.hosts?.get() ?? [],
          inputs: Object.fromEntries(given),
          backup: step.backup?.get() ?? saved?.backup ?? "",
        };
      };
      return li;
    };
    const serialize = (ol) => [...ol.children].filter((li) => steps.has(li)).map((li) => steps.get(li).get());
    const load = (saved) => {
      const own = { if: IF, backup: BACKUP }[saved.kind];
      return makeStep(own ?? data.actions.find((a) => a.plugin === saved.plugin && a.short_name === saved.action), saved);
    };

    // -------------------------------------------------------------- drag and drop
    // The menu does the same, for keyboards and touch screens.
    const marker = html("li", "drop-marker");
    let dragged = null; // the <li> to move
    const startDrag = (e, li, image) => {
      dragged = li;
      e.stopPropagation();
      e.dataTransfer.effectAllowed = "move";
      e.dataTransfer.setData("text/plain", ""); // Firefox needs some data
      e.dataTransfer.setDragImage(image, 16, 16);
    };
    const endDrag = () => {
      dragged = null;
      marker.remove();
    };
    // The list that it would go to: steps among steps, and conditions among conditions.
    const placeFor = (target) => {
      const inside = steps.has(dragged)
        ? (target.closest(".step-list") ?? board)
        : (target.closest(".condition-list") ?? target.closest(".conditions")?.querySelector(":scope > .condition-list"));
      const branch = steps.has(dragged) && target.closest(".branch")?.querySelector(":scope > .step-list");
      const place = branch && inside.contains(branch) ? branch : inside;
      return place && dragged.contains(place) ? dragged.parentElement : place; // not into itself
    };
    const zone = board.closest("[data-drop]"); // so that there is room below the last step
    zone.addEventListener("dragover", (e) => {
      if (!dragged) return;
      const place = placeFor(e.target);
      if (!place) return marker.remove();
      e.preventDefault();
      const next = [...place.children].filter((li) => items.has(li)).find((li) => {
        const box = li.getBoundingClientRect();
        return e.clientY < box.top + box.height / 2;
      });
      const placed = marker.parentElement === place && marker.nextElementSibling === (next ?? null);
      if (!placed) place.insertBefore(marker, next ?? null);
    });
    zone.addEventListener("dragleave", (e) => {
      if (!zone.contains(e.relatedTarget)) marker.remove();
    });
    zone.addEventListener("drop", (e) => {
      if (!dragged) return;
      e.preventDefault();
      if (marker.isConnected) marker.replaceWith(dragged);
      endDrag();
      changed();
    });

    // -------------------------------------------------------------- adding
    // The dialog for a new action or condition: by the host that it is about, by what it does, or a block.
    const adder = (() => {
      const dialog = document.getElementById("add-item");
      const heading = document.getElementById("add-item-title");
      const search = document.getElementById("add-item-search");
      const side = document.getElementById("add-item-side");
      const found = document.getElementById("add-item-found");
      const tabs = [...dialog.querySelectorAll("[data-tab]")];
      const last = { action: "host", condition: "host" }; // the tab, for each kind
      const ALL = "";
      let kind = "action";
      let list = null; // where it goes
      let entries = [];
      let blocks = [];
      let target = ALL; // a host, a variable for hosts, or a tag
      let group = ALL;
      const collect = () => {
        const step = (spec) => ({
          name: spec.name, code: spec.label, about: spec.description, icon: spec.icon ?? `plugin:${spec.plugin}`, group: spec.plugin_name, spec,
          make: () => makeStep(spec),
        });
        const compare = (group, icon, name, about, left) => ({
          name, about, icon, group, make: () => makeComparison({ left, op: "eq", right: "" }),
        });
        if (kind === "action") {
          entries = [...data.actions, BACKUP].map(step);
          blocks = [{ ...step(IF), group: "Blocks" }];
          return;
        }
        entries = [
          ...known().map((v) => compare("Variables", "equals", v.label || v.name, `Compare the variable ${v.name}`, v.name)),
          ...stepsBefore(list).flatMap((s, i) => partsOfStep(s).map((what) =>
            compare("Earlier steps", "history", `${upper(what)} of step ${i + 1}`, s.title, `steps.${s.id}.${what}`))),
          ...CHECKS.map((spec) => ({
            name: upper(spec.answers), code: spec.label, about: spec.description, icon: `plugin:${spec.plugin}`, group: spec.plugin_name, spec,
            make: () => makeCheck({ plugin: spec.plugin, action: spec.short_name, hosts: [], inputs: null }),
          })),
        ];
        blocks = Object.entries(MATCH).map(([match, m]) => ({
          name: m.name, about: m.description, icon: m.icon, group: "Blocks", make: () => makeGroup({ match, conditions: [] }),
        }));
      };
      const add = (entry, hosts) => {
        const li = entry.make();
        const part = steps.get(li) ?? conditions.get(li).checks()[0];
        if (hosts.length && part?.hosts) {
          part.hosts.set(hosts);
          part.hosts.touched = true;
        }
        list.append(li);
        dialog.close();
        changed();
        select(li, true);
      };
      // Which of these hosts the action can be for.
      const usable = ({ spec }, hosts) => {
        if (!spec?.uses_hosts) return [];
        const known = spec === BACKUP ? data.all_hosts.map((h) => h.id) : data.hosts[spec.plugin];
        return hosts.filter((h) => (refOf(h) ? known.length : known.includes(h)));
      };
      const targets = () => {
        const tags = new Map(); // in lower case, as core compares them -> [as written, its hosts]
        for (const h of data.all_hosts) {
          for (const tag of h.tags) {
            const key = tag.toLowerCase();
            if (!tags.has(key)) tags.set(key, [tag, new Set()]);
            tags.get(key)[1].add(h.id);
          }
        }
        return [
          ...data.all_hosts.map((h) => ({ group: "Hosts", value: `host:${h.id}`, text: h.name, more: h.tags.join(" "), hosts: [h.id] })),
          ...known().filter((v) => ["host", "hosts"].includes(v.type)).map((v) => ({ group: "Variables", value: token(v.name), text: token(v.name), more: v.label, hosts: [token(v.name)] })),
          ...[...tags].sort(([a], [b]) => a.localeCompare(b)).map(([key, [tag, ids]]) => ({ group: "Tags", value: `tag:${key}`, text: tag, more: "", hosts: [...ids], tag: true })),
        ];
      };
      const choice = (text, value, now, choose) => {
        const el = html("button", refOf(value) ? "chip" : "", text);
        el.type = "button";
        el.setAttribute("aria-pressed", String(value === now));
        el.addEventListener("click", () => {
          const at = side.scrollTop;
          choose(value);
          draw();
          side.scrollTop = at;
          side.querySelector("[aria-pressed=true]")?.focus({ preventScroll: true });
        });
        return el;
      };
      const showFound = (some, hosts, none, note = "") => {
        found.replaceChildren();
        if (note) found.append(html("p", "help", note));
        for (const name of new Set(some.map((e) => e.group))) {
          found.append(html("h3", "", name));
          for (const entry of some.filter((e) => e.group === name)) {
            const el = html("button", "add-entry");
            el.type = "button";
            const text = html("span", "add-entry-text");
            const line = html("span", "add-entry-name");
            line.append(html("strong", "", entry.name));
            if (entry.code) line.append(" ", html("code", "", entry.code));
            text.append(line);
            if (entry.about) text.append(html("small", "", entry.about));
            const plus = icon("add");
            plus.classList.add("add-entry-plus");
            el.append(icon(entry.icon), text, plus);
            el.addEventListener("click", () => add(entry, usable(entry, hosts)));
            found.append(el);
          }
        }
        if (!some.length) found.append(html("p", "muted", none));
        found.scrollTop = 0;
      };
      const draw = () => {
        const tab = last[kind];
        for (const t of tabs) t.setAttribute("aria-pressed", String(t.dataset.tab === tab));
        const typed = search.value.trim().toLowerCase();
        search.placeholder = tab === "host" ? "Search hosts and tags" : `Search ${kind}s`;
        search.setAttribute("aria-label", search.placeholder);
        const words = typed.split(/\s+/);
        const fits = (...texts) => words.every((w) => texts.join(" ").toLowerCase().includes(w));
        side.replaceChildren();
        side.hidden = tab === "blocks" || (tab === "action" && Boolean(typed));
        if (tab === "host") {
          const all = targets().filter((t) => fits(t.text, t.more));
          const chosen = all.find((t) => t.value === target) ?? all[0];
          target = chosen?.value ?? ALL;
          for (const name of new Set(all.map((t) => t.group))) {
            side.append(html("h3", "", name), ...all.filter((t) => t.group === name).map((t) => choice(t.text, t.value, target, (v) => (target = v))));
          }
          if (!chosen) {
            side.append(html("p", "muted", "No matching hosts or tags."));
            return showFound([], [], "");
          }
          const these = chosen.tag ? "the hosts with this tag" : "this host";
          const none = kind === "action" ? `No plugin has an action for ${these}.` : `No plugin can look something up on ${these}. See By action for the other conditions.`;
          const names = chosen.hosts.map((id) => hostNames[id]).join(", ");
          const note = chosen.tag ? `Chooses the hosts that have this tag now, as far as the plugin can use them: ${names}. Hosts that get the tag later are not added.` : "";
          showFound(entries.filter((e) => usable(e, chosen.hosts).length), chosen.hosts, none, note);
        } else if (typed) {
          showFound([...entries, ...blocks].filter((e) => fits(e.name, e.code, e.about, e.group)), [], `No matching ${kind}s.`);
        } else if (tab === "action") {
          const groups = [...new Set(entries.map((e) => e.group))];
          if (!groups.includes(group)) group = ALL;
          side.append(choice("All", ALL, group, (v) => (group = v)), ...groups.map((g) => choice(g, g, group, (v) => (group = v))));
          showFound(entries.filter((e) => group === ALL || e.group === group), [], kind === "action" ? "No plugin offers actions now." : "Nothing to compare yet. Add a variable in Workflow Settings, or a step before this one.");
        } else showFound(blocks, [], "");
      };
      search.addEventListener("input", draw);
      for (const t of tabs) {
        t.addEventListener("click", () => {
          last[kind] = t.dataset.tab;
          search.value = "";
          draw();
          search.focus();
        });
      }
      document.getElementById("add-item-close").addEventListener("click", () => dialog.close());
      dialog.addEventListener("click", (e) => e.target === dialog && dialog.close()); // beside it
      return {
        open: (what, ol) => {
          [kind, list] = [what, ol];
          heading.textContent = kind === "action" ? "Add action" : "Add condition";
          search.value = "";
          group = ALL;
          collect();
          // Without a condition that is about a host, that tab would be empty.
          if (kind === "condition" && last.condition === "host" && !CHECKS.some((a) => a.uses_hosts)) last.condition = "action";
          draw();
          dialog.showModal();
          search.focus();
        },
      };
    })();
    document.getElementById("add-step").addEventListener("click", () => adder.open("action", board));

    // -------------------------------------------------------------- triggers
    // Which hosts an event has to be about: HostFilter in core/workflow_spec.py, which decides.
    const FILTERS = ["names", "tags", "plugins", "os_types"];
    const like = (pattern, name) => {
      const text = pattern.replace(/[.+^${}()|[\]\\]/g, "\\$&").replace(/\*/g, ".*").replace(/\?/g, ".");
      return new RegExp(`^${text}$`, "is").test(name);
    };
    const fitsFilter = (h, f) => {
      const tags = h.tags.map((t) => t.toLowerCase());
      return (!f.names.length || f.names.some((n) => like(n, h.name)))
        && (!f.tags.length || f.tags.some((t) => tags.includes(t.toLowerCase())))
        && (!f.plugins.length || f.plugins.some((p) => h.plugins.includes(p)))
        && (!f.os_types.length || f.os_types.includes(h.os_type));
    };
    const makeFilter = (saved, event) => {
      const el = html("details", "trigger-hosts");
      const summary = html("summary", "", "Hosts ");
      const about = html("small");
      summary.append(about);
      const texts = (label, chosen, placeholder, help, values) => {
        const input = textBox(chosen.join(", "), placeholder);
        const field = labelled(label, input);
        field.append(html("p", "help", help));
        suggest(input, { values: async () => values().map((value) => ({ value })), several: true });
        return { field, get: () => input.value.split(",").map((x) => x.trim()).filter(Boolean) };
      };
      const ticks = (label, chosen, choices) => {
        const field = html("div", "field");
        const box = html("div", "pick-list");
        box.setAttribute("role", "group");
        box.setAttribute("aria-label", label);
        const gone = chosen.filter((id) => !(id in choices)).map((id) => [id, `${id} (not available)`]);
        for (const [id, name] of [...Object.entries(choices), ...gone]) {
          const input = html("input");
          input.type = "checkbox";
          input.value = id;
          input.checked = chosen.includes(id);
          const row = html("label");
          row.append(input, html("span", "", name));
          box.append(row);
        }
        field.append(html("span", "label", label), box);
        return { field, get: () => [...box.querySelectorAll("input:checked")].map((i) => i.value) };
      };
      const allTags = () => [...new Set(data.all_hosts.flatMap((h) => h.tags))].sort();
      const parts = {
        names: texts("Names", saved.names ?? [], "web-*, db-01", "Separated by commas. * stands for any text.", () => data.all_hosts.map((h) => h.name)),
        tags: texts("Tags", saved.tags ?? [], "production", "Separated by commas. One of them is enough.", allTags),
        plugins: ticks("Used by one of these plugins", saved.plugins ?? [], data.host_plugins),
        os_types: ticks("OS types", saved.os_types ?? [], data.os_types),
      };
      const get = () => Object.fromEntries(FILTERS.map((k) => [k, parts[k].get()]));
      const draw = () => {
        const f = get();
        const some = FILTERS.some((k) => f[k].length);
        const found = data.all_hosts.filter((h) => fitsFilter(h, f) && (event.value !== data.needs_window || h.window));
        const names = found.slice(0, 8).map((h) => h.name).join(", ") + (found.length > 8 ? ` and ${found.length - 8} more` : "");
        const what = event.value === data.needs_window ? " with a maintenance window" : "";
        if (some || what) about.textContent = `${some ? "chosen" : "all"}${what}: now ${names || "none"}`;
        else about.textContent = "all, and events that are not about a host";
      };
      el.append(summary, html("p", "help", "A host has to fit each of these that you fill in. Hosts that you add later count too."), ...FILTERS.map((k) => parts[k].field));
      el.addEventListener("input", draw);
      el.addEventListener("change", draw);
      el.open = FILTERS.some((k) => saved[k]?.length);
      return { el, get, draw };
    };
    const addTrigger = (saved) => {
      const el = html("div", "trigger");
      const head = html("div", "trigger-head");
      const schedule = saved.kind === "schedule";
      const on = tickBox(schedule ? "On a schedule" : "When something happens", saved.enabled ?? true);
      head.append(on.el, button("×", "Remove this trigger", () => {
        el.remove();
        changed();
      }));
      el.append(head);
      if (schedule) {
        const cron = textBox(saved.cron, "0 3 * * 0");
        cron.dataset.cron = "";
        cron.maxLength = 200;
        el.append(labelled("Schedule, as in crontab", cron));
        el.get = () => ({ kind: "schedule", cron: cron.value.trim(), enabled: on.input.checked });
        if (saved.cron) window.majakka.explainCron(cron);
      } else {
        const event = html("select");
        options(event, Object.entries(data.events), saved.event);
        const host = html("select");
        const field = labelled("Its host goes in", host);
        field.append(html("p", "help", "A variable for hosts that is asked for at each run. Only events that are about a host then start it."));
        const filter = makeFilter(saved.hosts ?? {}, event);
        event.addEventListener("change", filter.draw);
        filter.draw();
        el.append(labelled("Event", event), filter.el, field);
        const draw = (value = host.value) => {
          const pairs = known().filter((v) => v.ask && ["host", "hosts"].includes(v.type)).map((v) => [v.name, v.label || v.name]);
          options(host, [["", "No variable"], ...pairs], value);
        };
        draw(saved.host_variable ?? "");
        el.draw = draw;
        el.rename = (from, to) => draw(host.value === from ? to : host.value);
        el.get = () => ({ kind: "event", event: event.value, host_variable: host.value, hosts: filter.get(), enabled: on.input.checked });
      }
      triggerList.append(el);
      return el;
    };
    for (const [id, kind] of [["add-schedule", "schedule"], ["add-event", "event"]]) {
      document.getElementById(id).addEventListener("click", () => {
        addTrigger({ kind }).querySelector("input[type=text], select").focus();
        changed();
      });
    }

    // -------------------------------------------------------------- saving
    const parts = () => ({
      steps: serialize(board),
      variables: variables.map((v) => v.get()),
      triggers: [...triggerList.children].map((el) => el.get()),
    });
    const all = () => ({ name: settings.elements.name.value, description: settings.elements.description.value, ...parts() });
    const now = () => JSON.stringify(all());
    let was = null; // as it is saved
    let leaving = false;
    const unsaved = document.getElementById("unsaved");
    const compare = () => {
      drawItems();
      unsaved.textContent = now() === was ? "" : "Unsaved changes";
    };
    form.addEventListener("input", compare);
    form.addEventListener("change", compare);
    // After the other scripts, which may ask first. Also for the button to delete it.
    window.addEventListener("submit", (e) => (leaving = !e.defaultPrevented));
    window.addEventListener("pageshow", (e) => e.persisted && (leaving = false));
    window.addEventListener("beforeunload", (e) => {
      if (!leaving && now() !== was) e.preventDefault();
    });
    form.addEventListener("submit", (e) => {
      const wrong = [...form.elements].find((el) => el.willValidate && !el.checkValidity());
      if (wrong) {
        e.preventDefault();
        // It may be a field of an item that is not selected.
        select([...items].find(([, item]) => item.editor.contains(wrong))?.[0] ?? null);
        for (let fold = wrong.closest("details"); fold; fold = fold.parentElement.closest("details")) fold.open = true;
        wrong.reportValidity();
        return;
      }
      for (const name of ["name", "description"]) form.elements[name].value = settings.elements[name].value;
      for (const [name, value] of Object.entries(parts())) form.elements[name].value = JSON.stringify(value);
    });

    // Puts everything on the page, as it was saved or as it was before.
    const fill = (saved) => {
      select(null);
      for (const item of items.values()) item.editor.remove();
      for (const known of [items, steps, conditions]) known.clear();
      for (const el of [board, varList, triggerList]) el.replaceChildren();
      variables = [];
      for (const name of ["name", "description"]) settings.elements[name].value = saved[name];
      for (const [, id] of JSON.stringify(saved.steps).matchAll(/"id":"(s\d+)"/g)) noteId(id);
      for (const v of saved.variables) addVariable(v);
      for (const s of saved.steps) board.append(load(s));
      for (const t of saved.triggers) addTrigger(t);
      sync(true);
      showName();
    };

    // -------------------------------------------------------------- the settings
    // In a drawer of the page itself. Save in it keeps them on the page, and the workflow is saved
    // with its own button. Without a name there is nothing to go back to: then it stays open.
    const drawer = document.getElementById("workflow-settings-drawer");
    const crumbs = document.querySelector(".page-head .crumbs");
    let before = null; // everything, when it was opened
    let named = false;
    function showName() {
      const name = settings.elements.name.value.trim();
      named = Boolean(name);
      if (!name) return;
      const el = crumbs.querySelector(".name");
      if (el) return void (el.textContent = name);
      // A new one: from here on it is titled as any other, see _crumbs.html.
      const title = html("span", "crumb-title", "Workflow ");
      title.append(html("span", "name", name));
      crumbs.lastChild.replaceWith(title);
    }
    const openSettings = () => {
      close();
      before = all();
      drawer.showModal();
      settings.elements.name.focus();
    };
    let asking = false;
    const cancelSettings = async () => {
      if (asking) return;
      if (!named) return void (location.href = "/workflows");
      if (now() !== JSON.stringify(before)) {
        asking = true;
        const go = await window.majakka.ask("Discard your changes to the settings?");
        asking = false;
        if (go === null) return;
        fill(before);
      }
      before = null;
      drawer.close();
      compare();
    };
    document.getElementById("workflow-settings-open").addEventListener("click", openSettings);
    for (const el of drawer.querySelectorAll("[data-cancel]")) el.addEventListener("click", cancelSettings);
    drawer.addEventListener("cancel", (e) => {
      if (e.target !== drawer) return;
      e.preventDefault();
      if (!list.hidden) close(); // Escape closes the suggestions first
      else if (named) cancelSettings();
    });
    // Browsers close it after a second Escape, whatever the page says.
    drawer.addEventListener("close", () => before && drawer.showModal());
    let pressed = null; // so that selecting text, and letting go beside it, does not close it
    drawer.addEventListener("pointerdown", (e) => (pressed = e.target));
    drawer.addEventListener("click", (e) => e.target === drawer && pressed === drawer && named && cancelSettings());
    settings.addEventListener("submit", (e) => {
      e.preventDefault();
      e.stopPropagation(); // this page stays
      settings.elements.name.value = settings.elements.name.value.trim();
      const wrong = [...settings.elements].find((el) => el.willValidate && !el.checkValidity());
      if (wrong) {
        for (let fold = wrong.closest("details"); fold; fold = fold.parentElement.closest("details")) fold.open = true;
        wrong.reportValidity();
        return;
      }
      before = null;
      drawer.close();
      showName();
      changed();
    });

    fill(data);
    if (!data.unsaved) was = now(); // else it was refused, and is not saved
    compare();
    if (!named) openSettings();
  };

  window.majakka.setUpWorkflow = () => {
    close();
    // The form before a run.
    for (const input of document.querySelectorAll("#drawer-content [data-suggest]")) {
      const about = JSON.parse(input.dataset.suggest);
      if (input.type === "text") suggest(input, { values: () => fetchValues(about), several: about.several });
    }
  };
  const source = document.getElementById("workflow-data");
  if (source) setUpEditor(source);
})();
