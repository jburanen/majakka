// Progressive enhancement only: every page works without this file, except
// resizing the sidebar, new toasts and the dashboard (dashboard.js).
(() => {
  const root = document.documentElement;
  const toggle = document.getElementById("nav-toggle");
  const sidebar = document.getElementById("sidebar");

  if (toggle && sidebar) {
    // On narrow screens the sidebar is an icon rail that opens over the page;
    // that state is temporary. On wide screens the choice is remembered.
    const narrow = window.matchMedia("(max-width: 800px)");
    const sync = () => {
      const expanded = narrow.matches
        ? root.classList.contains("nav-open")
        : !root.classList.contains("nav-collapsed");
      const text = expanded ? "Collapse" : "Expand";
      toggle.setAttribute("aria-expanded", String(expanded));
      toggle.querySelector(".label").textContent = text;
      toggle.title = `${text} sidebar`;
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

    const toast = ({ id, source, message, level = "info", persistent = false }) => {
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

  // <time data-local-time>: from UTC to the browser's time zone. UTC stays as the tooltip.
  for (const el of document.querySelectorAll("time[data-local-time]")) {
    const at = new Date(el.dateTime);
    if (Number.isNaN(at.getTime())) continue;
    const two = (n) => String(n).padStart(2, "0");
    const date = [at.getFullYear(), two(at.getMonth() + 1), two(at.getDate())].join("-");
    const time = [at.getHours(), at.getMinutes(), at.getSeconds()].map(two).join(":");
    const zone = new Intl.DateTimeFormat(undefined, { timeZoneName: "short" })
      .formatToParts(at)
      .find((p) => p.type === "timeZoneName");
    el.title = el.textContent;
    el.textContent = `${date} ${time} ${zone?.value ?? ""}`.trim();
  }

  // The target form has the settings of every kind: show those of the chosen one,
  // and fields with data-when only for the choices they belong to.
  const kindSelect = document.querySelector("[data-kind-select]");
  if (kindSelect) {
    const form = kindSelect.form;
    const sync = () => {
      for (const set of form.querySelectorAll("[data-kind]")) {
        set.hidden = set.disabled = set.dataset.kind !== kindSelect.value;
        const chosen = (name) => form.elements[`${set.dataset.kind}.${name}`]?.value;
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

  // The target form: say which plugins use the target because of a tag anyway.
  const tagInput = document.getElementById("f-tags");
  const hints = document.querySelectorAll("[data-auto-tags]");
  if (tagInput && hints.length) {
    const sync = () => {
      const entered = new Set(tagInput.value.split(",").map((t) => t.trim().toLowerCase()));
      for (const hint of hints) {
        const tags = JSON.parse(hint.dataset.autoTags);
        const match = tags.find((t) => entered.has(t.toLowerCase()));
        hint.textContent = match ? `✓ by tag ${match}` : `or tag ${tags.join(", ")}`;
      }
    };
    tagInput.addEventListener("input", sync);
    sync();
  }

  // <input type="checkbox" data-select-all="name"> ticks every checkbox of that name.
  for (const all of document.querySelectorAll("[data-select-all]")) {
    const boxes = [...document.getElementsByName(all.dataset.selectAll)];
    const sync = () => {
      const ticked = boxes.filter((b) => b.checked).length;
      all.checked = ticked > 0 && ticked === boxes.length;
      all.indeterminate = ticked > 0 && ticked < boxes.length;
    };
    all.addEventListener("change", () => boxes.forEach((b) => (b.checked = all.checked)));
    boxes.forEach((b) => b.addEventListener("change", sync));
    sync();
  }
})();
