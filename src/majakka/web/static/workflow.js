// The workflow editor, in a drawer: drag actions into the workflow, order them, fill them in.
// A value entered in one step also fills the same input of later steps, until
// someone changes it there.
// drawer.js calls this for each drawer that it shows.
window.majakka.setUpWorkflow = () => {
  const source = document.getElementById("workflow-data");
  if (!source) return;
  const data = JSON.parse(source.textContent);
  const form = document.getElementById("drawer-form");
  const list = document.getElementById("actions");
  const board = document.getElementById("steps");
  const steps = new Map(); // <li> -> step
  const inOrder = () => [...board.children].map((li) => steps.get(li)).filter(Boolean);
  let ids = 0;

  // Text goes in as text: names come from plugins and users.
  const html = (tag, className = "", text = "") => {
    const el = document.createElement(tag);
    if (className) el.className = className;
    if (text) el.textContent = text;
    return el;
  };
  const button = (text, label, onClick) => {
    const el = html("button", "secondary", text);
    el.type = "button";
    el.title = label;
    el.setAttribute("aria-label", label);
    el.addEventListener("click", onClick);
    return el;
  };
  const same = (a, b) => JSON.stringify([...a].sort()) === JSON.stringify([...b].sort());

  // ---------------------------------------------------------------- fields
  // `touched`: a person chose the value, so it is not filled in any more.
  // `key`: inputs with the same one are the same input, whatever the plugin.
  const makeInput = (def) => {
    const bool = def.type === "bool";
    const el = html("div", bool ? "field bool" : "field");
    const label = html("label");
    let input;
    if (bool) {
      input = html("input");
      input.type = "checkbox";
      label.append(input, ` ${def.label}`);
      el.append(label);
    } else {
      input = html(def.type === "select" ? "select" : "input");
      if (def.type === "select") {
        if (!def.required) input.append(new Option("", ""));
        for (const [value, text] of Object.entries(def.choices)) input.append(new Option(text, value));
      } else {
        input.type = def.type === "number" ? "number" : "text";
        input.placeholder = def.placeholder;
        if (def.min !== null) input.min = def.min;
        if (def.max !== null) input.max = def.max;
      }
      input.id = label.htmlFor = `w-${++ids}`;
      label.append(def.label);
      if (def.required) label.append(" ", html("span", "req", "*"));
      el.append(label, input);
    }
    if (def.help) el.append(html("p", "help", def.help));
    const note = html("p", "help filled");
    el.append(note);
    const field = {
      def, el, note, key: `${def.type}:${def.name}`, touched: false,
      get: () => (bool ? input.checked : input.value.trim()),
      set: (value) => {
        if (bool) input.checked = Boolean(value);
        else input.value = value ?? "";
      },
      accepts: (value) => def.type !== "select" || value in def.choices,
    };
    input.addEventListener("input", () => {
      field.touched = true;
      sync();
    });
    return field;
  };

  const makeHosts = (spec, saved) => {
    const usable = data.hosts[spec.plugin];
    const isUsable = (id) => usable.some((h) => h.id === id);
    // Ones that the plugin cannot use now stay visible, so they can be unticked.
    const gone = saved
      .filter((id) => !isUsable(id))
      .map((id) => ({ id, name: `${data.names[id] ?? id} (not available)` }));
    const el = html("div", "field wide");
    const title = html("span", "label", "Hosts ");
    title.append(html("span", "req", "*"));
    const box = html("div", "pick-list");
    box.setAttribute("role", "group");
    box.setAttribute("aria-label", "Hosts");
    const ticks = [...usable, ...gone].map(({ id, name }) => {
      const tick = html("input");
      tick.type = "checkbox";
      tick.value = id;
      tick.checked = saved.includes(id);
      const label = html("label");
      label.append(tick, html("span", "", name));
      box.append(label);
      return tick;
    });
    if (!ticks.length) {
      box.append(html("p", "muted", "This plugin has no hosts yet. Choose it on a host, or give a host its tag."));
    }
    const note = html("p", "help filled");
    el.append(title, box, note);
    const field = {
      el, note, touched: false,
      get: () => ticks.filter((t) => t.checked).map((t) => t.value),
      set: (ids) => ticks.forEach((t) => (t.checked = ids.includes(t.value))),
      usable: (ids) => ids.filter(isUsable),
    };
    box.addEventListener("change", () => {
      field.touched = true;
      sync();
    });
    return field;
  };

  // Whether to back up the hosts before updates: at first as the settings of the plugins say.
  const makeBackup = (chosen) => {
    const el = html("div", "field");
    const label = html("label", "", "Backup before the updates, such as a snapshot");
    const input = html("select");
    input.id = label.htmlFor = `w-${++ids}`;
    input.append(
      new Option(`As in the plugin settings (now: ${data.backs_up ? "yes" : "no"})`, ""),
      new Option("Yes", "yes"),
      new Option("No", "no"),
    );
    input.value = chosen;
    el.append(label, input, html("p", "help", "If it fails, nothing is installed on that host."));
    return { el, get: () => input.value };
  };

  // ---------------------------------------------------------------- filling in
  const isShown = (step, field) =>
    Object.entries(field.def.when).every(([name, value]) =>
      step.fields.some((f) => f.def.name === name && !f.el.hidden && f.get() === value));

  // `loading`: only find out which of the saved values were filled in. Those are
  // the ones equal to what an earlier step gives; the others stay what they are.
  const sync = (loading = false) => {
    const known = new Map(); // key -> value, and the number of the step it comes from
    let hosts = null;
    inOrder().forEach((step, index) => {
      const number = index + 1;
      for (const f of step.fields) {
        const found = known.get(f.key);
        const from = found && f.accepts(found.value) ? found : null;
        if (loading) f.touched = from?.value !== f.get();
        else if (!f.touched) f.set(from ? from.value : f.def.default);
        const filled = !f.touched && from;
        f.el.hidden = !isShown(step, f);
        f.note.textContent = filled && from.value !== (f.def.default ?? "") ? `Filled in from step ${from.number}` : "";
        const value = f.get();
        if (!f.el.hidden && value !== "") known.set(f.key, { value, number: filled ? from.number : number });
      }
      const h = step.hosts;
      if (!h) return;
      const usable = hosts ? h.usable(hosts.ids) : [];
      if (loading) h.touched = !usable.length || !same(usable, h.get());
      else if (!h.touched) h.set(usable);
      const filled = !h.touched && usable.length > 0;
      h.note.textContent = filled ? `Filled in from step ${hosts.number}` : "";
      const ids = h.get();
      if (ids.length) hosts = { ids, number: filled ? hosts.number : number };
    });
    board.classList.toggle("empty", !steps.size);
  };

  // ---------------------------------------------------------------- steps
  // Of the steps themselves: drawer.js counts what is not saved.
  const changed = () => {
    sync();
    board.dispatchEvent(new Event("change", { bubbles: true }));
  };
  const move = (li, by) => {
    const other = by < 0 ? li.previousElementSibling : li.nextElementSibling;
    if (!other) return;
    if (by < 0) other.before(li);
    else other.after(li);
    changed();
  };
  const makeStep = (spec, saved = null) => {
    const li = html("li", "step");
    const name = spec ? spec.name : `${saved.plugin}.${saved.action}`;
    const head = html("div", "step-head");
    head.draggable = true;
    const title = html("div", "step-title");
    title.append(html("strong", "", name));
    if (spec) title.append(" ", html("code", "", spec.label));
    const up = button("↑", `Move ${name} up`, () => {
      move(li, -1);
      up.focus();
    });
    const down = button("↓", `Move ${name} down`, () => {
      move(li, 1);
      down.focus();
    });
    const remove = button("×", `Remove ${name}`, () => {
      steps.delete(li);
      li.remove();
      changed();
    });
    head.append(title, up, down, remove);
    li.append(head);
    const step = { spec, saved, fields: [], hosts: null };
    if (!spec) {
      li.append(html("p", "warn", "No enabled plugin offers this action now. The step stays as it is until you remove it."));
    } else {
      const body = html("div", "fields");
      if (spec.uses_hosts) {
        step.hosts = makeHosts(spec, saved?.hosts ?? []);
        body.append(step.hosts.el);
      }
      for (const def of spec.inputs) {
        const field = makeInput(def);
        if (saved) field.set(saved.inputs?.[def.name]);
        step.fields.push(field);
        body.append(field.el);
      }
      // Without a plugin that can make backups, what was chosen before stays.
      if (spec.patches && data.backs_up !== null) {
        step.backup = makeBackup(saved?.backup ?? "");
        body.append(step.backup.el);
      }
      if (body.children.length) li.append(body);
    }
    head.addEventListener("dragstart", (e) => startDrag(e, li, li));
    head.addEventListener("dragend", endDrag);
    steps.set(li, step);
    return li;
  };

  // ---------------------------------------------------------------- drag and drop
  // The buttons do the same, for keyboards and touch screens.
  const marker = html("li", "drop-marker");
  let dragged = null; // the <li> of a step to move, or the action to add
  const startDrag = (e, what, image) => {
    dragged = what;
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
    const next = inOrderElements().find((li) => {
      const box = li.getBoundingClientRect();
      return e.clientY < box.top + box.height / 2;
    });
    const placed = marker.isConnected && marker.nextElementSibling === (next ?? null);
    if (!placed) board.insertBefore(marker, next ?? null);
  });
  zone.addEventListener("dragleave", (e) => {
    if (!zone.contains(e.relatedTarget)) marker.remove();
  });
  zone.addEventListener("drop", (e) => {
    if (!dragged) return;
    e.preventDefault();
    const li = dragged instanceof Element ? dragged : makeStep(dragged);
    if (marker.isConnected) marker.replaceWith(li);
    else board.append(li);
    endDrag();
    changed();
  });
  const inOrderElements = () => [...board.children].filter((li) => steps.has(li));

  // ---------------------------------------------------------------- actions
  const offered = data.actions.map((spec) => {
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
    list.append(li);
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

  // Also for drawer.js, to see whether something changed.
  form.extra = () =>
    JSON.stringify(
      inOrder().map(({ spec, saved, fields, hosts, backup }) => {
        if (!spec) return saved;
        const given = fields.filter((f) => !f.el.hidden && f.get() !== "").map((f) => [f.def.name, f.get()]);
        return {
          plugin: spec.plugin,
          action: spec.short_name,
          hosts: hosts?.get() ?? [],
          inputs: Object.fromEntries(given),
          backup: backup?.get() ?? saved?.backup ?? "",
        };
      }),
    );
  form.addEventListener("submit", () => {
    form.elements.steps.value = form.extra();
  });

  for (const saved of data.steps) {
    const spec = data.actions.find((a) => a.plugin === saved.plugin && a.short_name === saved.action);
    board.append(makeStep(spec, saved));
  }
  sync(true);
  filter();
};
