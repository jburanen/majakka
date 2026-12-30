// The workflow editor, on a page of its own: drag actions into the workflow, put conditions between them, and
// fill them in, with values or with the variables of the workflow. A variable is dragged onto a
// field, or chosen from the list that opens while someone types in it. See core/workflow_spec.py
// for what is saved.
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
    const actions = document.getElementById("actions");
    const board = document.getElementById("steps");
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
    let draggedVar = null; // {name, type}
    // Lets a variable be dropped on the element: `kind` as above, `take` gets "{{name}}".
    const accepts = (el, kind, take) => {
      const fits = () => draggedVar && fitting(kind).some((f) => f.value === token(draggedVar.name));
      const over = (e) => {
        if (!fits()) return;
        e.preventDefault();
        e.stopPropagation();
        e.dataTransfer.dropEffect = "copy";
        el.classList.add("over");
      };
      el.addEventListener("dragenter", over);
      el.addEventListener("dragover", over);
      el.addEventListener("dragleave", (e) => el.contains(e.relatedTarget) || el.classList.remove("over"));
      el.addEventListener("drop", (e) => {
        el.classList.remove("over");
        if (!fits()) return;
        e.preventDefault();
        e.stopPropagation();
        take(token(draggedVar.name));
      });
      el.markFor = () => el.classList.toggle("takes-var", Boolean(fits()));
      el.dataset.takesVar = "";
    };
    const markDrops = () => {
      form.classList.toggle("dragging-var", Boolean(draggedVar));
      for (const el of form.querySelectorAll("[data-takes-var]")) el.markFor();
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
      chip.draggable = true;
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
      const ask = tickBox("Ask for it at each run", saved?.ask ?? false);
      const required = tickBox("Required", saved?.required ?? true);
      const place = html("div");
      const listed = () => choices.value.split(",").map((c) => c.trim()).filter(Boolean);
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
          const pairs = type.value === "host" ? data.all_hosts.map((h) => [h.id, h.name]) : listed().map((c) => [c, c]);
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
      body.append(labelled("Name", name), labelled("Label, for the form before a run", label), labelled("Kind", type), choicesField, ask.el, required.el, place, remove);
      el.append(summary, body);
      const entry = {
        el,
        get: () => {
          const value = read();
          return {
            name: name.value.trim(), label: label.value.trim(), type: type.value,
            choices: type.value === "select" ? listed() : [],
            ask: ask.input.checked, required: required.input.checked,
            value: value === "" || (Array.isArray(value) && !value.length) ? null : value,
          };
        },
      };
      const refresh = () => {
        chip.textContent = name.value.trim() || "no name yet";
        about.textContent = [label.value.trim() || TYPES[type.value], ask.input.checked ? "asked at each run" : ""].filter(Boolean).join(", ");
        choicesField.hidden = type.value !== "select";
      };
      let was = name.value.trim();
      name.addEventListener("change", () => {
        const now = name.value.trim();
        if (was && now && now !== was && name.checkValidity()) rename(was, now);
        if (now) was = now;
        sync();
      });
      type.addEventListener("change", () => drawValue(null));
      ask.input.addEventListener("change", () => drawValue(read()));
      choices.addEventListener("change", () => drawValue(read()));
      el.addEventListener("input", refresh);
      el.addEventListener("change", () => {
        refresh();
        sync();
      });
      chip.addEventListener("dragstart", (e) => {
        draggedVar = entry.get();
        e.dataTransfer.effectAllowed = "copy";
        e.dataTransfer.setData("text/plain", token(draggedVar.name));
        setTimeout(markDrops); // Chrome ends a drag when the page changes in this event
      });
      chip.addEventListener("dragend", () => {
        draggedVar = null;
        markDrops();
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
        show(use, found.length ? found : [{ value: "", label: "No variable fits yet. Add one under Variables." }], (v) => v && take(v));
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
      accepts(el, kind, take);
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
      accepts(el, "hosts", (value) => {
        field.touched = true;
        field.set([...new Set([...chosen, value])]);
        changed();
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

    // -------------------------------------------------------------- conditions
    const STATUS = ["succeeded", "partial", "failed", "skipped"];
    const NUMBERS = ["lt", "le", "gt", "ge"];
    // What plugins can look up when the condition is reached: actions with `answers`, by plugin.
    const CHECKS = data.actions.filter((a) => a.answers);
    const checkId = (a) => `check:${a.plugin}.${a.short_name}`;
    const checkGroups = () => [...new Set(CHECKS.map((a) => a.plugin_name))].map((name) => {
      const group = html("optgroup");
      group.label = `Look it up: ${name}`;
      group.append(...CHECKS.filter((a) => a.plugin_name === name).map((a) => new Option(a.answers, checkId(a))));
      return group;
    });
    // Another kind of condition was chosen: `onReplace` puts that one in its place.
    const checkOf = (value) => {
      const spec = CHECKS.find((a) => checkId(a) === value);
      return spec && { kind: "check", plugin: spec.plugin, action: spec.short_name, hosts: [], inputs: null };
    };
    const NOTHING = { kind: "compare", left: "", op: "eq", right: "" };
    const makeCheck = (saved, onRemove, onReplace) => {
      const spec = CHECKS.find((a) => a.plugin === saved.plugin && a.short_name === saved.action);
      const el = html("div", "condition-check");
      const head = html("div", "condition");
      const what = html("select");
      what.setAttribute("aria-label", "What to look up");
      const now = `check:${saved.plugin}.${saved.action}`;
      what.append(new Option("A variable or an earlier step...", ""), ...checkGroups());
      if (!spec) what.append(new Option(`${saved.plugin}.${saved.action} (not available)`, now));
      what.value = now;
      what.addEventListener("change", () => onReplace(node, checkOf(what.value) ?? NOTHING));
      head.append(what, button("×", "Remove this condition", () => onRemove(node)));
      el.append(head);
      const part = { spec, fields: [], hosts: null };
      if (spec) {
        const body = html("div", "fields");
        if (spec.uses_hosts) {
          part.hosts = makeHosts(data.hosts[spec.plugin], saved.hosts ?? []);
          body.append(part.hosts.el);
        }
        for (const def of spec.inputs.filter((f) => f.name !== spec.fails_with)) {
          const field = makeInput(def, part);
          if (saved.inputs) field.set(saved.inputs[def.name]);
          part.fields.push(field);
          body.append(field.el);
        }
        el.append(body, html("p", "help", "Looked up when the workflow gets here. If that does not work, this step fails, and nothing in it runs."));
      } else {
        el.append(html("p", "warn", "No enabled plugin can look this up now. It stays as it is until you remove it."));
      }
      const node = {
        el,
        draw: () => {},
        rename: () => {}, // as the fields of a step
        checks: () => [part],
        get: () => {
          if (!spec) return saved;
          const given = part.fields.filter((f) => !f.el.hidden && f.get() !== "").map((f) => [f.def.name, f.get()]);
          return { kind: "check", plugin: spec.plugin, action: spec.short_name, hosts: part.hosts?.get() ?? [], inputs: Object.fromEntries(given) };
        },
      };
      return node;
    };
    const makeComparison = (step, saved, onRemove, onReplace) => {
      const el = html("div", "condition");
      const left = html("select");
      left.setAttribute("aria-label", "What to compare");
      const op = html("select");
      op.setAttribute("aria-label", "How to compare");
      const place = html("div", "field");
      const right = textBox(saved.right);
      right.setAttribute("aria-label", "With what");
      place.append(right);
      const typeOf = () => known().find((v) => v.name === left.value);
      const possible = () => {
        const v = typeOf();
        if (left.value.endsWith(".status")) return STATUS;
        if (v?.type === "bool") return ["yes", "no"];
        if (v?.type === "select") return v.choices;
        return v?.type === "host" || v?.type === "hosts" ? data.all_hosts.map((h) => h.name) : [];
      };
      suggest(right, {
        variables: () => fitting("text").filter((v) => refOf(v.value) !== left.value),
        values: async () => possible().map((value) => ({ value })),
        valuesFirst: true,
      });
      const draw = (value = left.value) => {
        const own = elements().findIndex((li) => steps.get(li) === step);
        const before = inOrder().slice(0, own < 0 ? undefined : own);
        const pairs = known().flatMap((v) => [[v.name, v.label || v.name], ...(v.type === "host" ? [[`${v.name}.address`, `Address of ${v.label || v.name}`]] : [])]);
        before.forEach((s, i) => {
          const name = `step ${i + 1}, ${s.title}`;
          pairs.push([`steps.${s.id}.status`, `Status of ${name}`], [`steps.${s.id}.message`, `Message of ${name}`]);
          if (s.spec) pairs.push([`steps.${s.id}.output`, `Output of ${name}`]);
        });
        options(left, [["", "Choose..."], ...pairs], value);
        left.append(...checkGroups());
        const kind = typeOf()?.type;
        const fits = Object.entries(data.ops).filter(([o]) => !NUMBERS.includes(o) || kind === "number" || kind === "text" || kind === "select" || op.value === o);
        options(op, fits, op.value || saved.op);
        place.hidden = ["empty", "not_empty"].includes(op.value);
      };
      left.addEventListener("change", () => {
        const check = checkOf(left.value);
        if (check) onReplace(node, check);
      });
      accepts(left, "any", (value) => {
        draw(refOf(value));
        changed();
      });
      draw(saved.left);
      op.value = saved.op;
      place.hidden = ["empty", "not_empty"].includes(op.value);
      el.append(left, op, place, button("×", "Remove this condition", () => onRemove(node)));
      const node = {
        el, draw,
        checks: () => [],
        get: () => ({ kind: "compare", left: left.value, op: op.value, right: place.hidden ? "" : right.value.trim() }),
        rename: (from, to, renamed) => {
          const value = left.value.split(".")[0] === from ? to + left.value.slice(from.length) : left.value;
          draw(value);
          right.value = renamed(right.value);
        },
      };
      return node;
    };
    const makeGroup = (step, saved, onRemove = null) => {
      const el = html("div", "condition-group");
      const head = html("div", "condition-head");
      const match = html("select");
      match.setAttribute("aria-label", "How many of these conditions");
      options(match, [["all", "All of these (AND)"], ["any", "Any of these (OR)"], ["none", "None of these (NOT)"]], saved.match);
      const rows = html("div");
      let nodes = [];
      const drop = (node) => {
        nodes = nodes.filter((n) => n !== node);
        node.el.remove();
        changed();
      };
      const make = (c) => {
        if (c.kind === "group") return makeGroup(step, c, drop);
        return c.kind === "check" ? makeCheck(c, drop, replace) : makeComparison(step, c, drop, replace);
      };
      const replace = (old, c) => {
        const node = make(c);
        nodes = nodes.map((n) => (n === old ? node : n));
        old.el.replaceWith(node.el);
        changed();
        node.el.querySelector("select").focus();
      };
      const add = (c) => {
        const node = make(c);
        nodes.push(node);
        rows.append(node.el);
      };
      const fresh = NOTHING;
      head.append(
        match,
        button("+ Condition", "Add a condition", () => {
          add(fresh);
          changed();
        }),
        button("+ Group", "Add a group of conditions, with its own AND, OR or NOT", () => {
          add({ kind: "group", match: "any", conditions: [fresh] });
          changed();
        }),
      );
      if (onRemove) head.append(button("×", "Remove this group", () => onRemove(node)));
      el.append(head, rows);
      for (const c of saved.conditions) add(c);
      // An action that can be a condition can be dropped here.
      const check = () => dragged && !(dragged instanceof Element) && dragged.answers && checkOf(checkId(dragged));
      const over = (e) => {
        if (!check()) return;
        e.preventDefault();
        e.stopPropagation();
        marker.remove();
        el.classList.add("over");
      };
      el.addEventListener("dragenter", over);
      el.addEventListener("dragover", over);
      el.addEventListener("dragleave", (e) => el.contains(e.relatedTarget) || el.classList.remove("over"));
      el.addEventListener("drop", (e) => {
        el.classList.remove("over");
        const c = check();
        if (!c) return;
        e.preventDefault();
        e.stopPropagation();
        endDrag();
        const empty = nodes.find((n) => n.get().kind === "compare" && !n.get().left);
        if (empty) return replace(empty, c);
        add(c);
        changed();
      });
      const node = {
        el,
        draw: () => nodes.forEach((n) => n.draw()),
        checks: () => nodes.flatMap((n) => n.checks()),
        get: () => ({ kind: "group", match: match.value, conditions: nodes.map((n) => n.get()) }),
        rename: (...names) => nodes.forEach((n) => n.rename(...names)),
      };
      return node;
    };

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
      for (const ol of [board, ...board.querySelectorAll(".step-list")]) {
        ol.classList.toggle("empty", !ol.querySelector(":scope > .step"));
      }
      for (const row of triggerList.children) row.draw?.();
    };

    // -------------------------------------------------------------- steps
    const changed = () => {
      sync();
      board.dispatchEvent(new Event("change", { bubbles: true }));
    };
    const branchesOf = (li) => [...li.querySelectorAll(":scope > .branch > .step-list")];
    // One place up or down, also into and out of the branches of a condition.
    const move = (li, by) => {
      const up = by < 0;
      const other = up ? li.previousElementSibling : li.nextElementSibling;
      const place = li.parentElement;
      if (other) {
        const inside = branchesOf(other);
        if (inside.length) up ? inside.at(-1).append(li) : inside[0].prepend(li);
        else up ? other.before(li) : other.after(li);
      } else {
        const around = place.closest("li.step");
        if (!around) return;
        const both = branchesOf(around);
        const next = both[both.indexOf(place) + by];
        if (next) up ? next.append(li) : next.prepend(li);
        else up ? around.before(li) : around.after(li);
      }
      changed();
    };
    const IF = { kind: "if", name: "If", label: "Condition", description: "Go one way or the other, by the variables, by what came of earlier steps, or by what a plugin looks up, such as a DNS record: with AND, OR and NOT." };
    const BACKUP = { kind: "backup", name: "Back up hosts", label: "Any plugin", description: "With every plugin that can: a backup on the host, such as with Restic, or a snapshot of the virtual machine that it is." };

    const makeStep = (spec, saved = null) => {
      const li = html("li", "step");
      const kind = saved?.kind ?? spec?.kind ?? "action";
      const title = spec ? spec.name : `${saved.plugin}.${saved.action}`;
      const head = html("div", "step-head");
      head.draggable = true;
      const text = html("div", "step-title");
      text.append(html("strong", "", title));
      if (spec && kind === "action") text.append(" ", html("code", "", spec.label));
      const up = button("↑", `Move ${title} up`, () => {
        move(li, -1);
        up.focus();
      });
      const down = button("↓", `Move ${title} down`, () => {
        move(li, 1);
        down.focus();
      });
      const remove = button("×", `Remove ${title}`, async () => {
        const inside = li.querySelectorAll("li.step").length;
        if (inside && (await window.majakka.ask(`Remove this condition, with the ${inside} ${inside === 1 ? "step" : "steps"} in it?`, [], [], "Remove")) === null) return;
        li.remove();
        changed();
      });
      head.append(text, up, down, remove);
      li.append(head);
      noteId(saved?.id);
      const step = { kind, spec: kind === "action" ? spec : null, saved, title, id: saved?.id || newStepId(), fields: [], hosts: null, condition: null };
      steps.set(li, step);
      let goOn = null;
      if (kind === "if") {
        li.classList.add("step-if");
        step.condition = makeGroup(step, saved?.condition ?? { match: "all", conditions: [{ kind: "compare", left: "", op: "eq", right: "" }] });
        li.append(step.condition.el);
        for (const [branch, name] of [["then", "If so"], ["otherwise", "Otherwise"]]) {
          const part = html("div", `branch ${branch}`);
          const ol = html("ol", "step-list");
          part.append(html("span", "branch-name", name), ol);
          li.append(part);
          for (const s of saved?.[branch] ?? []) ol.append(load(s));
        }
      } else if (!spec) {
        li.append(html("p", "warn", "No enabled plugin offers this action now. The step stays as it is until you remove it."));
      } else {
        const body = html("div", "fields");
        if (kind === "backup" || spec.uses_hosts) {
          step.hosts = makeHosts(kind === "backup" ? data.all_hosts.map((h) => h.id) : data.hosts[spec.plugin], saved?.hosts ?? []);
          body.append(step.hosts.el);
        }
        for (const def of spec.inputs ?? []) {
          const field = makeInput(def, step);
          if (saved) field.set(saved.inputs?.[def.name]);
          step.fields.push(field);
          body.append(field.el);
        }
        // Without a plugin that can make backups, what was chosen before stays.
        if (spec.patches && data.backs_up !== null) {
          step.backup = makeBackup(saved?.backup ?? "");
          body.append(step.backup.el);
        }
        goOn = tickBox("Go on with the next steps if this fails", saved?.on_failure === "continue");
        body.append(goOn.el);
        li.append(body);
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
      head.addEventListener("dragstart", (e) => startDrag(e, li, li));
      head.addEventListener("dragend", endDrag);
      return li;
    };
    const serialize = (ol) => [...ol.children].filter((li) => steps.has(li)).map((li) => steps.get(li).get());
    const load = (saved) => {
      const own = { if: IF, backup: BACKUP }[saved.kind];
      return makeStep(own ?? data.actions.find((a) => a.plugin === saved.plugin && a.short_name === saved.action), saved);
    };

    // -------------------------------------------------------------- drag and drop
    // The buttons do the same, for keyboards and touch screens.
    const marker = html("li", "drop-marker");
    let dragged = null; // the <li> of a step to move, or the action to add
    const startDrag = (e, what, image) => {
      dragged = what;
      e.stopPropagation();
      e.dataTransfer.effectAllowed = what instanceof Element ? "move" : "copy";
      e.dataTransfer.setData("text/plain", ""); // Firefox needs some data
      e.dataTransfer.setDragImage(image, 16, 16);
    };
    const endDrag = () => {
      dragged = null;
      marker.remove();
    };
    const zone = board.closest("[data-drop]"); // so that there is room below the last step
    zone.addEventListener("dragover", (e) => {
      if (!dragged) return;
      e.preventDefault();
      let place = e.target.closest(".step-list") ?? e.target.closest(".branch")?.querySelector(":scope > .step-list") ?? board;
      if (dragged instanceof Element && dragged.contains(place)) place = dragged.parentElement; // not into itself
      const next = [...place.children].filter((li) => steps.has(li)).find((li) => {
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
      const li = dragged instanceof Element ? dragged : makeStep(dragged);
      if (marker.isConnected) marker.replaceWith(li);
      else if (!li.isConnected) board.append(li);
      endDrag();
      changed();
    });

    // -------------------------------------------------------------- actions
    const offered = [IF, BACKUP, ...data.actions].map((spec) => {
      const li = html("li", "action");
      li.draggable = true;
      const text = html("div");
      text.append(html("strong", "", spec.name), " ", html("code", "", spec.label));
      if (spec.description) text.append(html("p", "help", spec.description));
      const add = button("Add", `Add ${spec.name}`, () => {
        const step = makeStep(spec);
        board.append(step);
        changed();
        step.scrollIntoView({ block: "nearest" });
      });
      li.append(text, add);
      li.addEventListener("dragstart", (e) => startDrag(e, spec, li));
      li.addEventListener("dragend", endDrag);
      actions.append(li);
      const words = [spec.name, spec.label, spec.description, spec.plugin_name].join(" ").toLowerCase();
      return { li, spec, words };
    });
    const search = document.getElementById("action-search");
    const plugin = document.getElementById("action-plugin");
    const filter = () => {
      const wanted = search.value.toLowerCase().split(/\s+/);
      for (const { li, spec, words } of offered) {
        li.hidden = Boolean(plugin.value && plugin.value !== spec.plugin) || !wanted.every((w) => words.includes(w));
      }
      document.getElementById("no-actions").hidden = offered.some(({ li }) => !li.hidden);
    };
    search.addEventListener("input", filter);
    plugin.addEventListener("change", filter);
    search.addEventListener("keydown", (e) => {
      if (e.key === "Enter") e.preventDefault(); // it would save the workflow
    });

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
    const now = () => JSON.stringify([form.elements.name.value, form.elements.description.value, parts()]);
    let was = null; // as it is saved
    let leaving = false;
    const unsaved = document.getElementById("unsaved");
    const compare = () => (unsaved.textContent = now() === was ? "" : "Unsaved changes");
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
        for (let fold = wrong.closest("details"); fold; fold = fold.parentElement.closest("details")) fold.open = true;
        wrong.reportValidity();
        return;
      }
      for (const [name, value] of Object.entries(parts())) form.elements[name].value = JSON.stringify(value);
    });

    for (const [, id] of JSON.stringify(data.steps).matchAll(/"id":"(s\d+)"/g)) noteId(id);
    for (const saved of data.variables) addVariable(saved);
    for (const saved of data.steps) board.append(load(saved));
    for (const saved of data.triggers) addTrigger(saved);
    sync(true);
    filter();
    if (!data.unsaved) was = now(); // else it was refused, and is not saved
    compare();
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
