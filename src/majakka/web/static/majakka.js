// Progressive enhancement only: every page works without this file, except
// resizing the sidebar, new toasts and the dashboard (dashboard.js).
(() => {
  const root = document.documentElement;
  const toggle = document.getElementById("nav-toggle");
  const sidebar = document.getElementById("sidebar");

  // Links to other sites open in a new tab, also those that a plugin or a script made without saying so. Their icon is
  // in majakka.css.
  document.addEventListener("click", (e) => {
    const link = e.target.closest?.("a[href]");
    if (!link || link.target || !/^https?:$/.test(link.protocol) || link.origin === location.origin) return;
    link.target = "_blank";
    link.relList.add("noopener");
  }, true);

  // Sign-in page: opening the username and password section goes straight to its first field.
  document.getElementById("password-login")?.addEventListener("toggle", (e) => {
    if (e.target.open) document.getElementById("u").focus();
  });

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
      document.getElementById("phone-menu")?.setAttribute("aria-expanded", String(expanded));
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
    // On a phone there is a bar at the bottom in place of the sidebar, with a button that opens it.
    const menu = document.getElementById("phone-menu");
    menu?.addEventListener("click", (e) => {
      e.stopPropagation(); // or the click outside the sidebar closes it again
      root.classList.toggle("nav-open");
      sync();
      if (root.classList.contains("nav-open")) sidebar.querySelector("a").focus({ preventScroll: true });
    });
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

  // The entries between the brand and the user scroll when they are taller than the window. A
  // shade with an arrow at the top or bottom says that there is more that way.
  const scroller = sidebar?.querySelector(".nav-scroll");
  if (scroller) {
    const mark = () => {
      const { scrollTop, scrollHeight, clientHeight } = scroller;
      scroller.classList.toggle("scrolls", scrollHeight > clientHeight + 1); // offers the categories
      scroller.classList.toggle("more-above", scrollTop > 1);
      scroller.classList.toggle("more-below", scrollTop + clientHeight < scrollHeight - 1);
    };
    scroller.addEventListener("scroll", mark, { passive: true });
    new ResizeObserver(mark).observe(scroller);
    new MutationObserver(mark).observe(scroller, { childList: true, subtree: true, attributes: true, attributeFilter: ["class"] });
    // The page that is open stays in view.
    scroller.querySelector("[aria-current]")?.scrollIntoView({ block: "nearest" });
    mark();
  }

  // The order of the sidebar, within each section: drag the entries, or move them with the arrow keys.
  // The eye of an entry hides it or shows it again.
  const tools = document.getElementById("nav-tools");
  if (tools) {
    const sections = [...sidebar.querySelectorAll("[data-nav]")];
    const entries = (section) => [...section.querySelectorAll("[data-move]")];
    const box = (section) => section.querySelector(".nav-scroll") ?? section; // what holds the entries
    const all = () => sections.flatMap(entries);
    const arranging = () => sidebar.classList.contains("arranging");
    const link = (item) => item.querySelector("a");
    const isShown = (item) => !item.classList.contains("off");
    const show = (item, on) => {
      item.classList.toggle("off", !on);
      const eye = item.querySelector(".nav-eye");
      if (!eye) return;
      eye.title = on ? eye.dataset.hide : eye.dataset.show;
      eye.setAttribute("aria-label", eye.title);
    };
    let before = [];
    let shownBefore = new Map();
    const edit = (on) => {
      sidebar.classList.toggle("arranging", on);
      for (const el of all()) link(el).draggable = !on; // no browser drag of the link itself
    };
    const save = async (order, shown = {}) => {
      const body = new FormData();
      body.set("csrf", document.getElementById("toasts").dataset.csrf);
      body.set("order", JSON.stringify(order));
      body.set("shown", JSON.stringify(shown));
      try {
        const response = await fetch("/sidebar", { method: "POST", body });
        if (response.ok && !response.redirected) return true;
      } catch {
        // said below
      }
      window.majakka.toast({ message: "The sidebar could not be saved. Reload the page and try again.", level: "error", persistent: true });
      return false;
    };
    const actions = {
      edit: () => {
        before = sections.map((s) => [s, entries(s)]);
        shownBefore = new Map(all().map((item) => [item, isShown(item)]));
        edit(true);
      },
      cancel: () => {
        for (const [section, items] of before) box(section).append(...items);
        for (const [item, on] of shownBefore) show(item, on);
        edit(false);
      },
      save: async () => {
        const order = sections.map((s) => [s.dataset.nav, entries(s).map((item) => link(item).getAttribute("href"))]);
        const changed = all().filter((item) => isShown(item) !== shownBefore.get(item));
        const shown = changed.map((item) => [link(item).getAttribute("href"), isShown(item)]);
        if (!(await save(Object.fromEntries(order), Object.fromEntries(shown)))) return;
        edit(false);
        if (changed.length && location.pathname === "/plugins") location.reload(); // it has the same eyes
      },
      reset: async () => {
        if (await save({})) location.reload();
      },
    };
    tools.addEventListener("click", (e) => actions[e.target.closest("[data-nav-do]")?.dataset.navDo]?.());
    sidebar.addEventListener("click", (e) => {
      const item = e.target.closest("[data-move]");
      if (!arranging() || !item) return;
      e.preventDefault();
      if (e.target.closest(".nav-eye")) show(item, !isShown(item));
    });
    sidebar.addEventListener("pointerdown", (e) => {
      const item = e.target.closest("[data-move]");
      if (!arranging() || !item || e.button !== 0 || e.target.closest(".nav-eye")) return;
      e.preventDefault();
      link(item).focus();
      item.classList.add("dragging");
      const section = item.closest("[data-nav]"); // it stays in there
      const move = (m) => {
        const next = entries(section).find((other) => {
          const box = other.getBoundingClientRect();
          return other !== item && m.clientY < box.top + box.height / 2;
        });
        if (next) {
          if (next.previousElementSibling !== item) next.before(item);
        } else if (box(section).lastElementChild !== item) box(section).append(item);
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
      e.target.focus();
    });
  }

  // Toasts. Transient ones fade, unless someone is reading them; persistent ones
  // stay until dismissed. Those with an id come from the server, which remembers
  // who dismissed them.
  let live = false; // whether the server says what changes, see connect()
  const toasts = document.getElementById("toasts");
  if (toasts) {
    const FADE_AFTER = 6000;
    // How often to ask, in case the live updates do not get through, such as with a proxy that
    // holds them back; and while they do, in case one got lost.
    const POLL_EVERY = 10000;
    const POLL_LIVE = 60000;
    const SEEN = "majakka_toast_seen"; // per tab: newest transient toast shown
    const seen = () => Number(sessionStorage.getItem(SEEN) ?? 0);

    // The bell in the title bar has a dot while there are warnings or errors that the user did not dismiss.
    let notices = 0; // all, also those without a dot
    let alerts = 0;
    const showNotices = (count, n) => {
      notices = count;
      alerts = n;
      const bell = document.getElementById("bell");
      if (!bell) return;
      bell.querySelector(".bell-dot").hidden = !n;
      bell.setAttribute("aria-label", n ? `Notifications, ${n} ${n === 1 ? "warning or error" : "warnings or errors"}` : "Notifications");
    };
    // If this fails, they are back in the notifications, and a persistent toast with the next poll.
    const dismiss = (address, fields = {}) => {
      const body = new FormData();
      body.set("csrf", toasts.dataset.csrf);
      for (const [name, value] of Object.entries(fields)) body.set(name, value);
      return fetch(address, { method: "POST", body, keepalive: true }).then(poll, () => {});
    };
    // In the drawer with the notifications.
    document.addEventListener("click", (e) => {
      const button = e.target instanceof Element ? e.target.closest("[data-dismiss], [data-dismiss-all]") : null;
      if (!button) return;
      const all = "dismissAll" in button.dataset;
      const drawer = button.closest("#drawer");
      const items = all ? [...drawer.querySelectorAll("[data-notice]")] : [button.closest("[data-notice]")];
      const [{ dataset: { notice: newest } }] = items;
      const next = all ? null : items[0].nextElementSibling ?? items[0].previousElementSibling;
      const gone = items.filter((item) => item.matches(".toast-warning, .toast-error")).length;
      for (const item of items) {
        toasts.querySelector(`[data-id="${item.dataset.notice}"], [data-flash="${item.dataset.notice}"]`)?.remove();
        item.remove();
      }
      (next?.querySelector("[data-dismiss]") ?? drawer).focus();
      showNotices(Math.max(0, notices - items.length), Math.max(0, alerts - gone));
      if (all) dismiss("/notifications/dismiss", { until: newest });
      else dismiss(`/toasts/${newest}/dismiss`);
    });

    const activate = (el, persistent, id) => {
      const close = document.createElement("button");
      close.type = "button";
      close.setAttribute("aria-label", "Dismiss");
      close.textContent = "\u00d7";
      close.addEventListener("click", () => {
        el.remove();
        if (id) dismiss(`/toasts/${id}/dismiss`);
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

    // Nothing for a button that only opened something: the answer has no toast then.
    const toast = (given) => given && showToast(given);
    const showToast = ({ id, source, message, level = "info", persistent = false, job = null }) => {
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

    // Those that came with the page. The poll does not have to bring them again.
    for (const el of toasts.querySelectorAll(".toast")) {
      sessionStorage.setItem(SEEN, Math.max(seen(), el.dataset.flash));
      activate(el, "persistent" in el.dataset, el.dataset.flash);
    }

    // Settings: entering a theme colour as hex chooses "another colour", and shows it.
    document.addEventListener("input", (e) => {
      if (!e.target.name?.endsWith("accent_own")) return;
      const own = e.target.closest(".swatch");
      own.querySelector("input[type=radio]").checked = true;
      const hex = e.target.value.trim().replace(/^#?/, "#");
      const dot = own.querySelector("span");
      if (/^#([0-9a-f]{3}|[0-9a-f]{6})$/i.test(hex)) dot.style.background = hex;
      else dot.removeAttribute("style");
    });

    // A spinner on Jobs in the sidebar while jobs are queued or running.
    const POLL_BUSY = 3000;
    const spinner = document.getElementById("jobs-busy");
    let busy = 0;
    const showJobs = (n) => {
      if (!spinner) return;
      spinner.hidden = !n;
      const what = n === 1 ? "1 job is running" : `${n} jobs are running`;
      spinner.title = what;
      // How many, to the left of it. Not on the plugins: they only have the spinner.
      spinner.querySelector("[data-busy-count]").textContent = n ? numberFormat().format(n) : "";
      spinner.setAttribute("aria-label", n ? what : "");
    };

    // And on each plugin in the sidebar while one of its actions runs in a job.
    const showPlugins = (ids) => {
      for (const el of document.querySelectorAll("[data-busy-plugin]")) {
        const on = el.dataset.busyPlugin.split(" ").some((id) => ids.includes(id)); // a category has more
        el.hidden = !on;
        el.title = on ? "An action of a plugin is running" : "";
        el.setAttribute("aria-label", el.title);
      }
    };

    let timer;
    let polling = false;
    let again = false; // something changed while it was asking
    const poll = async () => {
      clearTimeout(timer);
      if (document.hidden) return; // resumes when the tab is shown again
      if (polling) {
        again = true;
        return;
      }
      polling = true;
      again = false;
      try {
        const response = await fetch(`/toasts?after=${seen()}`);
        if (response.redirected) { // signed out
          disconnect();
          return;
        }
        busy = Number(response.headers.get("X-Majakka-Jobs") ?? 0);
        showJobs(busy);
        showPlugins((response.headers.get("X-Majakka-Plugins") ?? "").split(",").filter(Boolean));
        if (response.ok) {
          const found = await response.json();
          const count = Number(response.headers.get("X-Majakka-Notices") ?? 0);
          const other = count !== notices || found.some((t) => !toasts.querySelector(`[data-id="${t.id}"]`));
          showNotices(count, Number(response.headers.get("X-Majakka-Alerts") ?? 0));
          if (other) document.dispatchEvent(new CustomEvent("majakka:notices"));
          found.forEach(toast);
          // Dismissed in another tab.
          const ids = new Set(found.map((t) => String(t.id)));
          for (const el of toasts.querySelectorAll("[data-id][data-persistent]")) {
            if (!ids.has(el.dataset.id)) el.remove();
          }
        }
      } catch {
        // Majakka may be restarting: try again later.
      } finally {
        polling = false;
      }
      // Sooner while jobs run, so that the spinner stops soon after they end.
      timer = setTimeout(poll, again ? 0 : live ? POLL_LIVE : busy ? POLL_BUSY : POLL_EVERY);
    };

    // Live updates: the server says what changed (web/live_routes.py), and the page asks for it.
    const SILENT_AFTER = 45000; // the server says something every 20 seconds
    const RETRY = 60000; // after the browser gave up
    let source = null;
    let silence;
    let retry;
    const tell = (topic, id = "") => {
      if (topic === "busy" || topic === "toasts" || topic === "ready") poll();
      document.dispatchEvent(new CustomEvent("majakka:live", { detail: { topic, id } }));
    };
    const lost = () => {
      clearTimeout(silence);
      if (!live) return;
      live = false;
      poll(); // from now on it asks more often
      document.dispatchEvent(new CustomEvent("majakka:live", { detail: { topic: "lost", id: "" } }));
    };
    const heard = () => {
      live = true;
      clearTimeout(silence);
      silence = setTimeout(lost, SILENT_AFTER);
    };
    const disconnect = () => {
      clearTimeout(silence);
      clearTimeout(retry);
      source?.close();
      source = null;
      live = false;
    };
    const connect = () => {
      disconnect();
      // Not for hidden tabs: over HTTP/1.1 a browser has only six connections for all of them.
      if (document.hidden) return;
      const stream = source = new EventSource("/live");
      for (const topic of ["ready", "ping", "job", "busy", "toasts", "plugin"]) {
        stream.addEventListener(topic, (e) => {
          if (stream !== source) return;
          heard();
          if (topic !== "ping") tell(topic, JSON.parse(e.data).id);
        });
      }
      stream.addEventListener("error", () => {
        if (stream !== source) return;
        lost();
        // Usually the browser connects again by itself, but not after an error status.
        if (stream.readyState === EventSource.CLOSED) retry = setTimeout(connect, RETRY);
      });
    };
    document.addEventListener("visibilitychange", () => {
      connect();
      poll();
    });
    // Back to a page that the browser kept: its connection is gone.
    window.addEventListener("pagehide", disconnect);
    window.addEventListener("pageshow", (e) => {
      if (!e.persisted) return;
      connect();
      poll();
    });
    connect();
    poll();
  }

  // Majakka's own address: the browser knows it, the server behind a proxy may not.
  for (const input of document.querySelectorAll("[data-browser-origin]")) {
    input.value = window.location.origin;
  }

  // Numbers as the user chose to read them (NUMBER_FORMATS in core/system.py), which is on <html>.
  // Like Intl.NumberFormat, with the same options.
  function numberFormat(options) {
    const usual = new Intl.NumberFormat("en", options);
    const { group = ",", decimal = "." } = root.dataset;
    const marks = { group, decimal };
    return { format: (n) => usual.formatToParts(n).map(({ type, value }) => marks[type] ?? value).join("") };
  }
  window.majakka = { ...window.majakka, numberFormat };

  // Times come from the server in UTC. Show them in the browser's time zone: the text of
  // <time data-local-time>, and any time in the tooltip of an element with data-local-title.
  // The user chose the format (DATE_FORMATS and CLOCKS in core/system.py), which is on <html>.
  const two = (n) => String(n).padStart(2, "0");
  const zoneName = new Intl.DateTimeFormat(undefined, { timeZoneName: "short" });
  const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  const localTime = (at) => {
    const [year, month, day] = [at.getFullYear(), two(at.getMonth() + 1), two(at.getDate())];
    const name = MONTHS[at.getMonth()];
    const date = {
      dots: `${day}.${month}.${year}`,
      "day-first": `${day}/${month}/${year}`,
      "month-first": `${month}/${day}/${year}`,
      "day-name": `${at.getDate()} ${name} ${year}`,
      "month-name": `${name} ${at.getDate()}, ${year}`,
    }[root.dataset.dateFormat] ?? `${year}-${month}-${day}`;
    const [hours, rest] = [at.getHours(), [at.getMinutes(), at.getSeconds()].map(two).join(":")];
    const time = root.dataset.clock === "12"
      ? `${hours % 12 || 12}:${rest} ${hours < 12 ? "AM" : "PM"}`
      : `${two(hours)}:${rest}`;
    const zone = zoneName.formatToParts(at).find((p) => p.type === "timeZoneName");
    return `${date} ${time} ${zone?.value ?? ""}`.trim();
  };
  // How long ago, in one unit, rounded: minutes up to 2 hours, hours up to 2 days, then days.
  const ago = (at) => {
    const seconds = (Date.now() - at.getTime()) / 1000;
    if (seconds < 30) return "just now";
    const [count, unit] =
      seconds < 7200 ? [Math.round(seconds / 60), "minute"]
      : seconds < 172800 ? [Math.round(seconds / 3600), "hour"]
      : [Math.round(seconds / 86400), "day"];
    return `${count} ${unit}${count === 1 ? "" : "s"} ago`;
  };
  const localTimes = (root) => {
    for (const el of root.querySelectorAll("time[data-local-time]")) {
      const at = new Date(el.dateTime);
      if (Number.isNaN(at.getTime())) continue;
      el.textContent = "ago" in el.dataset ? `${ago(at)}, at ${localTime(at)}` : localTime(at);
    }
    // Any other time in UTC, as plugins write them (utc_text): in text and in tooltips. Not in
    // what a host wrote, such as the output of a job or a file, which stays as it is.
    const inUtc = /(\d{4}-\d\d-\d\d) (\d\d:\d\d)(:\d\d)? UTC/g;
    const local = (text) => text.replace(inUtc, (_, date, time, seconds) =>
      localTime(new Date(`${date}T${time}${seconds ?? ":00"}Z`)));
    const raw = "pre, code, textarea, script, style, .output";
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
      acceptNode: (node) => (node.nodeValue.includes(" UTC") && !node.parentElement?.closest(raw)
        ? NodeFilter.FILTER_ACCEPT : NodeFilter.FILTER_REJECT),
    });
    for (let node = walker.nextNode(); node; node = walker.nextNode()) node.nodeValue = local(node.nodeValue);
    for (const el of root.querySelectorAll("[title], [aria-label]")) {
      if (el.closest(raw)) continue;
      for (const name of ["title", "aria-label"]) {
        const text = el.getAttribute(name);
        if (text?.includes(" UTC")) el.setAttribute(name, local(text));
      }
    }
  };
  localTimes(document);
  window.majakka = { ...window.majakka, localTimes, localTime, ago }; // for contents that are loaded later

  const html = (name, className, text, parent) => {
    const el = document.createElement(name);
    if (className) el.className = className;
    if (text != null) el.textContent = text; // never innerHTML: names may come from hosts
    parent?.append(el);
    return el;
  };
  // Question.changes: a table with what each is now, and after an arrow below that, what it will be.
  const changesTable = ({ columns, changes }) => {
    const wrap = html("div", "ask-changes");
    const table = html("table", "", null, wrap);
    const head = html("tr", "", null, html("thead", "", null, table));
    for (const title of columns) html("th", "", title, head).scope = "col";
    const body = html("tbody", "", null, table);
    for (const { name, detail, before, after } of changes) {
      const row = html("tr", "", null, body);
      const what = html("td", "", name, row);
      if (detail) html("div", "help", detail, what);
      const version = html("td", "", before, row);
      const to = html("span", "cell-to", null, version);
      const arrow = document.createElementNS("http://www.w3.org/2000/svg", "svg");
      arrow.setAttribute("class", "icon");
      arrow.setAttribute("viewBox", "0 0 24 24");
      arrow.setAttribute("role", "img");
      arrow.setAttribute("aria-label", "becomes");
      const line = document.createElementNS("http://www.w3.org/2000/svg", "path");
      line.setAttribute("d", "M6 4v5.5a5 5 0 0 0 5 5h8.5M15 10.5l4 4-4 4"); // "turn" in _icons.html
      arrow.append(line);
      to.append(arrow, after);
    }
    return wrap;
  };
  // A question with checkboxes below it, each { name, label, help, checked }, and what else is
  // between them. ``danger``: a red button to go on. ``choices``: one of them has to be chosen, each { value, label, hint }.
  // ``ok``: the text of the button to go on.
  // Returns whether each checkbox is checked, by name, and the value of the choice as "chosen", or null if the user does not go on.
  const ask = (question, options = [], between = [], { danger = false, choices = [], ok = "OK" } = {}) =>
    new Promise((answer) => {
      const dialog = html("dialog", "card ask");
      const text = html("p", "ask-text", question);
      text.id = "ask-text";
      dialog.setAttribute("aria-labelledby", text.id);
      const boxes = new Map();
      const fields = options.flatMap(({ name, label, help, checked }) => {
        const toggle = html("label", "toggle");
        const box = html("input");
        box.type = "checkbox";
        box.checked = checked;
        boxes.set(name, box);
        toggle.append(box, label);
        return help ? [toggle, html("p", "help", help)] : [toggle];
      });
      const form = html("form");
      form.method = "dialog";
      const go = html("button", danger ? "danger" : "", ok);
      go.value = "go";
      const cancel = html("button", "secondary", "Cancel");
      cancel.type = "button";
      cancel.addEventListener("click", () => dialog.close());
      const actions = html("p", "actions");
      actions.append(go, cancel);
      const list = html("div", "ask-choices");
      const search = html("input");
      let picked = null;
      if (choices.length) {
        list.setAttribute("role", "radiogroup");
        list.setAttribute("aria-labelledby", text.id);
        go.disabled = true;
        for (const { value, label, hint } of choices) {
          const row = html("label");
          const radio = html("input");
          radio.type = "radio";
          radio.name = "chosen";
          radio.addEventListener("change", () => {
            picked = value;
            go.disabled = false;
          });
          row.append(radio, html("span", "", label));
          if (hint) row.append(html("small", "muted", hint));
          list.append(row);
        }
        search.type = "search";
        search.placeholder = "Search";
        search.setAttribute("aria-label", "Search");
        search.addEventListener("input", () => {
          const words = search.value.toLowerCase().split(/\s+/);
          for (const row of list.children) row.hidden = !words.every((w) => row.textContent.toLowerCase().includes(w));
        });
        between = [...between, ...(choices.length > 8 ? [search] : []), list];
      }
      form.append(text, ...between, ...fields, actions);
      dialog.append(form);
      dialog.addEventListener("close", () => {
        dialog.remove();
        const chosen = Object.fromEntries([...boxes].map(([name, box]) => [name, box.checked]));
        if (picked !== null) chosen.chosen = picked;
        answer(dialog.returnValue === "go" ? chosen : null);
      });
      document.body.append(dialog);
      dialog.showModal();
      (search.isConnected ? search : (list.querySelector("input") ?? go)).focus();
    });

  // Sends an action of a plugin, and asks what it asks first (ActionResult.ask). ``form`` has the
  // csrf token and files. ``danger``: as for ask(). Returns the answer, or null if the user does not go on, or is signed out.
  const sendAction = async (address, form, params, { start, stop, left, danger = false }) => {
    for (;;) {
      form.set("params", JSON.stringify(params));
      start();
      const message = "The request failed. Reload the page and try again.";
      let result = { ok: false, message, toast: { message, level: "error", persistent: true } };
      try {
        const response = await fetch(address, { method: "POST", body: form });
        if (left(response)) return null;
        if (response.ok) result = await response.json();
      } catch {
        // keep the result above
      }
      if (!result.ask) return result;
      // Nothing was done yet. Ask, and send the same again with the answer.
      stop();
      const { text, changes, note, options, choices } = result.ask;
      const between = changes.length ? [changesTable(result.ask)] : [];
      if (note) between.push(html("p", "help", note));
      const boxes = options.map((o) => ({ name: o.name, label: o.label, help: o.help, checked: o.default === true }));
      const answer = await ask(text, boxes, between, { danger, choices });
      if (answer === null) return null;
      for (const [name, checked] of Object.entries(answer)) params[name] = String(checked);
      params.confirmed = "true";
    }
  };
  // In a form of a plugin: fields with ``when`` are only there for some choices, and so are placeholders.
  const showForm = (form) => {
    const counts = (el) => el.type !== "radio" || el.checked;
    const chosen = (name) => [...form.querySelectorAll(`[data-field="${CSS.escape(name)}"]`)].find(counts)?.value;
    for (const field of form.querySelectorAll("[data-when]")) {
      const when = Object.entries(JSON.parse(field.dataset.when));
      field.hidden = !when.every(([name, value]) => chosen(name) === value);
      for (const el of field.querySelectorAll("[data-field], [data-files]")) el.disabled = field.hidden || Boolean(el.closest("[data-uploading]"));
    }
    for (const el of form.querySelectorAll("[data-placeholders]")) {
      el.dataset.usualPlaceholder ??= el.placeholder;
      const texts = Object.entries(JSON.parse(el.dataset.placeholders)).map(([name, by]) => by[chosen(name)]);
      el.placeholder = texts.find(Boolean) ?? el.dataset.usualPlaceholder;
    }
  };
  Object.assign(window.majakka, { html, ask, sendAction, showForm });

  // Put the children of `list` in another order: drag one by its grip, or move it with the arrow keys.
  window.majakka.sortable = (list, grips, moved = () => {}) => {
    const itemOf = (grip) => [...list.children].find((item) => item.contains(grip));
    list.addEventListener("pointerdown", (e) => {
      const grip = e.target.closest(grips);
      if (!grip || e.button !== 0) return;
      e.preventDefault();
      grip.focus();
      const item = itemOf(grip);
      item.classList.add("dragging");
      const move = (m) => {
        const next = [...list.children].find((other) => {
          const box = other.getBoundingClientRect();
          return other !== item && m.clientY < box.top + box.height / 2;
        });
        if (next ? next.previousElementSibling === item : list.lastElementChild === item) return;
        if (next) next.before(item);
        else list.append(item);
        item.scrollIntoView({ block: "nearest" });
      };
      const end = () => {
        item.classList.remove("dragging");
        document.removeEventListener("pointermove", move);
        document.removeEventListener("pointerup", end);
        document.removeEventListener("pointercancel", end);
        moved();
      };
      document.addEventListener("pointermove", move);
      document.addEventListener("pointerup", end);
      document.addEventListener("pointercancel", end);
    });
    list.addEventListener("keydown", (e) => {
      const grip = e.target.closest(grips);
      if (!grip || !["ArrowUp", "ArrowDown"].includes(e.key)) return;
      e.preventDefault();
      const item = itemOf(grip);
      const other = e.key === "ArrowUp" ? item.previousElementSibling : item.nextElementSibling;
      if (!other) return;
      if (e.key === "ArrowUp") other.before(item);
      else other.after(item);
      grip.focus();
      moved();
    });
  };

  // The forms in ``root``: the page, or what a drawer shows.
  const setUpForms = (root) => {
    // The host form has the settings of every OS type: show those of the chosen one,
    // and fields with data-when only for the choices they belong to.
    const typeSelect = root.querySelector("[data-os-type-select]");
    if (typeSelect) {
      const form = typeSelect.form;
      const sync = () => {
        for (const set of form.querySelectorAll("[data-os-type]")) {
          set.hidden = set.dataset.osType !== typeSelect.value;
          set.querySelector("fieldset").disabled = set.hidden; // its fields are not sent then
          const chosen = (name) => form.elements[`${set.dataset.osType}.${name}`]?.value;
          // Majakka makes the credentials itself: don't ask for them.
          const later = chosen("credentials") === "later";
          // An account that is saved already has a username and password.
          const known = later || Boolean(chosen("same_as"));
          for (const field of set.querySelectorAll("[data-when], [data-login], [data-account]")) {
            const when = Object.entries(JSON.parse(field.dataset.when ?? "{}"));
            field.hidden = (later && "account" in field.dataset) || (known && "login" in field.dataset) || !when.every(([name, value]) => chosen(name) === value);
            for (const el of field.querySelectorAll("input, select, textarea")) el.disabled = field.hidden;
          }
        }
      };
      form.addEventListener("change", sync);
      // Offer the domain account that fits the address, until someone chooses.
      const address = form.elements.address;
      const offer = () => {
        const at = address.value.trim().toLowerCase().replace(/\.$/, "");
        for (const list of form.querySelectorAll("[data-domain-accounts]:not([data-chosen])")) {
          const fits = [...list.options].find((o) => o.dataset.domain && at.endsWith(`.${o.dataset.domain}`));
          list.value = fits?.value ?? "";
        }
        sync();
      };
      form.addEventListener("change", (e) => {
        if (e.target.matches("[data-domain-accounts]")) e.target.dataset.chosen = "";
      });
      address.addEventListener("input", offer);
      offer();
    }

    // [data-categories]: a menu of links to the parts of a page, such as "#summary". Only one part is
    // shown at a time. The address keeps which one, also after a form that has to be corrected.
    for (const page of root.querySelectorAll("[data-categories]")) {
      const links = [...page.querySelectorAll(".settings-nav a")];
      const partOf = (link) => document.getElementById(link.hash.slice(1));
      const show = (chosen) => {
        for (const link of links) {
          partOf(link).hidden = link !== chosen;
          if (link === chosen) link.setAttribute("aria-current", "true");
          else link.removeAttribute("aria-current");
        }
        const form = page.querySelector("form");
        if (form) form.action = form.action.replace(/#.*$/, "") + chosen.hash;
      };
      for (const link of links) {
        link.addEventListener("click", (e) => {
          e.preventDefault();
          history.replaceState(history.state, "", link.hash);
          show(link);
        });
      }
      // The browser cannot point at a field in a part that is hidden.
      page.addEventListener("invalid", (e) => {
        const link = links.find((l) => partOf(l).contains(e.target));
        if (partOf(link).hidden && !page.querySelector("section:not([hidden]) :invalid")) show(link);
      }, true);
      show(links.find((l) => l.hash === location.hash) ?? links[0]);
    }

    // Parts of a form that belong to a choice in it: data-show-when has the values by name. A field
    // that is not there does not count.
    for (const form of root.querySelectorAll("form[data-choices]")) {
      const sync = () => {
        for (const part of form.querySelectorAll("[data-show-when]")) {
          const when = Object.entries(JSON.parse(part.dataset.showWhen));
          part.hidden = !when.every(([name, value]) => !form.elements[name] || form.elements[name].value === value);
          for (const el of part.querySelectorAll("input, select, textarea")) el.disabled = part.hidden;
        }
      };
      form.addEventListener("change", sync);
      sync();
    }

    // The host form: tick the plugins that claim the host by one of its tags, or its OS type. A click
    // on the box of a plugin with a tag adds that tag, or takes it away. Only the plugins chosen
    // without their tag are sent, as the tag says enough.
    const tagInput = root.querySelector("#f-tags");
    const claims = [...root.querySelectorAll("#plugin-list [data-claims]")].map((row) => {
      const box = row.querySelector("input");
      const note = row.querySelector("small");
      const chosen = document.createElement("input");
      chosen.type = "hidden";
      chosen.name = box.name;
      chosen.value = box.value;
      box.removeAttribute("name");
      row.append(chosen);
      return { row, box, note, chosen, tag: row.dataset.claims, text: note?.innerHTML, byHand: box.checked };
    });
    if (tagInput && claims.length) {
      const tags = () => tagInput.value.split(",").map((t) => t.trim()).filter(Boolean);
      const sync = () => {
        const entered = new Set(tags().map((t) => t.toLowerCase()));
        for (const { row, box, note, chosen, tag, text, byHand } of claims) {
          const byType = row.dataset.claimsTypes.split(" ").includes(typeSelect?.value || "-");
          const byTag = entered.has(tag.toLowerCase());
          row.classList.toggle("claimed", byType || byTag);
          box.disabled = byType; // only another OS type changes that
          box.checked = byType || byTag || byHand;
          chosen.disabled = !byHand;
          if (!note) continue;
          if (byType) note.textContent = "✓ by OS type";
          else if (byTag) note.textContent = `✓ by tag ${tag}`;
          else note.innerHTML = text;
        }
      };
      for (const one of claims) {
        one.box.addEventListener("change", () => {
          const { checked } = one.box;
          one.byHand = checked && !one.tag;
          if (one.tag) {
            const others = tags().filter((t) => t.toLowerCase() !== one.tag.toLowerCase());
            tagInput.value = [...others, ...(checked ? [one.tag] : [])].join(", ");
          }
          sync();
        });
      }
      tagInput.addEventListener("input", sync);
      typeSelect?.addEventListener("change", sync);
      sync();
    }
    // <form data-confirm="question">
    for (const form of root.querySelectorAll("form[data-confirm]")) {
      form.addEventListener("submit", (e) => {
        if (!window.confirm(form.dataset.confirm)) e.preventDefault();
      });
    }
  };
  setUpForms(document);
  window.majakka.setUpForms = setUpForms;

  // A click on the title of a column sorts the table, and a second one turns that around. Not for
  // the tables of panels: they can have more pages, so the server sorts them (dashboard.js). The
  // server keeps the last choice for each table.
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
    const down = th.getAttribute("aria-sort") === "ascending";
    sortRows(th, down);
    window.majakka.saveSort(th.closest("table").dataset.tableId, (down ? "-" : "+") + button.dataset.sort);
  });
  const sortRows = (th, down) => {
    const table = th.closest("table");
    for (const other of table.tHead.querySelectorAll("[aria-sort]")) other.removeAttribute("aria-sort");
    th.setAttribute("aria-sort", down ? "descending" : "ascending");
    for (const body of table.tBodies) {
      const rows = [...body.rows].map((row) => [sortValue(row.cells[th.cellIndex]), row, "favorite" in row.dataset]);
      rows.sort(([a, , starA], [b, , starB]) => {
        if (starA !== starB) return starA ? -1 : 1; // favorites stay at the top
        if (!a || !b) return Number(!a) - Number(!b); // empty ones are always last
        return down ? collator.compare(b, a) : collator.compare(a, b);
      });
      body.append(...rows.map(([, row]) => row));
    }
  };
  // A click on the star of a row (_tables.html) marks it as a favorite, or no longer. The server
  // keeps the favorites of each user. Here the row moves at once; the tables of panels load again,
  // as the server sorts them.
  let sendingFavorite = Promise.resolve();
  window.majakka.saveFavorite = (table, key, on) => {
    const body = new FormData();
    body.set("csrf", document.getElementById("toasts").dataset.csrf);
    body.set("table", table);
    body.set("key", key);
    body.set("on", on ? "1" : "0");
    sendingFavorite = sendingFavorite.then(async () => {
      try {
        const response = await fetch("/tables/favorite", { method: "POST", body });
        if (response.ok && !response.redirected) return true;
      } catch {
        // said below
      }
      window.majakka.toast({ message: "The favorite could not be saved. Reload the page and try again.", level: "error", persistent: true });
      return false;
    });
    return sendingFavorite;
  };
  window.majakka.showFavorite = (button, on) => {
    button.setAttribute("aria-pressed", on ? "true" : "false");
    button.title = on ? "A favorite: click to remove it" : "Mark as a favorite";
    button.closest("tr")?.toggleAttribute("data-favorite", on);
  };
  // Linked items (_tree.html): show or hide what is in one. What is folded in there stays so.
  document.addEventListener("click", (e) => {
    const button = e.target.closest("button[data-fold]");
    if (!button) return;
    button.setAttribute("aria-expanded", String(button.getAttribute("aria-expanded") !== "true"));
    let folded = Infinity; // the depth of the folded one that the row is in
    for (const row of button.closest("tbody").rows) {
      const depth = Number(row.dataset.depth);
      if (depth <= folded) folded = Infinity;
      row.hidden = depth > folded;
      if (!row.hidden && row.querySelector('[data-fold][aria-expanded="false"]')) folded = depth;
    }
  });
  document.addEventListener("click", (e) => {
    const button = e.target.closest("button.star[data-favorite]");
    if (!button || button.closest(".panel")) return;
    const table = button.closest("table");
    const on = button.getAttribute("aria-pressed") !== "true";
    window.majakka.showFavorite(button, on);
    window.majakka.saveFavorite(table.dataset.tableId, button.dataset.favorite, on);
    const th = table.tHead.querySelector("th[aria-sort]");
    if (th) sortRows(th, th.getAttribute("aria-sort") === "descending");
    else for (const body of table.tBodies) body.prepend(...[...body.rows].filter((row) => "favorite" in row.dataset));
  });
  const sortedHere = new Set(); // ids of tables, since the page was opened
  let sendingSort = Promise.resolve(); // one by one, so that the last choice wins
  window.majakka.saveSort = (table, sort) => {
    sortedHere.add(table);
    const body = new FormData();
    body.set("csrf", document.getElementById("toasts").dataset.csrf);
    body.set("table", table);
    body.set("sort", sort);
    sendingSort = sendingSort.then(async () => {
      try {
        const response = await fetch("/tables/sort", { method: "POST", body, keepalive: true });
        if (response.ok && !response.redirected) return;
      } catch {
        // said below
      }
      window.majakka.toast({ message: "The sort order could not be saved. Reload the page and try again.", level: "error", persistent: true });
    });
  };

  // The button at the end of the column titles (_tables.html): which columns to show, and their
  // order. The menu changes every table with the same id, and the server keeps what differs from
  // the usual.
  const menu = document.getElementById("column-menu");
  if (menu) {
    const list = menu.querySelector("[data-list]");
    let opener = null;
    let table = null; // its id: a panel may load again while the menu is open
    let choice = {};
    let order = []; // titles, or empty for the usual order
    let sending = Promise.resolve(); // one by one, so that the last choice wins
    const found = () => document.querySelectorAll(`table[data-table-id="${CSS.escape(table)}"]`);
    const isShown = (th) => choice[th.dataset.column] ?? "usual" in th.dataset;
    // The titles that can move, in the usual order.
    const usual = (el) => [...el.tHead.querySelectorAll("[data-column]")].sort((a, b) => a.dataset.place - b.dataset.place);
    // The same in the order of the user. One that is new since then comes after the one before it.
    const ordered = (titles, wanted) => {
      const left = [...titles];
      const out = [];
      for (const title of wanted) {
        const i = left.findIndex((th) => th.dataset.column === title);
        if (i >= 0) out.push(...left.splice(i, 1));
      }
      for (const th of left) {
        const before = titles[titles.indexOf(th) - 1];
        out.splice(before ? out.indexOf(before) + 1 : 0, 0, th);
      }
      return out;
    };
    // Puts the cells of a table in its order, and hides what is off. Those without a title, such as
    // the buttons of a row, stay where they are.
    const arrange = (el) => {
      const mine = JSON.parse(el.dataset.choice);
      const shown = (th) => mine[th.dataset.column] ?? "usual" in th.dataset;
      const titles = ordered(usual(el), JSON.parse(el.dataset.order ?? "[]"));
      const from = titles.map((th) => th.cellIndex);
      const places = [...from].sort((a, b) => a - b);
      if (from.some((place, i) => place !== places[i])) {
        for (const row of el.rows) {
          const cells = [...row.cells];
          if (cells.length <= places.at(-1) || cells.some((c) => c.colSpan > 1)) continue;
          const now = [...cells];
          places.forEach((place, i) => (now[place] = cells[from[i]]));
          row.append(...now);
        }
      }
      const any = titles.some(shown); // if not, the plugin may have renamed the others
      titles.forEach((th, i) => el.classList.remove(`hide-${places[i] + 1}`));
      for (const th of titles) if (!(any ? shown(th) : "usual" in th.dataset)) el.classList.add(`hide-${th.cellIndex + 1}`);
      const heads = [...el.tHead.querySelectorAll("th[data-column]")].filter((th) => !el.classList.contains(`hide-${th.cellIndex + 1}`));
      el.classList.toggle("only-fixed", heads.length > 0 && heads.every((th) => th.matches(".fixed, .mark")));
      el.dataset.arranged = "";
      if (el.tHead.querySelector("th[data-group]")) {
        groupTitles(el);
        if (!groupsWatched.has(el)) {
          groupsWatched.add(el);
          new ResizeObserver(() => groupTitles(el)).observe(el); // columns get wider or narrower
        }
      }
    };
    // Table.groups: the title of a group, centred above its columns that are shown side by side. It
    // goes in the first of them, as wide as all of them together.
    const groupsWatched = new WeakSet();
    // The lines where a group starts and ends go on the columns that are shown: the first of the
    // group, and the first after it, also when the columns next to them are hidden.
    const groupTitles = (el) => {
      for (const old of el.tHead.querySelectorAll(".group-title")) old.remove();
      for (const th of el.tHead.querySelectorAll("th.group-first")) th.classList.remove("group-first");
      for (const cell of el.querySelectorAll(".group-line")) cell.classList.remove("group-line");
      const line = (index) => {
        for (const row of el.rows) {
          if (row.cells.length > index) row.cells[index].classList.add("group-line"); // not "Nothing matches"
        }
      };
      let run = [];
      let after = false; // the next column shown follows a group
      const close = () => {
        if (!run.length) return;
        const title = document.createElement("span");
        title.className = "group-title";
        title.textContent = run[0].dataset.group;
        title.style.width = `${run.reduce((width, th) => width + th.getBoundingClientRect().width, 0)}px`;
        run[0].classList.add("group-first");
        run[0].append(title);
        line(run[0].cellIndex);
        run = [];
        after = true;
      };
      for (const th of el.tHead.rows[0].cells) {
        if (!th.offsetWidth) continue; // a hidden column
        if (run.length && th.dataset.group !== run[0].dataset.group) close();
        if (th.dataset.group) run.push(th);
        else if (after) line(th.cellIndex);
        if (!th.dataset.group) after = false;
      }
      close();
    };
    window.majakka.arrangeTables = (within) => {
      for (const el of within.querySelectorAll("table[data-table-id]")) {
        const sort = !el.closest(".panel") && el.dataset.sorted;
        const button = sort && el.tHead.querySelector(`[data-sort="${CSS.escape(sort.slice(1))}"]`);
        if (button) sortRows(button.closest("th"), sort[0] === "-");
        arrange(el);
      }
    };
    window.majakka.arrangeTables(document);
    const apply = () => {
      for (const el of found()) {
        el.dataset.choice = JSON.stringify(choice);
        el.dataset.order = JSON.stringify(order);
        arrange(el);
      }
      window.dispatchEvent(new Event("majakka:columns"));
    };
    const oneStays = () => {
      const on = list.querySelectorAll("input:checked");
      for (const box of list.querySelectorAll("input")) box.disabled = on.length === 1 && box.checked;
    };
    const fill = () => {
      const el = found()[0];
      list.replaceChildren(...(el ? ordered(usual(el), order) : []).map((th) => {
        const item = document.createElement("div");
        const label = document.createElement("label");
        const box = document.createElement("input");
        box.type = "checkbox";
        box.checked = isShown(th);
        box.dataset.title = th.dataset.column;
        box.dataset.usual = String("usual" in th.dataset);
        label.append(box, th.dataset.column);
        item.append(menu.querySelector("template").content.cloneNode(true), label);
        return item;
      }));
      oneStays();
    };
    const save = (reset = false) => {
      const body = new FormData();
      body.set("csrf", document.getElementById("toasts").dataset.csrf);
      body.set("table", table);
      if (reset) body.set("reset", "yes");
      body.set("columns", JSON.stringify(choice));
      body.set("order", JSON.stringify(order));
      return (sending = sending.then(async () => {
        try {
          const response = await fetch("/tables/columns", { method: "POST", body, keepalive: true });
          if (response.ok && !response.redirected) return true;
        } catch {
          // said below
        }
        window.majakka.toast({ message: "The columns could not be saved. Reload the page and try again.", level: "error", persistent: true });
        return false;
      }));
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
      order = JSON.parse(own.dataset.order ?? "[]");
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
      if (box.checked === (box.dataset.usual === "true")) delete choice[box.dataset.title];
      else choice[box.dataset.title] = box.checked;
      oneStays();
      apply();
      save();
    });
    // The order: drag a column in the menu, or move it with the arrow keys.
    const moved = () => {
      const el = found()[0];
      if (!el) return;
      const titles = [...list.querySelectorAll("input")].map((box) => box.dataset.title);
      const same = usual(el).every((th, i) => th.dataset.column === titles[i]);
      // The same table can have fewer columns at times, such as for another zone. Those that are not
      // here now keep their place: after the one before them.
      const absent = order.filter((title) => !titles.includes(title));
      const now = same && !absent.length ? [] : titles;
      for (const title of absent) now.splice(now.indexOf(order[order.indexOf(title) - 1]) + 1, 0, title);
      if (JSON.stringify(now) === JSON.stringify(order)) return;
      order = now;
      apply();
      save();
    };
    window.majakka.sortable(list, "[data-move-column]", moved);
    menu.querySelector("[data-usual-columns]").addEventListener("click", async () => {
      choice = {};
      order = [];
      fill();
      apply();
      const id = table;
      await sendingSort;
      if (!(await save(true))) return;
      // The usual order of the rows comes from the server.
      if (opener.closest(".panel") || !opener.isConnected) window.dispatchEvent(new CustomEvent("majakka:unsorted", { detail: id }));
      else if (opener.closest("table").dataset.sorted !== undefined || sortedHere.has(id)) location.reload();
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

  // A row can be hidden by a tag, the search box and the buttons of plugins: it shows if none hides it.
  const hideRow = (row, why, on) => {
    row.toggleAttribute(`data-hidden-by-${why}`, on);
    row.hidden = row.matches("[data-hidden-by-tag], [data-hidden-by-search], [data-hidden-by-source]");
  };
  const tellNoRows = (card) => {
    const note = card?.querySelector("[data-no-rows]");
    if (note) note.hidden = [...card.querySelectorAll("tbody > tr")].some((r) => !r.hidden);
  };

  // <form data-row-selection>: works on the ticked rows of the table in the same card. Their boxes
  // have data-key. A row that is hidden by a tag stays ticked, and the form says so.
  for (const form of document.querySelectorAll("form[data-row-selection]")) {
    const table = form.closest(".card").querySelector("table");
    const all = table.querySelector("[data-select-all]");
    const boxes = [...table.querySelectorAll("tbody [data-key]")];
    const isShown = (box) => !box.closest("tr").hidden;
    const show = () => {
      const on = boxes.filter((b) => b.checked);
      const shown = boxes.filter(isShown);
      const away = on.filter((b) => !isShown(b)).length;
      all.checked = shown.length > 0 && shown.every((b) => b.checked);
      all.indeterminate = !all.checked && shown.some((b) => b.checked);
      all.disabled = !shown.length;
      form.querySelector("[data-count]").textContent = on.length ? `${on.length} selected${away ? `, ${away} of them not shown` : ""}` : "";
      form.querySelector("[data-clear]").hidden = !on.length;
      for (const b of form.querySelectorAll("[data-selection]")) b.disabled = !on.length;
    };
    const tick = (some, on) => {
      for (const b of some) b.checked = on;
      show();
    };
    table.addEventListener("change", (e) => {
      if (e.target === all) tick(boxes.filter(isShown), all.checked);
      else if (boxes.includes(e.target)) show();
    });
    form.querySelector("[data-clear]").addEventListener("click", () => tick(boxes, false));
    table.addEventListener("majakka:rows", show);
    show();
  }

  // button.tag[data-tag] in a table: a click shows only the rows with that tag, and highlights it.
  // A click on a highlighted tag shows all rows again.
  for (const table of document.querySelectorAll("table:has(button.tag[data-tag])")) {
    let chosen = null;
    table.addEventListener("click", (e) => {
      const tag = e.target.closest("button.tag[data-tag]");
      if (!tag) return;
      chosen = chosen === tag.dataset.tag ? null : tag.dataset.tag;
      for (const row of table.querySelectorAll("tbody > tr")) {
        const tags = [...row.querySelectorAll("button.tag[data-tag]")];
        hideRow(row, "tag", chosen !== null && !tags.some((t) => t.dataset.tag === chosen));
        for (const t of tags) t.setAttribute("aria-pressed", String(t.dataset.tag === chosen));
      }
      tellNoRows(table.closest(".card"));
      table.dispatchEvent(new Event("majakka:rows"));
    });
  }

  // [data-search-rows]: a search box for the table in the same card. A row has to have every word,
  // in what it shows or in its data-words.
  for (const box of document.querySelectorAll("[data-search-rows]")) {
    const card = box.closest(".card");
    const search = () => {
      const words = box.value.toLowerCase().split(/\s+/).filter(Boolean);
      for (const row of card.querySelectorAll("tbody > tr")) {
        const text = `${row.textContent} ${row.dataset.words ?? ""}`.toLowerCase();
        hideRow(row, "search", !words.every((w) => text.includes(w)));
      }
      tellNoRows(card);
    };
    box.addEventListener("input", search);
    search(); // the browser may have kept what was there before a reload
  }

  // [data-source-rows]: a button for each plugin, which shows only the rows with it in their
  // data-sources. With more than one on, those of any of them, as when a dashboard is edited.
  for (const group of document.querySelectorAll("[data-source-rows]")) {
    const card = group.closest(".card");
    group.addEventListener("click", (e) => {
      const button = e.target.closest("button");
      if (!button) return;
      button.setAttribute("aria-pressed", String(button.getAttribute("aria-pressed") !== "true"));
      const chosen = [...group.querySelectorAll("[aria-pressed=true]")].map((b) => b.value);
      for (const row of card.querySelectorAll("tbody > tr")) {
        const has = (row.dataset.sources ?? "").split(" ");
        hideRow(row, "source", chosen.length > 0 && !chosen.some((c) => has.includes(c)));
      }
      tellNoRows(card);
    });
  }

  // <div data-picks>: buttons to tick, with All first. All takes the others off, any other takes
  // All off, and with none of them on All is on again.
  for (const picks of document.querySelectorAll("[data-picks]")) {
    const boxes = [...picks.querySelectorAll("input[type=checkbox]")];
    const all = boxes.find((b) => b.value === "all");
    picks.addEventListener("change", (e) => {
      if (e.target === all) {
        all.checked = true;
        for (const b of boxes) if (b !== all) b.checked = false;
      } else if (e.target.checked) {
        all.checked = false;
      } else if (!boxes.some((b) => b !== all && b.checked)) {
        all.checked = true;
      }
    });
  }

  // <form data-send-toggles>: its toggles work at once, without the button.
  for (const form of document.querySelectorAll("form[data-send-toggles]")) {
    form.addEventListener(
      "change",
      (e) => e.target.matches(".toggle input, input[data-send]") && form.requestSubmit(),
    );
  }

  // <button data-fill="id" value="...">: puts its value in the field with that id.
  document.addEventListener("click", (e) => {
    const button = e.target.closest("[data-fill]");
    if (!button) return;
    const field = document.getElementById(button.dataset.fill);
    field.value = button.value;
    for (const type of ["input", "change"]) field.dispatchEvent(new Event(type, { bubbles: true }));
  });

  // The settings of a plugin: fill in the certificate that the server in the form shows. Saving it
  // is up to the user, after a look at the fingerprint.
  document.addEventListener("click", async (e) => {
    const button = e.target.closest("[data-fetch-certificate]");
    if (!button) return;
    const field = document.getElementById(button.dataset.into);
    const status = button.closest("p").nextElementSibling;
    const say = (...lines) => status.replaceChildren(...lines.map((line) => {
      const p = document.createElement("p");
      p.textContent = line; // as text: a certificate can say anything
      return p;
    }));
    button.disabled = true;
    button.ariaBusy = "true";
    say("Asking the server…");
    try {
      const address = new URL(field.form.action);
      const response = await fetch(`${address.pathname}/certificate/${button.dataset.fetchCertificate}`,
        { method: "POST", body: new FormData(field.form) });
      if (response.redirected) {
        location.reload();
        return;
      }
      const found = response.ok ? await response.json() : { message: "This did not work. Reload the page and try again." };
      const about = [`SHA-256: ${found.sha256}`, `For ${found.subject}, issued by ${found.issuer}, until ${found.until}.`];
      if (!found.ok) say(found.message);
      else if (found.trusted) say("The system trusts the certificate of this server already: leave this field empty.", ...about);
      else if (found.same) say("The server still has this certificate.", ...about);
      else {
        field.value = found.pem;
        for (const type of ["input", "change"]) field.dispatchEvent(new Event(type, { bubbles: true }));
        say("Not saved yet. Compare this fingerprint with that of the certificate on the server itself, then save.", ...about);
      }
    } catch {
      say("Majakka did not answer. Try again.");
    } finally {
      button.disabled = false;
      button.ariaBusy = null;
    }
  });

  // <input data-confirm-less="question">: asks it if the number is now lower than it was. 0 is no limit.
  for (const field of document.querySelectorAll("[data-confirm-less]")) {
    const limit = (value) => Number(value) || Infinity;
    field.form.addEventListener("submit", (e) => {
      if (e.defaultPrevented || limit(field.value) >= limit(field.defaultValue)) return;
      if (!window.confirm(field.dataset.confirmLess)) e.preventDefault();
    });
  }

  // <input data-cron>: a schedule in crontab format. When the user leaves it, it is shown in words
  // below it. On the document, because the fields in panels come and go.
  const cronHint = (field) => {
    const after = field.closest("label") ?? field;
    return after.nextElementSibling?.matches(".cron-says") ? after.nextElementSibling : null;
  };
  const explainCron = async (field) => {
    const cron = field.value.trim();
    if (!cron) return cronHint(field)?.remove();
    let said;
    try {
      const response = await fetch(`/schedule/explain?${new URLSearchParams({ cron })}`);
      if (!response.ok || response.redirected) return;
      said = await response.json();
    } catch {
      return; // only a hint
    }
    if (field.value.trim() !== cron || !field.isConnected) return; // changed meanwhile
    let hint = cronHint(field);
    if (!hint) {
      hint = document.createElement("p");
      hint.setAttribute("role", "status");
      (field.closest("label") ?? field).after(hint);
    }
    hint.className = `help cron-says${said.ok ? "" : " invalid"}`;
    hint.textContent = said.text;
  };
  window.majakka.explainCron = explainCron;
  document.addEventListener("focusout", (e) => {
    if (e.target instanceof Element && e.target.matches("input[data-cron]")) explainCron(e.target);
  });
  document.addEventListener("input", (e) => {
    if (e.target instanceof Element && e.target.matches("input[data-cron]")) cronHint(e.target)?.remove();
  });

  // A form that is sent: its button is a spinner until the next page is there. On the window, so
  // that it comes after what else may stop the form, such as a question. The button is not
  // disabled, because its name and value would then not be sent.
  window.addEventListener("submit", (e) => {
    const button = e.submitter;
    if (e.defaultPrevented || !button || e.target.method !== "post") return;
    if (button.ariaBusy === "true") e.preventDefault(); // not twice
    else button.ariaBusy = "true";
  });
  // Back to a page that the browser kept as it was.
  window.addEventListener("pageshow", (e) => {
    if (e.persisted) for (const b of document.querySelectorAll("button[aria-busy]")) b.ariaBusy = null;
  });

  // Every upload takes files that are dragged and dropped too: onto the element with data-drop
  // around the file field, or onto the field for an icon. It is then as if the file was chosen.
  // On the document, because the fields of links and widgets come and go.
  const dropZone = (e) => {
    const zone = e.target instanceof Element ? e.target.closest("[data-drop], .icon-field") : null;
    const input = zone?.querySelector("input[type=file]");
    return input && !input.disabled ? { zone, input } : null;
  };
  const hasFiles = (e) => e.dataTransfer?.types.includes("Files");
  const showDropping = (zone) => {
    for (const other of document.querySelectorAll(".dropping")) if (other !== zone) other.classList.remove("dropping");
    zone?.classList.add("dropping");
  };
  document.addEventListener("dragover", (e) => {
    if (!hasFiles(e)) return;
    const found = dropZone(e);
    showDropping(found?.zone);
    // Next to the place for it, the browser would open the file and leave the page.
    if (!found && !document.querySelector("[data-drop], .icon-field input[type=file]")) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = found ? "copy" : "none";
  });
  document.addEventListener("dragleave", (e) => {
    if (!e.relatedTarget) showDropping(null); // out of the window
  });
  document.addEventListener("drop", (e) => {
    showDropping(null);
    const found = hasFiles(e) && dropZone(e);
    if (!found) return;
    e.preventDefault();
    const { files, items } = e.dataTransfer;
    const folder = [...items].some((i) => i.webkitGetAsEntry?.()?.isDirectory);
    const many = found.input.multiple;
    if (folder || !files.length || (files.length > 1 && !many)) {
      window.alert(many ? "Drop files here, not folders." : "Drop one file here.");
      return;
    }
    found.input.files = files;
    found.input.dispatchEvent(new Event("change", { bubbles: true }));
  });
  // See _upload.html: the name of the chosen file, and a button to not use it after all.
  const showChosen = (input) => {
    const chosen = input.closest(".upload").querySelector(".upload-chosen");
    const { files } = input;
    chosen.querySelector(".upload-name").textContent = files.length > 1 ? `${files.length} files` : files[0]?.name ?? "";
    chosen.hidden = !input.files.length;
  };
  document.addEventListener("change", (e) => {
    if (e.target.matches(".upload-file")) showChosen(e.target);
  });
  document.addEventListener("click", (e) => {
    const input = e.target.closest(".upload-chosen button")?.closest(".upload").querySelector(".upload-file");
    if (!input) return;
    input.value = "";
    showChosen(input);
    input.focus();
  });
  window.majakka.showChosen = showChosen; // for the forms in panels, which load again
  // Back to this page: the browser may still have the file.
  window.addEventListener("pageshow", () => document.querySelectorAll(".upload-file").forEach(showChosen));

  // <form data-crop="square|logo">: a picture to upload, saved as soon as it is chosen, after the
  // user cut out the part to show: a square for their own picture, the shape of the place below
  // the user in the sidebar for the logo of the organization. The button is for browsers without
  // this script, which send the file as it is.
  const logoSize = () => {
    // The place in the sidebar, at twice its size for sharp screens.
    const foot = document.querySelector(".sidebar-foot");
    const who = document.querySelector(".who-link");
    let width = 240;
    if (foot) {
      const style = getComputedStyle(foot);
      const gap = 0.6 * parseFloat(getComputedStyle(document.documentElement).fontSize); // see .sidebar .org-logo
      width = foot.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight) - 2 * gap;
    }
    const height = who ? who.offsetHeight : 52;
    return [Math.round(width * 2), Math.round(height * 2)];
  };
  const CROP_SIZE = { square: () => [256, 256], logo: logoSize };
  // The logo below the user is no taller than their name: see .org-logo.
  const whoLink = document.querySelector(".who-link");
  if (whoLink) document.documentElement.style.setProperty("--who-height", `${whoLink.offsetHeight}px`);
  const cropper = (() => {
    const dialog = document.createElement("dialog");
    dialog.className = "card crop-dialog";
    dialog.setAttribute("aria-labelledby", "crop-title");
    dialog.innerHTML = `<h2 id="crop-title">Cut out what to show</h2>
      <p class="help">Drag the frame to move it, and its corner to change its size. With the keyboard: arrow keys move it, + and − change its size.</p>
      <div class="crop-stage"><img alt=""><div class="crop-box" tabindex="0" role="group" aria-label="The part to show"><span class="crop-handle"></span></div></div>
      <p class="actions"><button type="button" data-crop-do="save">Save</button>
        <button type="button" class="secondary" data-crop-do="whole">Use the whole picture</button>
        <button type="button" class="link" data-crop-do="cancel">Cancel</button></p>`;
    document.body.append(dialog);
    const img = dialog.querySelector("img");
    const box = dialog.querySelector(".crop-box");
    let ratio = 1;
    let frame = { x: 0, y: 0, w: 0 }; // in pixels of the picture
    let done = null;
    const scale = () => img.clientWidth / img.naturalWidth;
    // Shown at two thirds of the width of the dialog, larger than it is if need be, so that it is
    // easy to cut out; a tall one up to 70% of the height of the window.
    const size = () => {
      const k = Math.min((dialog.clientWidth * 2) / 3 / img.naturalWidth, (window.innerHeight * 0.7) / img.naturalHeight);
      img.style.width = `${img.naturalWidth * k}px`;
      img.style.height = `${img.naturalHeight * k}px`;
    };
    const draw = () => {
      const k = scale();
      Object.assign(box.style, {
        left: `${frame.x * k}px`, top: `${frame.y * k}px`,
        width: `${frame.w * k}px`, height: `${(frame.w / ratio) * k}px`,
      });
    };
    const fit = (x, y, w) => {
      const W = img.naturalWidth, H = img.naturalHeight;
      w = Math.max(16, Math.min(w, W, H * ratio));
      frame = { w, x: Math.max(0, Math.min(x, W - w)), y: Math.max(0, Math.min(y, H - w / ratio)) };
      draw();
    };
    const finish = (value) => {
      const resolve = done;
      done = null;
      if (dialog.open) dialog.close();
      resolve?.(value);
    };
    let drag = null;
    box.addEventListener("pointerdown", (e) => {
      e.preventDefault();
      box.setPointerCapture(e.pointerId);
      const resize = e.target.classList.contains("crop-handle");
      drag = { resize, sx: e.clientX, sy: e.clientY, start: { ...frame } };
    });
    box.addEventListener("pointermove", (e) => {
      if (!drag) return;
      const k = scale(), f = drag.start;
      const dx = (e.clientX - drag.sx) / k, dy = (e.clientY - drag.sy) / k;
      if (drag.resize) fit(f.x, f.y, f.w + Math.max(dx, dy * ratio));
      else fit(f.x + dx, f.y + dy, f.w);
    });
    box.addEventListener("pointerup", () => { drag = null; });
    box.addEventListener("keydown", (e) => {
      const step = (e.shiftKey ? 0.1 : 0.02) * img.naturalWidth;
      const moves = { ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, -step], ArrowDown: [0, step] };
      if (moves[e.key]) fit(frame.x + moves[e.key][0], frame.y + moves[e.key][1], frame.w);
      else if (e.key === "+" || e.key === "=") fit(frame.x - step / 2, frame.y - step / 2 / ratio, frame.w + step);
      else if (e.key === "-" || e.key === "−") fit(frame.x + step / 2, frame.y + step / 2 / ratio, frame.w - step);
      else return;
      e.preventDefault();
    });
    dialog.addEventListener("click", (e) => {
      const what = e.target.closest("[data-crop-do]")?.dataset.cropDo;
      if (what) finish(what === "save" ? { ...frame } : what);
    });
    dialog.addEventListener("close", () => finish("cancel"));
    window.addEventListener("resize", () => {
      if (!dialog.open) return;
      size();
      draw();
    });
    // Resolves with the frame, "whole" or "cancel".
    return (url, wanted) => new Promise((resolve, reject) => {
      ratio = wanted;
      done = resolve;
      img.onerror = () => reject(new Error("not a picture the browser can show"));
      img.onload = () => {
        dialog.showModal();
        size();
        const W = img.naturalWidth, H = img.naturalHeight, w = Math.min(W, H * ratio);
        fit((W - w) / 2, (H - w / ratio) / 2, w);
        box.focus();
      };
      img.src = url;
    });
  })();
  for (const form of document.querySelectorAll("form[data-crop]")) {
    const input = form.querySelector("input[type=file]");
    for (const send of form.querySelectorAll("[data-upload-send]")) send.hidden = true;
    input.addEventListener("change", async () => {
      const file = input.files[0];
      if (!file) return;
      const [outW, outH] = CROP_SIZE[form.dataset.crop]();
      const url = URL.createObjectURL(file);
      // One the browser cannot show goes as it is: the server says what is wrong with it.
      const chosen = await cropper(url, outW / outH).catch(() => "whole");
      if (chosen === "cancel") {
        URL.revokeObjectURL(url);
        input.value = "";
        return;
      }
      if (chosen !== "whole") {
        const img = new Image();
        img.src = url;
        await img.decode();
        const canvas = document.createElement("canvas");
        canvas.width = Math.min(outW, Math.round(chosen.w));
        canvas.height = Math.round((canvas.width * outH) / outW);
        const cut = (chosen.w * outH) / outW;
        canvas.getContext("2d").drawImage(img, chosen.x, chosen.y, chosen.w, cut, 0, 0, canvas.width, canvas.height);
        const type = form.dataset.crop === "logo" ? "image/png" : "image/webp";
        const blob = await new Promise((resolve) => canvas.toBlob(resolve, type, 0.9));
        if (blob) {
          // In the form itself, so that the page that follows shows how it went.
          const files = new DataTransfer();
          files.items.add(new File([blob], `picture.${type.split("/")[1]}`, { type }));
          input.files = files.files;
        }
      }
      URL.revokeObjectURL(url);
      for (const send of form.querySelectorAll("[data-upload-send]")) {
        send.hidden = false;
        send.querySelector("button").ariaBusy = "true";
      }
      form.submit();
    });
  }

  // The page of a job that is not finished: read it again when the job goes on, and regularly,
  // seldom while the live updates come. Only the parts that changed are replaced.
  const jobPage = document.querySelector("[data-live-job]");
  if (jobPage) {
    const JOB_EVERY = 4000;
    const JOB_LIVE = 30000;
    const id = jobPage.dataset.liveJob;
    const main = document.getElementById("main");
    let shown = []; // the HTML of the parts, as the server sent it
    let timer;
    let reading = false;
    let again = false;
    let active = true;

    const show = (fresh) => {
      const parts = [...fresh.children];
      const next = parts.map((part) => part.outerHTML);
      const old = [...main.children];
      parts.forEach((part, i) => {
        if (old[i] && next[i] === shown[i]) return;
        // What the user opened stays open.
        const open = old[i] ? [...old[i].querySelectorAll("details")].map((d) => d.open) : [];
        part.querySelectorAll("details").forEach((d, n) => { d.open = open[n] ?? d.open; });
        if (old[i]) old[i].replaceWith(part);
        else main.append(part);
        window.majakka.arrangeTables?.(part);
        localTimes(part);
      });
      old.slice(parts.length).forEach((part) => part.remove());
      shown = next;
    };

    const read = async () => {
      clearTimeout(timer);
      if (!active || document.hidden) return; // goes on when the tab is shown again
      if (reading) {
        again = true;
        return;
      }
      reading = true;
      again = false;
      try {
        const response = await fetch(location.href, { headers: { "X-Majakka-Background": "1" } });
        if (response.redirected || response.status === 404) { // signed out, or deleted
          active = false;
          location.reload();
          return;
        }
        if (response.ok) {
          const page = new DOMParser().parseFromString(await response.text(), "text/html");
          active = Boolean(page.querySelector("[data-live-job]"));
          show(page.getElementById("main"));
        }
      } catch {
        // Majakka may be restarting: try again later.
      } finally {
        reading = false;
      }
      if (active) timer = setTimeout(read, again ? 0 : live ? JOB_LIVE : JOB_EVERY);
    };
    document.addEventListener("majakka:live", ({ detail }) => {
      if (detail.topic === "ready" || detail.topic === "lost" || detail.id === id) read();
    });
    document.addEventListener("visibilitychange", read);
    window.addEventListener("pageshow", (e) => e.persisted && read());
    timer = setTimeout(read, JOB_EVERY);
  }
})();

// A button that copies its data-copy. It shows a check mark for a moment.
(() => {
  // Without HTTPS a browser has no navigator.clipboard.
  const copy = async (text) => {
    if (navigator.clipboard) return navigator.clipboard.writeText(text);
    const field = document.createElement("textarea");
    field.value = text;
    field.style.cssText = "position: fixed; opacity: 0";
    document.body.append(field);
    field.focus({ preventScroll: true });
    field.select();
    const done = document.execCommand("copy");
    field.remove();
    if (!done) throw new Error("not copied");
  };
  document.addEventListener("click", async (e) => {
    const button = e.target.closest("[data-copy]");
    if (!button) return;
    const { title } = button;
    if (button.classList.contains("copied")) return;
    try {
      await copy(button.dataset.copy);
      button.classList.add("copied");
      button.title = "Copied";
    } catch {
      button.title = `Could not copy it: ${button.dataset.copy}`;
    }
    button.focus({ preventScroll: true });
    setTimeout(() => {
      button.classList.remove("copied");
      button.title = title;
    }, 2000);
  });
})();
