// Progressive enhancement only: every page works without this file, except
// resizing the sidebar, new toasts and the dashboard (dashboard.js).
(() => {
  const root = document.documentElement;
  const toggle = document.getElementById("nav-toggle");
  const sidebar = document.getElementById("sidebar");

  if (toggle && sidebar) {
    // Collapsed, the sidebar is an icon rail that opens over the page on hover (majakka.css).
    // On narrow screens it always is one, and the button opens it for a moment. On wide screens the choice is remembered.
    const narrow = window.matchMedia("(max-width: 800px)");
    const sync = () => {
      const expanded = narrow.matches
        ? root.classList.contains("nav-open")
        : !root.classList.contains("nav-collapsed");
      const text = expanded ? "Collapse the sidebar" : "Keep the sidebar open";
      toggle.setAttribute("aria-expanded", String(expanded));
      toggle.title = text;
      toggle.setAttribute("aria-label", text);
    };
    const closeOverlay = () => {
      root.classList.remove("nav-open");
      sync();
    };

    toggle.addEventListener("click", () => {
      if (narrow.matches) {
        root.classList.toggle("nav-open");
      } else {
        const collapsed = root.classList.toggle("nav-collapsed");
        const value = collapsed ? "collapsed" : "expanded";
        document.cookie = `majakka_nav=${value}; path=/; max-age=31536000; samesite=lax`;
      }
      sync();
    });
    document.addEventListener("click", (e) => {
      if (!sidebar.contains(e.target)) closeOverlay();
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") closeOverlay();
    });
    narrow.addEventListener("change", closeOverlay);
    sync();
  }

  // The long name of a plugin or of the user in the sidebar, or the short one if that does not fit.
  const fit = new ResizeObserver((entries) => {
    for (const { target } of entries) {
      if (target.clientWidth < 2) continue; // icons only
      target.textContent = target.dataset.long;
      if (target.scrollWidth > target.clientWidth) target.textContent = target.dataset.short;
    }
  });
  for (const label of document.querySelectorAll(".sidebar [data-short]")) {
    label.dataset.long = label.textContent;
    fit.observe(label);
  }

  // The order of the sidebar, within each section: drag the entries, or move them with the arrow keys.
  const tools = document.getElementById("nav-tools");
  if (tools) {
    const sections = [...sidebar.querySelectorAll("[data-nav]")];
    const entries = (section) => [...section.querySelectorAll("[data-move]")];
    const all = () => sections.flatMap(entries);
    const arranging = () => sidebar.classList.contains("arranging");
    let before = [];
    const edit = (on) => {
      sidebar.classList.toggle("arranging", on);
      for (const el of all()) el.draggable = !on; // no browser drag of the link itself
    };
    const save = async (order) => {
      const body = new FormData();
      body.set("csrf", document.getElementById("toasts").dataset.csrf);
      body.set("order", JSON.stringify(order));
      try {
        const response = await fetch("/sidebar", { method: "POST", body });
        if (response.ok && !response.redirected) return true;
      } catch {
        // said below
      }
      window.majakka.toast({ message: "The order could not be saved. Reload the page and try again.", level: "error", persistent: true });
      return false;
    };
    const actions = {
      edit: () => {
        before = sections.map((s) => [s, entries(s)]);
        edit(true);
      },
      cancel: () => {
        for (const [section, items] of before) section.append(...items);
        edit(false);
      },
      save: async () => {
        const order = sections.map((s) => [s.dataset.nav, entries(s).map((a) => a.getAttribute("href"))]);
        if (await save(Object.fromEntries(order))) edit(false);
      },
      reset: async () => {
        if (await save({})) location.reload();
      },
    };
    tools.addEventListener("click", (e) => actions[e.target.closest("[data-nav-do]")?.dataset.navDo]?.());
    sidebar.addEventListener("click", (e) => {
      if (arranging() && e.target.closest("[data-move]")) e.preventDefault();
    });
    sidebar.addEventListener("pointerdown", (e) => {
      const item = e.target.closest("[data-move]");
      if (!arranging() || !item || e.button !== 0) return;
      e.preventDefault();
      item.focus();
      item.classList.add("dragging");
      const section = item.closest("[data-nav]"); // it stays in there
      const move = (m) => {
        const next = entries(section).find((other) => {
          const box = other.getBoundingClientRect();
          return other !== item && m.clientY < box.top + box.height / 2;
        });
        if (next) {
          if (next.previousElementSibling !== item) next.before(item);
        } else if (section.lastElementChild !== item) section.append(item);
      };
      const end = () => {
        item.classList.remove("dragging");
        document.removeEventListener("pointermove", move);
        document.removeEventListener("pointerup", end);
        document.removeEventListener("pointercancel", end);
      };
      document.addEventListener("pointermove", move);
      document.addEventListener("pointerup", end);
      document.addEventListener("pointercancel", end);
    });
    sidebar.addEventListener("keydown", (e) => {
      const item = e.target.closest("[data-move]");
      const step = { ArrowUp: -1, ArrowDown: 1 }[e.key];
      if (!arranging() || !item || !step) return;
      e.preventDefault();
      const items = entries(item.closest("[data-nav]"));
      const other = items[items.indexOf(item) + step];
      if (other) step < 0 ? other.before(item) : other.after(item);
      item.focus();
    });
  }

  // Toasts. Transient ones fade, unless someone is reading them; persistent ones
  // stay until dismissed. Those with an id come from the server, which remembers
  // who dismissed them.
  const toasts = document.getElementById("toasts");
  if (toasts) {
    const FADE_AFTER = 6000;
    const POLL_EVERY = 10000;
    const SEEN = "majakka_toast_seen"; // per tab: newest transient toast shown
    const seen = () => Number(sessionStorage.getItem(SEEN) ?? 0);

    const activate = (el, persistent, id) => {
      const close = document.createElement("button");
      close.type = "button";
      close.setAttribute("aria-label", "Dismiss");
      close.textContent = "\u00d7";
      close.addEventListener("click", () => {
        el.remove();
        if (!persistent || !id) return;
        const body = new FormData();
        body.set("csrf", toasts.dataset.csrf);
        // If this fails the toast comes back with the next poll.
        fetch(`/toasts/${id}/dismiss`, { method: "POST", body, keepalive: true }).catch(() => {});
      });
      el.append(close);
      if (persistent) return;
      let timer;
      const wait = () => {
        clearTimeout(timer);
        timer = setTimeout(() => el.remove(), FADE_AFTER);
      };
      for (const on of ["pointerenter", "focusin"]) el.addEventListener(on, () => clearTimeout(timer));
      for (const off of ["pointerleave", "focusout"]) el.addEventListener(off, wait);
      wait();
    };

    const toast = ({ id, source, message, level = "info", persistent = false, job = null }) => {
      if (id) {
        if (!persistent) sessionStorage.setItem(SEEN, Math.max(seen(), id));
        if (toasts.querySelector(`[data-id="${id}"]`)) return;
      }
      const el = document.createElement("div");
      el.className = `toast toast-${level}`;
      if (id) el.dataset.id = id;
      if (persistent) el.dataset.persistent = "";
      const text = document.createElement("span");
      if (source) {
        const from = document.createElement("small");
        from.textContent = source;
        text.append(from);
      }
      text.append(message); // as text: plugins may pass on what a host said
      if (job) {
        const link = document.createElement("a");
        link.href = `/jobs/${encodeURIComponent(job)}?from=${encodeURIComponent(location.pathname + location.search)}`;
        link.textContent = "Show the job";
        text.append(" ", link);
      }
      el.append(text);
      activate(el, persistent, id);
      toasts.append(el);
    };
    window.majakka = { toast };

    for (const el of toasts.querySelectorAll(".toast")) activate(el, "persistent" in el.dataset);

    let timer;
    const poll = async () => {
      clearTimeout(timer);
      if (document.hidden) return; // resumes when the tab is shown again
      try {
        const response = await fetch(`/toasts?after=${seen()}`);
        if (response.redirected) return; // signed out
        if (response.ok) {
          const found = await response.json();
          found.forEach(toast);
          // Dismissed in another tab.
          const ids = new Set(found.map((t) => String(t.id)));
          for (const el of toasts.querySelectorAll("[data-id][data-persistent]")) {
            if (!ids.has(el.dataset.id)) el.remove();
          }
        }
      } catch {
        // Majakka may be restarting: try again later.
      }
      timer = setTimeout(poll, POLL_EVERY);
    };
    document.addEventListener("visibilitychange", poll);
    poll();
  }

  // Majakka's own address: the browser knows it, the server behind a proxy may not.
  for (const input of document.querySelectorAll("[data-browser-origin]")) {
    input.value = window.location.origin;
  }

  // Times come from the server in UTC. Show them in the browser's time zone: the text of
  // <time data-local-time>, and any time in the tooltip of an element with data-local-title.
  const two = (n) => String(n).padStart(2, "0");
  const zoneName = new Intl.DateTimeFormat(undefined, { timeZoneName: "short" });
  const localTime = (at) => {
    const date = [at.getFullYear(), two(at.getMonth() + 1), two(at.getDate())].join("-");
    const time = [at.getHours(), at.getMinutes(), at.getSeconds()].map(two).join(":");
    const zone = zoneName.formatToParts(at).find((p) => p.type === "timeZoneName");
    return `${date} ${time} ${zone?.value ?? ""}`.trim();
  };
  const localTimes = (root) => {
    for (const el of root.querySelectorAll("time[data-local-time]")) {
      const at = new Date(el.dateTime);
      if (!Number.isNaN(at.getTime())) el.textContent = localTime(at);
    }
    for (const el of root.querySelectorAll("[data-local-title]")) {
      for (const name of ["title", "aria-label"]) {
        const text = el.getAttribute(name);
        if (!text) continue;
        el.setAttribute(name, text.replace(/(\d{4}-\d\d-\d\d) (\d\d:\d\d:\d\d) UTC/g,
          (_, date, time) => localTime(new Date(`${date}T${time}Z`))));
      }
    }
  };
  localTimes(document);
  window.majakka = { ...window.majakka, localTimes }; // for contents that are loaded later

  // The host form has the settings of every OS type: show those of the chosen one,
  // and fields with data-when only for the choices they belong to.
  const typeSelect = document.querySelector("[data-os-type-select]");
  if (typeSelect) {
    const form = typeSelect.form;
    const sync = () => {
      for (const set of form.querySelectorAll("[data-os-type]")) {
        set.hidden = set.disabled = set.dataset.osType !== typeSelect.value;
        const chosen = (name) => form.elements[`${set.dataset.osType}.${name}`]?.value;
        // Majakka makes the credentials itself: don't ask for them.
        const later = chosen("credentials") === "later";
        for (const field of set.querySelectorAll("[data-when], [data-login]")) {
          const when = Object.entries(JSON.parse(field.dataset.when ?? "{}"));
          field.hidden = (later && "login" in field.dataset) || !when.every(([name, value]) => chosen(name) === value);
          for (const el of field.querySelectorAll("input, select, textarea")) el.disabled = field.hidden;
        }
      }
    };
    form.addEventListener("change", sync);
    sync();
  }

  // The host form: tick the plugins that claim the host by one of its tags, or its OS type. Those
  // cannot be unticked here. A choice made by hand is kept, for when the tag goes.
  const tagInput = document.getElementById("f-tags");
  const claims = [...document.querySelectorAll("#plugin-list [data-claims]")].map((row) => {
    const box = row.querySelector("input");
    const note = row.querySelector("small");
    const chosen = document.createElement("input"); // a disabled checkbox is not sent
    chosen.type = "hidden";
    chosen.name = box.name;
    chosen.value = box.value;
    row.append(chosen);
    const state = { row, box, note, chosen, text: note?.innerHTML, byHand: box.checked };
    box.addEventListener("change", () => (state.byHand = box.checked));
    return state;
  });
  if (tagInput && claims.length) {
    const sync = () => {
      const entered = new Set(tagInput.value.split(",").map((t) => t.trim().toLowerCase()).filter(Boolean));
      for (const { row, box, note, chosen, text, byHand } of claims) {
        const byType = row.dataset.claimsTypes.split(" ").includes(typeSelect?.value || "-");
        const claimed = byType || entered.has(row.dataset.claims.toLowerCase());
        row.classList.toggle("claimed", claimed);
        box.disabled = claimed;
        box.checked = claimed || byHand;
        chosen.disabled = !(claimed && byHand);
        if (!note) continue;
        if (byType) note.textContent = "✓ selected by the OS type";
        else if (claimed) note.textContent = `✓ selected by the tag ${row.dataset.claims}`;
        else note.innerHTML = text;
      }
    };
    tagInput.addEventListener("input", sync);
    typeSelect?.addEventListener("change", sync);
    sync();
  }

  // A click on the title of a column sorts the table, and a second one turns that around. Not for
  // the tables of panels: they can have more pages, so the server sorts them (dashboard.js).
  const collator = new Intl.Collator("en", { numeric: true, sensitivity: "base" });
  const sortValue = (cell) => {
    if (!cell) return "";
    const text = cell.dataset.sort ?? cell.querySelector("time")?.dateTime ?? cell.textContent.trim();
    if (text) return ["-", "?"].includes(text) ? "" : text;
    const hint = cell.querySelector("[title], [aria-label]"); // only an icon
    return hint?.title || hint?.getAttribute("aria-label") || "";
  };
  document.addEventListener("click", (e) => {
    const button = e.target.closest("button.sort");
    if (!button || button.closest(".panel")) return;
    const th = button.closest("th");
    const table = th.closest("table");
    const down = th.getAttribute("aria-sort") === "ascending";
    for (const other of table.tHead.querySelectorAll("[aria-sort]")) other.removeAttribute("aria-sort");
    th.setAttribute("aria-sort", down ? "descending" : "ascending");
    for (const body of table.tBodies) {
      const rows = [...body.rows].map((row) => [sortValue(row.cells[th.cellIndex]), row]);
      rows.sort(([a], [b]) => {
        if (!a || !b) return Number(!a) - Number(!b); // empty ones are always last
        return down ? collator.compare(b, a) : collator.compare(a, b);
      });
      body.append(...rows.map(([, row]) => row));
    }
  });

  // The button at the end of the column titles (_tables.html): which columns to show. The menu
  // changes every table with the same id, and the server keeps what differs from the usual.
  const menu = document.getElementById("column-menu");
  if (menu) {
    const list = menu.querySelector("[data-list]");
    let opener = null;
    let table = null; // its id: a panel may load again while the menu is open
    let choice = {};
    let sending = Promise.resolve(); // one by one, so that the last choice wins
    const found = () => document.querySelectorAll(`table[data-table-id="${CSS.escape(table)}"]`);
    const isShown = (th) => choice[th.dataset.column] ?? "usual" in th.dataset;
    const apply = () => {
      for (const el of found()) {
        el.dataset.choice = JSON.stringify(choice);
        for (const th of el.tHead.querySelectorAll("[data-column]")) {
          el.classList.toggle(`hide-${th.dataset.place}`, !isShown(th));
        }
      }
      window.dispatchEvent(new Event("majakka:columns"));
    };
    const oneStays = () => {
      const on = list.querySelectorAll("input:checked");
      for (const box of list.querySelectorAll("input")) box.disabled = on.length === 1 && box.checked;
    };
    const fill = () => {
      const titles = found()[0]?.tHead.querySelectorAll("[data-column]") ?? [];
      list.replaceChildren(...[...titles].map((th) => {
        const label = document.createElement("label");
        const box = document.createElement("input");
        box.type = "checkbox";
        box.checked = isShown(th);
        box.dataset.title = th.dataset.column;
        box.dataset.usual = String("usual" in th.dataset);
        label.append(box, th.dataset.column);
        return label;
      }));
      oneStays();
    };
    const save = () => {
      const body = new FormData();
      body.set("csrf", document.getElementById("toasts").dataset.csrf);
      body.set("table", table);
      body.set("columns", JSON.stringify(choice));
      sending = sending.then(async () => {
        try {
          const response = await fetch("/tables/columns", { method: "POST", body, keepalive: true });
          if (response.ok && !response.redirected) return;
        } catch {
          // said below
        }
        window.majakka.toast({ message: "The columns could not be saved. Reload the page and try again.", level: "error", persistent: true });
      });
    };
    document.addEventListener("click", (e) => {
      const button = e.target.closest("[data-choose-columns]");
      if (!button) return;
      if (opener !== button) {
        if (opener) opener.popoverTargetElement = null;
        opener = button;
        button.popoverTargetElement = menu; // the browser opens and closes it
      }
      if (menu.matches(":popover-open")) return;
      const own = button.closest("table");
      table = own.dataset.tableId;
      choice = JSON.parse(own.dataset.choice);
      fill();
      const box = button.getBoundingClientRect();
      const { clientWidth, clientHeight } = root;
      const below = clientHeight - box.bottom;
      const above = below < 260 && box.top > below;
      menu.style.right = `${Math.max(8, clientWidth - box.right)}px`;
      menu.style.top = above ? "auto" : `${box.bottom + 4}px`;
      menu.style.bottom = above ? `${clientHeight - box.top + 4}px` : "auto";
      menu.style.maxHeight = `${(above ? box.top : below) - 12}px`;
    });
    list.addEventListener("change", ({ target: box }) => {
      const usual = box.dataset.usual === "true";
      if (box.checked === usual) delete choice[box.dataset.title];
      else choice[box.dataset.title] = box.checked;
      oneStays();
      apply();
      save();
    });
    menu.querySelector("[data-usual-columns]").addEventListener("click", () => {
      choice = {};
      fill();
      apply();
      save();
    });
    window.addEventListener("scroll", () => {
      if (menu.matches(":popover-open")) menu.hidePopover();
    });
  }

  // <section data-fit-screen="name">: a long table grows until the bottom of the window, and then
  // scrolls. Its handle gives it a height instead. The browser remembers that, not the server:
  // what is right depends on the screen.
  for (const card of document.querySelectorAll("[data-fit-screen]")) {
    const handle = card.querySelector(".table-resize");
    const key = `majakka.height.${card.dataset.fitScreen}`;
    const LOWEST = 160; // pixels
    const LOWEST_USUAL = 320; // if there is hardly any room below the panels
    let chosen = null;
    try {
      chosen = Number(localStorage.getItem(key)) || null;
    } catch { /* storage is off: the height lasts until the page is left */ }
    const remember = () => {
      try {
        if (chosen) localStorage.setItem(key, chosen);
        else localStorage.removeItem(key);
      } catch { /* see above */ }
    };
    const fit = () => {
      const below = parseFloat(getComputedStyle(card.parentElement).paddingBottom);
      const top = card.getBoundingClientRect().top + window.scrollY;
      card.style.height = chosen ? `${chosen}px` : "";
      card.style.maxHeight = chosen ? "" : `${Math.max(LOWEST_USUAL, Math.floor(window.innerHeight - top - below))}px`;
    };
    const choose = (height) => {
      chosen = Math.max(LOWEST, Math.round(height));
      fit();
    };
    handle.addEventListener("pointerdown", (e) => {
      if (e.button !== 0) return;
      e.preventDefault();
      const from = card.offsetHeight - e.clientY - window.scrollY;
      const move = (m) => choose(from + m.clientY + window.scrollY);
      const end = () => {
        card.classList.remove("resizing");
        handle.removeEventListener("pointermove", move);
        remember();
      };
      card.classList.add("resizing");
      handle.setPointerCapture(e.pointerId);
      handle.addEventListener("pointermove", move);
      handle.addEventListener("lostpointercapture", end, { once: true });
    });
    handle.addEventListener("keydown", (e) => {
      const step = { ArrowUp: -44, ArrowDown: 44 }[e.key]; // half a row of the panels
      if (!step) return;
      e.preventDefault();
      choose(card.offsetHeight + step);
      remember();
    });
    handle.addEventListener("dblclick", () => {
      chosen = null;
      fit();
      remember();
    });
    window.addEventListener("resize", fit);
    const above = document.getElementById("dashboard"); // its panels get their size later
    if (above) new ResizeObserver(fit).observe(above);
    fit();
  }

  // <form data-confirm="question">
  for (const form of document.querySelectorAll("form[data-confirm]")) {
    form.addEventListener("submit", (e) => {
      if (!window.confirm(form.dataset.confirm)) e.preventDefault();
    });
  }
})();
