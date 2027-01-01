// Dashboard: loads panel contents, draws charts, and lets users arrange panels.
// The pages of plugins use it too, and work the same. Panels can be moved and resized at any
// time, which is saved at once, except while customizing. Only if the author of the plugin does
// not allow any of that, there is no layout form.
// The Host details drawer (drawer.js) has panels too. They show the same and their buttons work, but
// they have no place in a layout: as high as what is in them.
(() => {
  const grid = document.getElementById("dashboard");
  const COLUMNS = 12;
  const MAX_ROWS = 20;
  const TRACKS = 6; // of the grid, for each column and row: sizes go in sixths
  const STEP = 2; // tracks: users resize in thirds
  const tracks = (size) => Math.round(size * TRACKS); // sizes are floats
  // The next size in thirds from this many tracks, in a direction.
  const nextStep = (now, direction) =>
    direction > 0 ? Math.floor(now / STEP) * STEP + STEP * direction
      : direction < 0 ? Math.ceil(now / STEP) * STEP + STEP * direction : now;
  const layoutForm = document.getElementById("layout-form");
  const csrf = grid.dataset.csrf;
  const panels = () => [...grid.querySelectorAll(":scope > .panel")];
  const drawer = document.getElementById("drawer-content");
  const drawerPanels = () => [...drawer.querySelectorAll(".panel")];
  const everyPanel = () => [...panels(), ...drawerPanels()];
  // For what is in a panel, wherever that is.
  const listen = (type, handle) => {
    for (const place of [grid, drawer]) place.addEventListener(type, (e) => { if (e.target.closest(".panel")) handle(e); });
  };
  const url = (panel) => `/dashboard/panels/${panel.dataset.panel}`;
  const clamp = (n, lo, hi) => Math.min(hi, Math.max(lo, n));
  let editing = false;
  const loaded = new WeakSet(); // panels that have shown their contents
  const searching = (panel) => Object.entries(viewOf(panel)).some(([k, v]) => k.startsWith("search.") && v);

  // A phone has only the graphs and links of some pages, and no widgets ("phones" in majakka.css).
  // What it leaves out is not asked for either, until the window gets wider.
  const phone = window.matchMedia("(max-width: 640px)");
  // Only the title bar is shown, and nothing is loaded. A phone has no button for it, so it shows all.
  const isCollapsed = (panel) => "collapsed" in panel.dataset && !phone.matches;

  // ---------------------------------------------------------------- sizes
  // A panel keeps the width its user chose, but is drawn wider when that many
  // columns would be narrower than the plugin's minimum on this screen.
  // gap: the space between two panels, which is their margins. row and column: one track.
  const metrics = () => {
    const style = getComputedStyle(grid);
    const gap = -2 * parseFloat(style.marginLeft);
    const row = parseFloat(style.gridAutoRows);
    return { gap, row, column: Math.max(1, grid.clientWidth / (COLUMNS * TRACKS)) };
  };
  // A panel with graphs and no table never scrolls: the graphs shrink, and if that is not enough
  // the panel is drawn larger. Here is what it needs in pixels, with graphs of the usual and of
  // the smallest size: {width, minWidth, height, minHeight}. Users cannot make it smaller than
  // the usual graphs need. See drawCharts.
  const needs = new WeakMap();
  const columnsFor = (pixels, { gap, column }) =>
    clamp(Math.ceil((pixels + gap) / column - 0.001) / TRACKS, 1, COLUMNS);
  const rowsFor = (pixels, { gap, row }) => Math.ceil((pixels + gap) / row - 0.01) / TRACKS;
  const minColumns = (panel, m) => (iconsOnly(panel) ? iconColumns(panel, m)
    : columnsFor(Math.max(Number(panel.dataset.minWidth), needs.get(panel)?.minWidth ?? 0), m));
  // A Links panel with only icons can be as narrow as one of them, with room for the tools that show on hover above it,
  // in steps of resizing: thirds of a column. See titleRow.
  const iconsOnly = (panel) => {
    const items = [...(panel.querySelector(":scope > .panel-body > .links")?.children ?? [])];
    return items.length > 0 && items.every((li) => li.matches(".icon-links"));
  };
  const iconColumns = (panel, m) => {
    const rem = parseFloat(getComputedStyle(document.documentElement).fontSize);
    const pad = 2.2 * rem + 2; // of the header and the body, and the border
    const icon = panel.querySelector(".icon-links a")?.offsetWidth ?? 0;
    const tools = panel.querySelector(".head-tools")?.scrollWidth ?? 0;
    const pixels = Math.max(icon, tools) + pad;
    return clamp(Math.ceil(((pixels + m.gap) / m.column) / STEP - 0.001) * STEP / TRACKS, STEP / TRACKS, COLUMNS);
  };
  const sizeOf = (panel) => `${panel.dataset.width} ${panel.dataset.height}`;
  // PanelSpec.fit applies at the usual size, unless a user chose that size.
  const usual = (panel) => sizeOf(panel) === panel.dataset.usual && !("chosen" in panel.dataset);
  window.addEventListener("majakka:columns", () => fit()); // a panel may shrink to its content
  // PanelSpec.fit "height" and "window": these keep their width, until a user chooses a size.
  const LOWEST = 4; // rows, if there is hardly any room below the other panels
  const isAuto = (panel, kind) =>
    panel.dataset.fit === kind && !isCollapsed(panel) && usual(panel) && !panel.classList.contains("resizing");
  const fitHeights = (m) => {
    const top = (p) => p.getBoundingClientRect().top;
    const low = panels().filter((p) => isAuto(p, "height") && loaded.has(p));
    const rows = new Map();
    // Without scroll bars until all heights are set: Chrome keeps one that makes the text just too narrow to fit.
    // With a size that a user chose, forms and text still grow where they would scroll, such as in the next step.
    const grown = panels().filter((p) => p.dataset.fit === "height" && loaded.has(p) && !low.includes(p) && !isCollapsed(p)
      && !p.querySelector("table, .plot"));
    for (const p of [...low, ...grown]) p.classList.add("fitting-height");
    const needed = (p) => {
      p.classList.add("measuring-height");
      const height = rowsFor(p.getBoundingClientRect().height, m);
      p.classList.remove("measuring-height");
      return height;
    };
    for (const p of grown) p.style.setProperty("--h", tracks(Math.max(Number(p.dataset.height), needed(p))));
    for (const p of low) {
      const rowsNeeded = needed(p);
      // A long table scrolls in its panel; forms and text never do.
      rows.set(p, p.querySelector("table") ? Math.min(rowsNeeded, MAX_ROWS) : rowsNeeded);
    }
    for (const [p, height] of rows) p.style.setProperty("--h", tracks(height));
    const tops = new Map(low.map((p) => [p, Math.round(top(p))]));
    for (const p of low) {
      const beside = low.filter((other) => tops.get(other) === tops.get(p));
      p.style.setProperty("--h", tracks(Math.max(...beside.map((other) => rows.get(other)))));
    }
    for (const p of [...low, ...grown]) p.classList.remove("fitting-height");
    for (const p of panels().filter((one) => isAuto(one, "window"))) {
      const below = parseFloat(getComputedStyle(grid.parentElement).paddingBottom);
      const room = Math.floor(window.innerHeight - (top(p) + window.scrollY) - below);
      const high = Math.floor((room + m.gap) / m.row);
      p.style.setProperty("--h", Math.max(high, LOWEST * TRACKS));
      // The rest is less than a step of the grid. Nothing may be below it.
      const last = panels().every((other) => top(other) <= top(p));
      if (last && high >= LOWEST * TRACKS) p.style.height = `${room}px`;
    }
  };
  const fit = () => {
    const m = metrics();
    for (const p of panels()) p.style.height = "";
    for (const p of panels()) {
      const drawn = p.style.getPropertyValue("--w");
      const width = Math.max(Number(p.dataset.width), minColumns(p, m));
      if (isCollapsed(p)) { // as high as its title bar; the size it had stays in its dataset
        p.classList.remove("bare");
        if (!p.classList.contains("fitted")) p.style.setProperty("--w", tracks(width));
        const head = p.querySelector(":scope > .panel-head").offsetHeight + 2; // and the border
        p.style.setProperty("--h", Math.ceil((head + m.gap) / m.row - 0.001));
        continue;
      }
      // PanelSpec.fit: at its usual size, a panel is only as large as its content.
      const shrink = p.dataset.fit === "content" && loaded.has(p) && usual(p)
        && !p.classList.contains("resizing");
      const again = shrink && p.classList.contains("fitted");
      p.classList.toggle("fitted", shrink);
      p.style.setProperty("--w", tracks(width));
      p.style.setProperty("--h", tracks(Math.max(Number(p.dataset.height), rowsFor(needs.get(p)?.minHeight ?? 0, m))));
      if (!shrink) continue;
      if (again && searching(p)) {
        p.style.setProperty("--w", drawn); // not narrower with every letter
      } else {
        p.classList.add("measuring");
        const columns = Math.ceil((p.offsetWidth + m.gap) / m.column - 0.001) / TRACKS;
        p.classList.remove("measuring");
        p.style.setProperty("--w", tracks(clamp(columns, minColumns(p, m), width)));
      }
      p.style.setProperty("--h", Math.ceil((p.offsetHeight + m.gap) / m.row - 0.001));
    }
    fitHeights(m);
    for (const p of panels()) foldLinks(p); // the width of their column may have changed
    for (const p of panels()) titleRow(p);
  };
  // A group that the user opens or closes: the panel gets the height that it needs now.
  document.addEventListener("toggle", (e) => {
    if (!e.target.matches("details.group")) return;
    if (drawer.contains(e.target)) startIn(e.target);
    else fit();
  }, true);
  // A Links panel with only icons, made too short or too narrow for its title row, goes without it: without its icon,
  // title and name. Room is still kept for the tools that show on hover, in the corner: see .panel.bare.
  const titleRow = (p) => {
    const set = (bare) => {
      p.classList.toggle("bare", bare);
      if (!bare) return;
      const head = p.querySelector(":scope > .panel-head");
      const gap = parseFloat(getComputedStyle(head).columnGap) || 0;
      p.style.setProperty("--tools", `${head.offsetWidth - parseFloat(getComputedStyle(head).paddingRight) + gap}px`);
    };
    // One as large as its content has room enough.
    if (!iconsOnly(p) || isCollapsed(p) || p.matches(".fitted, .measuring")) {
      set(false);
      return;
    }
    const body = p.querySelector(":scope > .panel-body");
    const title = p.querySelector(".panel-title h2");
    set(false);
    // Measured without the tools, which take room only on hover, as during a resize.
    p.classList.add("measure-title");
    const cut = title.scrollWidth - title.clientWidth > 1;
    p.classList.remove("measure-title");
    if (!cut && body.scrollHeight - body.clientHeight <= 1 && body.scrollWidth - body.clientWidth <= 1) return;
    set(true);
  };
  // Of the page too: what is above the panels, such as a message, can go away.
  const watchSizes = () => {
    const observer = new ResizeObserver(fit);
    observer.observe(grid);
    observer.observe(grid.parentElement);
    window.addEventListener("resize", fit);
  };
  const resize = (panel, width, height) => {
    const m = metrics();
    const need = needs.get(panel);
    // One that is already smaller, such as on a small screen, can stay so.
    const least = (wanted, now) => Math.min(wanted, Number(now));
    const columns = need ? least(columnsFor(need.width, m), panel.dataset.width) : 0; // else minColumns decides
    const rows = need ? least(rowsFor(need.height, m), panel.dataset.height) : 1;
    panel.dataset.width = clamp(width, Math.max(columns, minColumns(panel, m)), COLUMNS);
    panel.dataset.height = clamp(height, Math.max(rows, 1), MAX_ROWS);
    if ("fit" in panel.dataset) panel.dataset.chosen = ""; // the usual size too, without fitting
    fit();
  };

  // ---------------------------------------------------------------- links with scores
  // Up to two lines of them. With more, only the first line, and a toggle on the second.
  const fold = (box, items, toggle, shown) => {
    for (const item of items.slice(shown)) item.hidden = true;
    [toggle.hidden, toggle.textContent] = [false, `${items.length - shown} more`];
    toggle.setAttribute("aria-expanded", "false");
  };
  const foldLinks = (within) => {
    const fitting = new Set(); // tables with Links.fit: all on one line, while there is room
    for (const box of within.querySelectorAll("[data-clamp]")) {
      const items = [...box.querySelectorAll(":scope > .scored")];
      const toggle = box.querySelector(":scope > .links-toggle");
      for (const item of items) item.hidden = false;
      toggle.hidden = true;
      if (box.dataset.open === "true") {
        [toggle.hidden, toggle.textContent] = [false, "Show less"];
        toggle.setAttribute("aria-expanded", "true");
        continue;
      }
      if ("fit" in box.dataset) {
        const wrap = box.closest(".table-wrap");
        if (wrap) fitting.add(wrap);
        continue;
      }
      // Links.shown: a number of them, and not as many as fit.
      if (box.dataset.shown) {
        const shown = Number(box.dataset.shown);
        if (items.length <= shown) continue;
        for (const item of items.slice(shown)) item.hidden = true;
        [toggle.hidden, toggle.textContent] = [false, `${items.length - shown} more`];
        toggle.setAttribute("aria-expanded", "false");
        continue;
      }
      const tops = [...new Set(items.map((item) => item.offsetTop))];
      if (tops.length <= 2 || !box.offsetParent) continue; // fits, or not shown now
      const first = items.filter((item) => item.offsetTop === tops[0]).length;
      for (const item of items.slice(first)) item.hidden = true;
      [toggle.hidden, toggle.textContent] = [false, `${items.length - first} more`];
      toggle.setAttribute("aria-expanded", "false");
    }
    // Wider than the panel: fold the longest lists first, until the table fits.
    for (const wrap of fitting) {
      if (!wrap.offsetParent) continue; // not shown now
      const open = [...wrap.querySelectorAll("[data-clamp][data-fit]")].filter(
        (b) => b.dataset.open !== "true",
      );
      const sized = open
        .map((box) => [box, [...box.querySelectorAll(":scope > .scored")]])
        .filter(([box, items]) => items.length > Number(box.dataset.shown || 1))
        .sort((a, b) => b[0].scrollWidth - a[0].scrollWidth);
      for (const [box, items] of sized) {
        if (wrap.scrollWidth <= wrap.clientWidth + 1) break;
        fold(box, items, box.querySelector(":scope > .links-toggle"), Number(box.dataset.shown || 1));
      }
      // Then each folded list shows again as many as fit on its line, with "N more" after them,
      // as long as the table gets no wider: the room that the column has is used.
      const room = Math.max(wrap.scrollWidth, wrap.clientWidth) + 1;
      for (const [box, items] of sized) {
        const toggle = box.querySelector(":scope > .links-toggle");
        let shown = items.filter((item) => !item.hidden).length;
        while (!toggle.hidden && shown < items.length) {
          items[shown].hidden = false;
          if (shown + 1 === items.length) toggle.hidden = true;
          else toggle.textContent = `${items.length - shown - 1} more`;
          if (wrap.scrollWidth > room) {
            items[shown].hidden = true;
            [toggle.hidden, toggle.textContent] = [false, `${items.length - shown} more`];
            break;
          }
          shown += 1;
        }
      }
    }
    partSecondLines(within);
  };
  // Two cells of a row with a second line (Cell.below): the last one ends at the edge of the table,
  // further to the left if it is long, and each one before it ends where the next one starts.
  const partSecondLines = (within) => {
    for (const row of within.querySelectorAll("tbody tr")) {
      const lines = [...row.querySelectorAll(".cell-below")].filter((line) => line.offsetParent);
      if (lines.length < 2) continue;
      for (const line of lines) line.style.left = line.style.maxWidth = "";
      const { left, right, width } = row.getBoundingClientRect();
      const starts = lines.map((line) => {
        const cell = line.closest("td"); // in line with the text above it
        return cell.getBoundingClientRect().left + parseFloat(getComputedStyle(cell).paddingLeft);
      });
      const wide = lines.map((line) => line.scrollWidth + 1);
      const gap = 16;
      let end = right - 6;
      for (let i = lines.length - 1; i >= 0; i -= 1) {
        // At most half of the row for those that move, so that the first keeps room.
        const start = i ? Math.max(Math.min(starts[i], end - wide[i]), left + width / 2) : starts[0];
        lines[i].style.left = `${start - lines[i].offsetParent.getBoundingClientRect().left}px`;
        lines[i].style.maxWidth = `${Math.max(0, end - start)}px`;
        end = start - gap;
      }
    }
  };
  listen("click", (e) => {
    const toggle = e.target.closest(".links-toggle");
    if (!toggle) return;
    const box = toggle.parentElement;
    box.dataset.open = box.dataset.open === "true" ? "false" : "true";
    foldLinks("fit" in box.dataset ? box.closest(".table-wrap") || box.parentElement : box.parentElement);
  });
  window.addEventListener("majakka:columns", () => everyPanel().forEach(foldLinks));

  // Links that open a window of their own, such as a console (Cell.window). Without scripts, or
  // if the browser blocks it, they open in a tab.
  listen("click", (e) => {
    const link = e.target.closest("a[data-window]");
    if (!link || e.ctrlKey || e.metaKey || e.shiftKey || e.button !== 0) return;
    e.preventDefault();
    // A console of Majakka may have to sign in somewhere first, and its window says so: see below.
    const own = link.origin === location.origin && link.pathname.startsWith("/consoles/");
    const opened = window.open(link.href, "_blank", `${WINDOW}${own ? "" : ",noopener"}`);
    if (opened) consoles.add(opened);
  });
  const WINDOW = "popup,width=1100,height=820";
  const consoles = new WeakSet();
  // From native-console.js, when its window goes on to a sign-in. Nobody can see from here when that is done, so ask.
  window.addEventListener("message", async (e) => {
    if (e.origin !== location.origin || !consoles.has(e.source) || e.data?.console !== "sign-in") return;
    const { name, where, open } = e.data;
    const text = `Sign in to ${where} in the window that opened. Once you are signed in there, you can close it, and open the console of ${name}.`;
    // In a window of its own: the other one let go of this page, which then may not change it either.
    if (await window.majakka.ask(text, [], [], { ok: "Open the console" })) window.open(open, "_blank", `${WINDOW},noopener`);
  });

  // ---------------------------------------------------------------- charts
  const SVG = "http://www.w3.org/2000/svg";
  const svg = (name, attrs, parent) => {
    const el = document.createElementNS(SVG, name);
    for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
    parent?.append(el);
    return el;
  };
  const html = (name, className, text, parent) => {
    const el = document.createElement(name);
    if (className) el.className = className;
    if (text != null) el.textContent = text; // never innerHTML: names may come from hosts
    parent?.append(el);
    return el;
  };
  // Made when first used: this script runs before majakka.js, which has the format of the user.
  const numbers = (options) => {
    let made;
    return { format: (n) => (made ??= window.majakka.numberFormat(options)).format(n) };
  };
  const number = numbers({ maximumFractionDigits: 2 });
  const compact = numbers({ notation: "compact", maximumFractionDigits: 1 });

  const ticks = (lo, hi) => {
    const raw = (hi - lo || 1) / 4;
    const power = 10 ** Math.floor(Math.log10(raw));
    const step = [1, 2, 2.5, 5, 10].map((f) => f * power).find((s) => s >= raw * 0.999);
    const out = [];
    for (let i = Math.floor(lo / step + 1e-9); ; i++) {
      out.push(Number((i * step).toPrecision(12)));
      if (i * step >= hi - step * 1e-9) return out;
    }
  };

  // A bar with a rounded data end and a square end at the baseline.
  const bar = (x, y, w, h, up, round) => {
    const r = round ? Math.min(4, w / 2, h) : 0;
    return up
      ? `M${x} ${y + h}V${y + r}Q${x} ${y} ${x + r} ${y}H${x + w - r}Q${x + w} ${y} ${x + w} ${y + r}V${y + h}Z`
      : `M${x} ${y}V${y + h - r}Q${x} ${y + h} ${x + r} ${y + h}H${x + w - r}Q${x + w} ${y + h} ${x + w} ${y + h - r}V${y}Z`;
  };

  const nameOf = (figure, chart) => chart.title || figure.closest(".panel").querySelector("h2").textContent;
  const RING = 140; // pixels
  const SMALLEST_RING = 72;
  const EASY_RING = 100; // it does not get smaller than this only to show more parts
  const AXES = 170; // the height of the other charts
  const LOWEST_AXES = 90;
  const drawn = new WeakMap(); // figure -> {width, minWidth, height, minHeight, now}; now: its height
  const LEAST = 4; // parts of a ring that are always shown: any others are folded into the last one
  const COLORS = 8;
  const ringColor = (i) => `var(--series-${[2, 1][i] ?? i + 1})`; // orange first, and then blue
  // Chart.colors: those of the theme, where a colour means something.
  const MEANING = {
    red: "var(--error)", orange: "var(--warn)", yellow: "var(--caution)",
    green: "var(--ok)", blue: "var(--info)", grey: "var(--muted)",
  };
  const OTHERS = "!"; // see chosen_keys() in core/plugins/panels.py
  // Parts of a total. If the chart is a filter, its parts and the legend are buttons. It shows as
  // many parts as fit in ``room`` pixels of height, and adds up the others in one more.
  const drawRing = (figure, plot, width, chart, cut, room = RING) => {
    const panel = figure.closest(".panel");
    const values = chart.series[0].values.map((v) => v ?? 0);
    const total = values.reduce((a, b) => a + b, 0);
    let chosen = chart.filter ? viewOf(panel)[chart.filter] : "";
    // A value that is none of its parts, such as "all" from a row of a table clicked again,
    // chooses none of them: all are shown as usual, and not greyed.
    if (chosen && !chosen.startsWith(`${OTHERS}\n`) && !chart.keys.includes(chosen)) chosen = "";
    const clickable = chart.filter && canFilter(panel, chart.filter);
    const size = RING; // it is drawn in this size, and scaled below
    const thick = 20;
    const r = (size - thick) / 2;
    const ring = html("div", "ring", null, plot);
    const root = svg("svg", { width: SMALLEST_RING, height: SMALLEST_RING, viewBox: `0 0 ${size} ${size}`, role: "img" }, ring);
    const pressed = (part) => Boolean(chosen) && (part.rest
      ? chosen.startsWith(`${OTHERS}\n`) || part.rest.includes(chosen)
      : chosen === part.key);
    // After a resize, some of the chosen others can have a part of their own.
    const but = chosen?.startsWith(`${OTHERS}\n`) ? chosen.split("\n") : null;
    const isOff = (part) => Boolean(chosen) && !pressed(part) && !(but && !part.rest && !but.includes(part.key));
    const choose = (part) => setView(panel, chart.filter, pressed(part) ? "" : part.value, 0);
    // The first ones, and the others as one, with ``lines`` in all.
    const partsFor = (lines) => {
      const all = chart.labels.map((label, i) => ({
        label, value: chart.keys[i], key: chart.keys[i], segment: chart.keys[i], n: values[i], color: MEANING[chart.colors?.[i]] ?? ringColor(i),
      }));
      if (all.length <= Math.min(lines, COLORS)) return all;
      const shown = all.slice(0, Math.min(lines - 1, COLORS));
      const rest = all.slice(shown.length);
      return [...shown, {
        label: `${rest.length} other${rest.length > 1 ? "s" : ""}`, n: rest.reduce((sum, p) => sum + p.n, 0),
        value: [OTHERS, ...shown.map((p) => p.key)].join("\n"), segment: OTHERS, rest: rest.map((p) => p.key), color: "var(--muted)",
      }];
    };
    const tip = html("div", "tip", null, plot);
    tip.hidden = true;
    // The parts as arcs of a circle, with a tooltip, and a filter if the chart is one. Returns
    // where each one starts and ends, in radians clockwise from the top.
    const wedges = (parts, root, middle, size) => {
      const around = 2 * Math.PI * middle.r;
      const visible = parts.filter((p) => p.n > 0).length;
      const out = [];
      let start = 0;
      for (const part of parts) {
        if (part.n <= 0) continue;
        const length = (part.n / total) * around;
        const drawn = visible > 1 ? Math.max(1, length - 2) : length; // 2px between the parts
        const arc = svg("circle", {
          ...middle, stroke: part.color, class: isOff(part) ? "off" : "", "pointer-events": "stroke",
          "stroke-dasharray": `${drawn} ${around - drawn}`, "stroke-dashoffset": -start,
          transform: `rotate(-90 ${size / 2} ${size / 2})`,
        }, root);
        out.push({ part, from: (start / around) * 2 * Math.PI, to: ((start + length) / around) * 2 * Math.PI });
        start += length;
        arc.addEventListener("pointermove", (e) => {
          const box = plot.getBoundingClientRect();
          tip.replaceChildren();
          const row = html("div", "", null, tip);
          html("strong", "", `${part.label}: ${number.format(part.n)}`, row);
          html("span", "muted", `${Math.round((part.n / total) * 100)}%`, row);
          tip.hidden = false;
          tip.style.left = `${clamp(e.clientX - box.left + 12, 0, Math.max(0, width - tip.offsetWidth))}px`;
          tip.style.top = `${e.clientY - box.top + 12}px`;
        });
        arc.addEventListener("pointerleave", () => (tip.hidden = true));
        if (clickable) {
          arc.dataset.segment = part.segment;
          arc.addEventListener("click", () => choose(part));
        }
      }
      return out;
    };
    if (panel.dataset.legend === "on_ring") {
      drawLabelledRing(figure, plot, ring, root, width, chart, total, partsFor(COLORS + 1), wedges, isOff);
      return;
    }
    const middle = { cx: size / 2, cy: size / 2, r, "stroke-width": thick };
    if (!total) svg("circle", { ...middle, class: "track" }, root);
    const legend = html("div", "legend", null, ring);
    const list = (parts, columns) => {
      legend.replaceChildren();
      legend.style.gridTemplateRows = `repeat(${Math.ceil(parts.length / columns)}, auto)`;
      for (const part of parts) {
        const item = html(clickable ? "button" : "span", isOff(part) ? "off" : "", null, legend);
        html("i", "swatch", null, item).style.background = part.color;
        html("span", "", part.label, item);
        html("span", "count", number.format(part.n), item);
        if (!clickable) continue;
        item.type = "button";
        item.dataset.segment = part.segment;
        item.setAttribute("aria-pressed", String(pressed(part)));
        item.addEventListener("click", () => choose(part));
      }
      // The legend is on the right, and the ring gets the space that is left.
      ring.classList.add("measuring");
      const beside = Math.ceil(legend.getBoundingClientRect().width) + parseFloat(getComputedStyle(ring).columnGap);
      ring.classList.remove("measuring");
      const now = clamp(width - beside, SMALLEST_RING, RING);
      root.setAttribute("width", now);
      return { parts, columns, beside, high: legend.offsetHeight };
    };
    // More than the least only if that needs no more height than there is, and leaves the ring its size.
    const least = list(partsFor(LEAST), 1);
    const wide = Math.max(least.beside, width - EASY_RING);
    let best = least;
    for (const columns of [1, 2]) {
      const space = columns === 1 ? wide : width - RING;
      for (let lines = COLORS + 1; lines > LEAST; lines--) {
        const parts = partsFor(lines);
        if (parts.length <= best.parts.length) break;
        const found = list(parts, columns);
        if (found.high <= room && found.beside <= space) {
          best = found;
          break;
        }
      }
    }
    const { parts, beside, high } = list(best.parts, best.columns);
    root.setAttribute("aria-label", `${nameOf(figure, chart)}: ${parts.map((p) => `${p.label} ${number.format(p.n)}`).join(", ")}`);
    wedges(parts, root, middle, size);
    const text = { x: size / 2, "text-anchor": "middle" };
    svg("text", { ...text, y: size / 2 + (chart.unit ? 5 : 10), class: "total" }, root).textContent =
      (total >= 10000 ? compact : number).format(total);
    svg("text", { ...text, y: size / 2 + 23 }, root).textContent = chart.unit;

    const free = Math.min(RING, width - beside);
    const now = clamp(cut ? Math.min(free, room) : free, SMALLEST_RING, RING);
    root.setAttribute("width", now);
    root.setAttribute("height", now);
    drawn.set(figure, {
      // What it needs is about the least it can show, so that a panel can always be made smaller again.
      width: RING + least.beside, minWidth: SMALLEST_RING + least.beside,
      height: Math.max(RING, least.high), minHeight: Math.max(SMALLEST_RING, least.high), now: Math.max(now, high),
      folded: parts.length < chart.labels.length,
    });
  };

  // Placement.legend "on_ring": no legend; the ring fills the panel, and each part has its name and
  // number on it. Where both do not fit, only the number; where that does not fit either,
  // nothing, and the part tells them in its tooltip, as always.
  const BIGGEST_RING = 320; // pixels
  const LABEL_LINE = 13; // pixels from one line of a label to the next
  const drawLabelledRing = (figure, plot, ring, root, width, chart, total, parts, wedges, isOff) => {
    ring.classList.add("on-ring");
    const body = figure.closest(".panel-body");
    const style = getComputedStyle(body);
    const pad = parseFloat(style.paddingTop) + parseFloat(style.paddingBottom);
    const above = figure.offsetHeight - plot.offsetHeight; // a title of the chart
    const high = body.clientHeight - pad - above;
    const size = Math.floor(clamp(Math.min(width, high), SMALLEST_RING, BIGGEST_RING));
    // Drawn in pixels, not scaled, so that the text keeps its size and can be measured.
    root.setAttribute("viewBox", `0 0 ${size} ${size}`);
    root.setAttribute("width", size);
    root.setAttribute("height", size);
    const outer = size / 2 - 1;
    const thick = Math.round(size * 0.28);
    const inner = outer - thick;
    const c = size / 2;
    const middle = { cx: c, cy: c, r: outer - thick / 2, "stroke-width": thick };
    root.setAttribute("aria-label", `${nameOf(figure, chart)}: ${parts.map((p) => `${p.label} ${number.format(p.n)}`).join(", ")}`);
    if (!total) svg("circle", { ...middle, class: "track" }, root);
    const placed = wedges(parts, root, middle, size);
    const labels = svg("g", { class: "labels", "aria-hidden": "true" }, root);
    // Whether a box of w by h, centred at the middle of the band of a part, is inside the part.
    const inside = (w, h, from, to) => {
      const at = (from + to) / 2;
      const x = c + middle.r * Math.sin(at);
      const y = c - middle.r * Math.cos(at);
      const whole = placed.length === 1;
      for (const [dx, dy] of [[-1, -1], [0, -1], [1, -1], [1, 0], [1, 1], [0, 1], [-1, 1], [-1, 0]]) {
        const px = x + (dx * w) / 2 - c;
        const py = y + (dy * h) / 2 - c;
        const far = Math.hypot(px, py);
        if (far < inner + 2 || far > outer - 2) return false;
        if (whole) continue;
        let angle = Math.atan2(px, -py); // clockwise from the top
        if (angle < from - Math.PI) angle += 2 * Math.PI;
        if (angle > to + Math.PI) angle -= 2 * Math.PI;
        const margin = 3 / far; // 3 pixels from the gap between the parts
        if (angle < from + margin || angle > to - margin) return false;
      }
      return { x, y };
    };
    for (const { part, from, to } of placed) {
      const label = svg("text", { "text-anchor": "middle", class: isOff(part) ? "off" : "" }, labels);
      const count = number.format(part.n);
      // Name and number on one line, or on two, or only the number: [name, number] a line.
      const tries = [[[`${part.label} `, count]], [[part.label, ""], ["", count]], [["", count]]];
      const fits = tries.some((lines) => {
        label.replaceChildren();
        const rows = lines.map(([name, n], i) => {
          const row = svg("tspan", { x: 0, dy: i ? LABEL_LINE : 0 }, label);
          if (name) row.append(name);
          if (n) svg("tspan", { class: "count" }, row).textContent = n;
          return row;
        });
        const h = lines.length * LABEL_LINE;
        const at = inside(label.getBBox().width, h, from, to);
        if (!at) return false;
        for (const row of rows) row.setAttribute("x", at.x);
        label.setAttribute("y", at.y - h / 2 + LABEL_LINE - 3); // the first baseline
        return true;
      });
      if (!fits) label.remove();
    }
    // The total in the hole, as large as fits; the unit below it only if it fits too.
    const big = Math.max(10, Math.round(inner * 0.6));
    const totalText = svg("text", { x: c, "text-anchor": "middle", class: "total" }, root);
    totalText.textContent = (total >= 10000 ? compact : number).format(total);
    totalText.style.fontSize = `${big}px`;
    let baseline = c + big * 0.35;
    if (chart.unit) {
      const below = c + big * 0.2 + LABEL_LINE;
      const unit = svg("text", { x: c, y: below, "text-anchor": "middle", class: "unit" }, root);
      unit.textContent = chart.unit;
      const room = 2 * Math.sqrt(Math.max(0, (inner - 3) ** 2 - (below - c) ** 2));
      if (unit.getComputedTextLength() <= room) baseline = c + big * 0.2;
      else unit.remove();
    }
    totalText.setAttribute("y", baseline);
    drawn.set(figure, {
      width: RING, minWidth: SMALLEST_RING, height: RING, minHeight: SMALLEST_RING, now: size, folded: false,
    });
  };

  // ``cut``: how much lower than usual to draw it, in pixels.
  // ``room``: the height that a ring can use for its legend.
  const drawChart = (figure, cut = 0, room = undefined) => {
    const plot = figure.querySelector(".plot");
    const width = plot.clientWidth;
    if (!width) return;
    const chart = JSON.parse(figure.dataset.chart);
    if (chart.kind === "ring") {
      plot.replaceChildren();
      drawRing(figure, plot, width, chart, cut, room);
      return;
    }
    const { kind, labels, series, stacked, unit } = chart;
    const color = (i) => `var(--series-${i + 1})`;
    plot.replaceChildren();

    const values = stacked
      ? labels.map((_, i) => series.reduce((sum, s) => sum + (s.values[i] ?? 0), 0))
      : series.flatMap((s) => s.values.filter((v) => v !== null));
    // Bars and areas show size by length, so their axis has to include zero.
    const fromZero = kind !== "line";
    const lowest = values.length ? Math.min(...values) : 0;
    const highest = values.length ? Math.max(...values) : 1;
    const lo = fromZero ? Math.min(0, lowest) : lowest;
    let hi = fromZero ? Math.max(0, highest) : highest;
    if (hi === lo) hi = lo + 1;
    const marks = ticks(lo, hi);
    const [bottom, top] = [marks[0], marks.at(-1)];
    const format = Math.max(Math.abs(bottom), Math.abs(top)) >= 10000 ? compact : number;

    const height = AXES - cut;
    const left = 12 + 7 * Math.max(...marks.map((t) => format.format(t).length));
    const [right, up, down] = [12, 8, 22];
    const root = svg("svg", { width, height, role: "img", tabindex: "0" }, plot);
    root.setAttribute("aria-label", `${nameOf(figure, chart)}. Use the arrow keys to read values.`);
    const y = (v) => up + (1 - (v - bottom) / (top - bottom)) * (height - up - down);
    const inner = width - left - right;
    const band = inner / labels.length;
    const isBar = kind === "bar";
    const x = (i) =>
      isBar || labels.length === 1
        ? left + band * (i + 0.5)
        : left + (inner * i) / (labels.length - 1);

    for (const t of marks) {
      const line = t === 0 ? "axis" : "gridline";
      svg("line", { x1: left, x2: width - right, y1: y(t), y2: y(t), class: line }, root);
      svg("text", { x: left - 6, y: y(t) + 4, "text-anchor": "end" }, root).textContent =
        format.format(t);
    }
    // As many x labels as fit; the tooltip and the table have all of them.
    const longest = Math.max(...labels.map((l) => Math.min(l.length, 16)));
    const every = Math.ceil(((longest * 7 + 12) * labels.length) / inner);
    labels.forEach((label, i) => {
      if (i % every) return;
      const anchor = isBar || labels.length === 1 ? "middle" : i === 0 ? "start" : "middle";
      const room = width - x(i);
      if (anchor === "middle" && room < (Math.min(label.length, 16) * 7) / 2) return;
      const text = svg("text", { x: x(i), y: height - 6, "text-anchor": anchor }, root);
      text.textContent = label.length > 16 ? `${label.slice(0, 15)}…` : label;
    });

    if (isBar) {
      const lanes = stacked ? 1 : series.length;
      const size = Math.max(1, Math.min(24, (band * 0.8 - 2 * (lanes - 1)) / lanes));
      labels.forEach((_, i) => {
        let base = 0;
        const last = series.findLastIndex((s) => s.values[i]);
        series.forEach((s, n) => {
          const v = s.values[i];
          if (!v) return;
          const lane = stacked ? 0 : n - (lanes - 1) / 2;
          const a = y(base);
          const b = y(base + v);
          // 2px of surface between stacked parts.
          const gap = stacked && base ? Math.min(2, Math.abs(a - b) / 2) : 0;
          const d = bar(
            x(i) + lane * (size + 2) - size / 2, Math.min(a, b), size,
            Math.abs(a - b) - gap, v > 0, !stacked || n === last,
          );
          svg("path", { d, fill: color(n), "data-i": i }, root);
          if (stacked) base += v;
        });
      });
    } else {
      series.forEach((s, n) => {
        // Gaps in the data stay gaps in the line.
        const runs = [];
        s.values.forEach((v, i) => {
          if (v === null) return;
          if (i === 0 || s.values[i - 1] === null) runs.push([]);
          runs.at(-1).push([x(i), y(v)]);
        });
        for (const run of runs) {
          const d = `M${run.map((p) => p.join(" ")).join("L")}`;
          if (kind === "area") {
            const base = y(clamp(0, bottom, top));
            const area = `${d}L${run.at(-1)[0]} ${base}L${run[0][0]} ${base}Z`;
            svg("path", { d: area, fill: color(n), opacity: 0.1 }, root);
          }
          svg("path", { d, stroke: color(n), class: "line" }, root);
          if (run.length === 1) {
            svg("circle", { cx: run[0][0], cy: run[0][1], r: 4, fill: color(n), class: "dot" }, root);
          }
        }
      });
    }

    if (series.length > 1) {
      const legend = html("div", "legend", null, plot);
      series.forEach((s, n) => {
        const item = html("span", "", null, legend);
        html("i", isBar ? "swatch" : "swatch stroke", null, item).style.background = color(n);
        item.append(s.name);
      });
    }
    const high = plot.offsetHeight;
    drawn.set(figure, { width: 0, minWidth: 0, height: high + cut, minHeight: high + cut - AXES + LOWEST_AXES, now: high });

    // One readout for pointer and keyboard, listing every series.
    const hover = svg("g", { class: "hover" }, root);
    const tip = html("div", "tip", null, plot);
    tip.hidden = true;
    let current = -1;
    const show = (i) => {
      current = i;
      hover.replaceChildren();
      root.querySelectorAll("[data-i]").forEach((b) =>
        b.classList.toggle("lit", Number(b.dataset.i) === i));
      if (!isBar) {
        svg("line", { x1: x(i), x2: x(i), y1: up, y2: height - down, class: "crosshair" }, hover);
      }
      tip.replaceChildren();
      html("div", "muted", labels[i], tip);
      series.forEach((s, n) => {
        const v = s.values[i];
        if (!isBar && v !== null) {
          svg("circle", { cx: x(i), cy: y(v), r: 4, fill: color(n), class: "dot" }, hover);
        }
        const row = html("div", "", null, tip);
        html("i", "swatch stroke", null, row).style.background = color(n);
        html("strong", "", v === null ? "-" : `${number.format(v)}${unit ? ` ${unit}` : ""}`, row);
        html("span", "muted", s.name, row);
      });
      tip.hidden = false;
      const besides = x(i) + 12;
      const fits = besides + tip.offsetWidth <= width;
      tip.style.left = `${fits ? besides : Math.max(0, x(i) - 12 - tip.offsetWidth)}px`;
    };
    const hide = () => {
      current = -1;
      tip.hidden = true;
      hover.replaceChildren();
      root.querySelectorAll(".lit").forEach((b) => b.classList.remove("lit"));
    };
    root.addEventListener("pointermove", (e) => {
      const at = e.clientX - root.getBoundingClientRect().left - left;
      const i = isBar || labels.length === 1
        ? Math.floor(at / band)
        : Math.round((at / inner) * (labels.length - 1));
      show(clamp(i, 0, labels.length - 1));
    });
    root.addEventListener("pointerleave", hide);
    root.addEventListener("blur", hide);
    root.addEventListener("keydown", (e) => {
      const step = { ArrowLeft: -1, ArrowRight: 1 }[e.key];
      if (!step) return;
      e.preventDefault();
      show(current < 0 ? (step > 0 ? 0 : labels.length - 1) : clamp(current + step, 0, labels.length - 1));
    });
  };

  // All charts of a panel, so that they fit in it.
  const drawCharts = (panel) => {
    const body = panel.querySelector(".panel-body");
    const figures = [...body.querySelectorAll(".chart")];
    const graphs = figures.length > 0 && !body.querySelector(".table-wrap");
    panel.classList.toggle("graphs", graphs);
    for (const f of figures) drawChart(f);
    const before = JSON.stringify(needs.get(panel));
    needs.delete(panel);
    const found = figures.map((f) => drawn.get(f));
    if (graphs && found.every(Boolean)) {
      const style = getComputedStyle(body);
      const [above, below, left, right] = ["Top", "Bottom", "Left", "Right"].map((s) => parseFloat(style[`padding${s}`]));
      const contents = document.createRange();
      contents.selectNodeContents(body);
      const high = contents.getBoundingClientRect().height + above + below;
      const head = panel.offsetHeight - body.offsetHeight;
      const sides = panel.offsetWidth - body.clientWidth + left + right;
      const total = (value) => found.reduce((sum, f) => sum + value(f), 0);
      needs.set(panel, {
        width: Math.max(...found.map((f) => f.width)) + sides,
        minWidth: Math.max(...found.map((f) => f.minWidth)) + sides,
        height: head + high + total((f) => f.height - f.now),
        minHeight: head + high - total((f) => f.now - f.minHeight),
      });
      // What does not fit is cut from all of them, as far as each can shrink.
      let over = high - body.clientHeight;
      if (over > 0.5) {
        const order = figures.map((f, i) => [f, found[i].now - found[i].minHeight]).sort((a, b) => a[1] - b[1]);
        order.forEach(([f, spare], i) => {
          const cut = Math.min(spare, over / (order.length - i));
          over -= cut;
          if (cut > 0) drawChart(f, cut, drawn.get(f).now - cut);
        });
      } else {
        // Room that is left is for more parts of the rings.
        const folded = figures.filter((f, i) => found[i].folded);
        for (const f of folded) drawChart(f, 0, Math.max(RING, drawn.get(f).now + Math.floor(-over / folded.length)));
      }
    }
    if (JSON.stringify(needs.get(panel)) !== before) fit();
  };

  // Redraw when a panel changes size; a chart's text must not be stretched.
  const drawnIn = new WeakMap();
  const observer = new ResizeObserver((entries) => {
    for (const { target, contentRect } of entries) {
      const size = `${contentRect.width} ${contentRect.height}`;
      if (drawnIn.get(target) === size) continue;
      drawnIn.set(target, size);
      if (!isCollapsed(target.closest(".panel"))) drawCharts(target.closest(".panel"));
    }
  });

  // ---------------------------------------------------------------- filters and selections
  // What a panel shows (its filters, and the search and page of its tables) and which
  // rows are ticked. Kept here, because loading a panel replaces its contents.
  const views = new WeakMap(); // panel -> {name: value}
  const ticked = new WeakMap(); // panel -> {table number: Set of keys}
  const viewOf = (panel) => views.get(panel) ?? views.set(panel, {}).get(panel);
  const ticksOf = (panel, number) => {
    const all = ticked.get(panel) ?? ticked.set(panel, {}).get(panel);
    return (all[number] ??= new Set());
  };
  const settingsOf = (panel) => JSON.parse(panel.dataset.settings);
  // The panels that show `name` the same way: see PanelSpec.shares.
  const linked = (panel, name) => {
    const about = (p) => JSON.stringify(Object.entries(settingsOf(p)).filter(([, v]) => v !== "").sort());
    const source = (p) => p.dataset.panel.split("/")[0];
    const shares = (p) => p.dataset.shares.split(" ").includes(name);
    if (!shares(panel)) return [panel];
    const beside = grid.contains(panel) ? panels() : drawerPanels();
    return beside.filter((p) => shares(p) && source(p) === source(panel) && about(p) === about(panel));
  };
  // A shared filter does nothing without another panel to follow it.
  const canFilter = (panel, name) =>
    !panel.dataset.shares.split(" ").includes(name) || linked(panel, name).length > 1;
  const typing = new WeakMap();
  // What a page is about, such as a host, is in its address: a reload shows the same.
  const ownAddress = (grid.dataset.address ?? "").split(" ").filter(Boolean);
  const keepInAddress = (name, value) => {
    const address = new URL(location.href);
    if (!address.searchParams.has(name) && !ownAddress.includes(name)) return;
    address.searchParams.set(name, value);
    history.replaceState(history.state, "", address);
    // Where Save and Cancel go after customizing.
    for (const field of document.querySelectorAll("#edit-actions [name=query]")) field.value = address.searchParams;
    for (const link of document.querySelectorAll("#edit-actions a")) link.href = address;
  };
  const setView = (from, name, value, wait) => {
    if (grid.contains(from)) keepInAddress(name, value);
    // The time on the Jobs page: kept for the user, then the job widgets count its jobs.
    if (name === "range" && ownAddress.includes(name)) {
      const body = new URLSearchParams({ csrf, range: value });
      fetch("/jobs/range", { method: "POST", body }).then(() => document.dispatchEvent(new Event("majakka:range")));
    }
    const table = name.match(/^(?:search|sort|pick)\.(\d+)$/)?.[1];
    for (const panel of table === undefined ? linked(from, name) : [from]) {
      const view = viewOf(panel);
      view[name] = value;
      if (table !== undefined) delete view[`page.${table}`];
      else {
        // Other contents, such as of another host: nothing stays ticked.
        for (const key of Object.keys(view)) if (key.startsWith("page.")) delete view[key];
        ticked.delete(panel);
        showTicks(panel);
      }
      clearTimeout(typing.get(panel));
      typing.set(panel, setTimeout(() => load(panel), wait));
    }
  };
  // What the panels share, such as the chosen host: for a drawer that is opened from the page.
  window.addEventListener("majakka:view", ({ detail }) => {
    for (const panel of panels()) {
      for (const name of panel.dataset.shares.split(" ")) if (name && viewOf(panel)[name]) detail[name] = viewOf(panel)[name];
    }
  });
  const valueOf = (el) => (el.type === "checkbox" ? String(el.checked) : el.value);
  // Of the radios of a field with buttons, only the chosen one has its value.
  const counts = (el) => el.type !== "radio" || el.checked;
  const showTicks = (panel) => {
    for (const table of panel.querySelectorAll("[data-table]")) {
      const keys = ticksOf(panel, table.dataset.table);
      const boxes = [...table.querySelectorAll("[data-key]")];
      for (const box of boxes) box.checked = keys.has(box.dataset.key);
      const all = table.querySelector("[data-select-all]");
      if (all) {
        all.checked = boxes.length > 0 && boxes.every((b) => b.checked);
        all.indeterminate = !all.checked && boxes.some((b) => b.checked);
      }
      table.querySelector("[data-count]").textContent = keys.size ? `${keys.size} selected` : "";
      table.querySelector("[data-clear]").hidden = !keys.size;
      for (const b of table.querySelectorAll("[data-selection]")) b.disabled = !keys.size;
    }
    showWaiting(panel);
  };
  // While an action that was pressed has no answer yet, its button is a spinner and the others of
  // the panel are off. Also after the panel loads again meanwhile, which replaces its buttons.
  const unanswered = new Map(); // panel -> what identifies the button
  const identity = (b) => JSON.stringify([b.dataset.action, b.dataset.params, b.dataset.selection]);
  const showWaiting = (panel, pressed) => {
    const which = unanswered.get(panel);
    if (!which) return;
    const buttons = [...panel.querySelectorAll("[data-action]")];
    const spinning = pressed ?? buttons.find((b) => b.ariaBusy === "true") ?? buttons.find((b) => identity(b) === which);
    if (spinning) spinning.ariaBusy = "true";
    for (const b of buttons) {
      if (b.disabled) continue; // stays as it is afterwards
      b.disabled = true;
      b.dataset.held = "";
    }
  };
  const wait = (panel, button) => {
    unanswered.set(panel, identity(button));
    showWaiting(panel, button.isConnected ? button : undefined); // replaced while a question was open
  };
  const stopWaiting = (panel) => {
    unanswered.delete(panel);
    for (const b of panel.querySelectorAll("[data-action]")) {
      b.ariaBusy = null;
      if (!("held" in b.dataset)) continue;
      b.disabled = false;
      delete b.dataset.held;
    }
    showTicks(panel);
  };
  window.addEventListener("pageshow", (e) => {
    if (e.persisted) for (const panel of [...unanswered.keys()]) stopWaiting(panel);
  });
  // In a form: fields with ``when`` are only there for some choices, and so are placeholders.
  const showFields = (root) => root.querySelectorAll("form.panel-fields").forEach(window.majakka.showForm);
  // What someone typed in a form, or is typing in a filter, survives a reload.
  const keepInputs = (panel, body) => {
    const fields = [...body.querySelectorAll("[data-field]")];
    const typed = fields.filter((f) => f.dataset.touched && counts(f)).map((f) => [f.dataset.field, valueOf(f)]);
    // By the id, which a panel does not change. Files can only move along, not be typed again.
    const uploads = [...body.querySelectorAll("[data-files]")].filter((f) => f.files.length);
    const active = body.contains(document.activeElement) ? document.activeElement : null;
    const attribute = ["data-filter", "data-field"].find((a) => active?.hasAttribute(a));
    const radio = active?.type === "radio" ? `[value="${CSS.escape(active.value)}"]` : "";
    const at = attribute && `[${attribute}="${CSS.escape(active.getAttribute(attribute))}"]${radio}`;
    const caret = active?.matches("[type=text], [type=search]") ? active.selectionStart : null;
    return () => {
      for (const [name, value] of typed) {
        const same = [...body.querySelectorAll(`[data-field="${CSS.escape(name)}"]`)];
        const field = same.find((f) => f.type !== "radio" || f.value === value);
        if (!field) continue;
        if (field.type === "radio") field.checked = true;
        else if (field.type === "checkbox") field.checked = value === "true";
        else if (field.tagName !== "SELECT" || [...field.options].some((o) => o.value === value)) field.value = value;
        field.dataset.touched = "1";
        if ("cron" in field.dataset && field !== document.activeElement) window.majakka.explainCron(field);
      }
      for (const old of uploads) {
        const field = body.querySelector(`#${CSS.escape(old.id)}`);
        if (!field) continue;
        field.files = old.files;
        window.majakka.showChosen(field);
      }
      const again = at && body.querySelector(at);
      if (!again) return;
      const now = viewOf(panel)[again.dataset.filter];
      if (now !== undefined && again.type !== "checkbox" && again.tagName !== "SELECT") again.value = now;
      again.focus({ preventScroll: true });
      if (caret !== null) again.setSelectionRange(caret, caret);
    };
  };

  // ---------------------------------------------------------------- contents
  const timers = new WeakMap();
  const newest = new WeakMap(); // panel -> number of the last request: older answers are dropped
  const schedule = (panel) => {
    clearTimeout(timers.get(panel));
    // PanelContent.reload_seconds: something is going on, so don't wait until nobody uses it.
    const soon = Number(panel.querySelector("[data-reload]")?.dataset.reload);
    const seconds = soon || Number(panel.dataset.refresh);
    if (!seconds || !panel.isConnected) return;
    timers.set(panel, setTimeout(() => {
      if (!panel.isConnected) return; // the drawer was closed
      // Don't replace what someone is using, and don't work for a hidden tab.
      const busy = document.hidden || editing || panel.closest("details:not([open])") || (!soon && panel.querySelector(".panel-body").matches(":hover, :focus-within"));
      if (busy) schedule(panel);
      else load(panel);
    }, seconds * 1000));
  };
  // Signed out, or the server was reset: let the server show the right page.
  const leftTheApp = (response) => {
    if (response.redirected && !editing) location.reload();
    return response.redirected;
  };
  // PanelContent.title, unless the user chose one.
  const showTitle = (panel) => {
    const own = panel.querySelector("[data-own-name]")?.dataset.ownName;
    const title = panel.dataset.title || own || panel.dataset.usualTitle;
    panel.querySelector("h2").textContent = title;
    panel.setAttribute("aria-label", title);
    // PanelContent.subtitle, under the title, in place of the usual one while it is there.
    const subtitle = panel.querySelector("[data-own-subtitle]")?.dataset.ownSubtitle;
    const heading = panel.querySelector(".panel-title");
    let small = heading?.querySelector(":scope > small[data-subtitle]");
    if (subtitle && heading && !small) {
      small = document.createElement("small");
      small.dataset.subtitle = "";
      heading.querySelector(":scope > small")?.setAttribute("hidden", "");
      heading.append(small);
    }
    if (small) {
      small.textContent = subtitle || "";
      small.hidden = !subtitle;
      small.title = subtitle || "";
      const usual = heading.querySelector(":scope > small:not([data-subtitle])");
      if (usual) usual.hidden = Boolean(subtitle);
    }
    // The button that refreshes a table, beside the title, after how long ago it did, with the
    // time on hover. Those of the content before are replaced.
    if (!heading) return;
    heading.querySelectorAll(":scope > .title-hint, :scope > .refreshed, :scope > .title-refresh").forEach((el) => el.remove());
    const holder = panel.querySelector(".panel-body [data-title-tool]");
    const time = holder?.querySelector("time");
    let after = heading.querySelector("h2");
    const hint = panel.querySelector("[data-own-title-hint]")?.dataset.ownTitleHint;
    if (hint) {
      const beside = html("span", "title-hint", hint);
      after.after(beside);
      after = beside;
    }
    if (time) {
      const at = new Date(time.dateTime);
      const refreshed = html("span", "refreshed", `Refreshed ${window.majakka.ago(at)}`);
      refreshed.title = window.majakka.localTime(at);
      after.after(refreshed);
      after = refreshed;
    }
    const button = holder?.querySelector("button");
    if (button) {
      button.className = "title-refresh";
      after.after(button);
    }
  };
  const load = async (panel) => {
    if (isCollapsed(panel)) return; // it loads once it is expanded
    const body = panel.querySelector(".panel-body");
    // The previous content stays, dimmed. Not if that would be every few seconds.
    if (!body.querySelector("[data-reload]")) panel.classList.add("loading");
    const request = (newest.get(panel) ?? 0) + 1;
    newest.set(panel, request);
    const outdated = () => newest.get(panel) !== request;
    try {
      const query = new URLSearchParams({ ...settingsOf(panel), ...viewOf(panel) }).toString();
      const response = await fetch(query ? `${url(panel)}?${query}` : url(panel));
      if (leftTheApp(response)) return;
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const contents = await response.text(); // rendered and escaped by the server
      if (outdated()) return;
      const open = [...body.querySelectorAll("details")].map((d) => d.open);
      const unfolded = [...body.querySelectorAll("[data-clamp]")].map((b) => b.dataset.open);
      const scroll = body.scrollTop;
      const restore = keepInputs(panel, body);
      const segment = body.contains(document.activeElement) && document.activeElement.dataset.segment;
      const choice = body.contains(document.activeElement) && document.activeElement.matches("[data-choose]") && document.activeElement.value;
      const sorted = body.contains(document.activeElement) && document.activeElement.dataset.sort;
      const sortedIn = sorted && document.activeElement.closest("table").dataset.tableId;
      const picked = body.contains(document.activeElement) && document.activeElement.dataset.pick;
      body.innerHTML = contents;
      if (picked) body.querySelector(`[data-pick="${CSS.escape(picked)}"]`)?.focus({ preventScroll: true });
      showTitle(panel);
      window.majakka.arrangeTables(body);
      restore();
      showFields(body);
      if (choice) body.querySelector(`[data-choose][value="${CSS.escape(choice)}"]`)?.focus({ preventScroll: true });
      if (sorted) {
        const again = `table[data-table-id="${CSS.escape(sortedIn)}"] [data-sort="${CSS.escape(sorted)}"]`;
        body.querySelector(again)?.focus({ preventScroll: true });
      }
      showTicks(panel);
      window.majakka.localTimes(body);
      window.majakka.markOpener?.();
      loaded.add(panel);
      if ("fit" in panel.dataset) fit();
      body.querySelectorAll("details").forEach((d, i) => (d.open = open[i] ?? d.open));
      body.querySelectorAll("[data-clamp]").forEach((b, i) => { if (unfolded[i]) b.dataset.open = unfolded[i]; });
      foldLinks(body);
      if (!isCollapsed(panel)) drawCharts(panel); // it can be collapsed while it loads
      showLegendButton(panel);
      showSearchButton(panel);
      if (segment) body.querySelector(`button[data-segment="${CSS.escape(segment)}"]`)?.focus({ preventScroll: true });
      body.scrollTop = scroll;
    } catch {
      if (outdated()) return;
      body.replaceChildren(html("p", "muted", "This panel could not be loaded. Majakka may be restarting."));
    } finally {
      if (!outdated()) {
        panel.classList.remove("loading");
        schedule(panel);
      }
    }
  };
  // A plugin finished what it did in a job: all of its panels here may show something old, also
  // those without the button that started it. Together, if it goes on with the next host.
  const finished = new Map(); // plugin id -> timer
  document.addEventListener("majakka:live", ({ detail }) => {
    if (detail.topic !== "plugin") return;
    clearTimeout(finished.get(detail.id));
    finished.set(detail.id, setTimeout(() => {
      if (editing) return;
      for (const panel of everyPanel()) {
        if (loaded.has(panel) && panel.dataset.panel.split("/")[0] === detail.id) load(panel);
      }
    }, 300));
  });
  const start = (panel) => {
    if ("static" in panel.dataset) return; // drawn with the page
    if (phone.matches && getComputedStyle(panel).display === "none") return;
    observer.observe(panel.querySelector(".panel-body"));
    load(panel);
  };

  // Those of a group in the drawer that is open, once.
  const started = new WeakSet();
  const startIn = (group) => {
    for (const panel of group.querySelectorAll(".panel")) {
      if (panel.closest("details:not([open])")) continue;
      if (started.has(panel)) foldLinks(panel); // links that were not shown have no size
      else {
        started.add(panel);
        start(panel);
      }
    }
  };
  document.addEventListener("majakka:drawer", () => startIn(drawer));

  const press = async (button, extra = {}, files = []) => {
    const panel = button.closest(".panel");
    const params = { ...JSON.parse(button.dataset.params), ...extra };
    const number = button.dataset.selection;
    let question = button.dataset.confirm;
    if (number !== undefined) {
      const keys = [...ticksOf(panel, number)];
      if (!keys.length) return;
      params.selected = keys.join("\n");
      for (const field of button.closest(".table-tools").querySelectorAll("[data-field]")) {
        if (!field.reportValidity()) return;
        params[field.dataset.field] = valueOf(field);
      }
      // Some may be on another page, or not match the search any more: name them.
      const more = keys.length > 20 ? `\nand ${keys.length - 20} more` : "";
      if (question) question += `\n\n${keys.slice(0, 20).join("\n")}${more}`;
    }
    const form = new FormData();
    const usual = button.dataset.backup; // before updates: "yes" or "no"
    const look = { danger: button.classList.contains("danger") };
    if (question && usual) {
      const backup = {
        name: "backup",
        label: "Make a backup first, such as a snapshot",
        help: "Of hosts that a plugin can back up. If it fails, nothing is installed on that host.",
        checked: usual === "yes",
      };
      const answer = await window.majakka.ask(question, [backup], [], look);
      if (answer === null) return;
      const chosen = answer.backup ? "yes" : "no";
      if (chosen !== usual) form.set("backup", chosen);
    } else if (question && (await window.majakka.ask(question, [], [], look)) === null) return;
    form.set("csrf", csrf);
    for (const file of files) form.append("files", file, file.name);
    // The panel may load again meanwhile, so nothing below relies on the button being in it.
    const result = await window.majakka.sendAction(`${url(panel)}/actions/${button.dataset.action}`, form, params, {
      start: () => wait(panel, button),
      stop: () => stopWaiting(panel),
      left: leftTheApp,
      ...look,
    });
    if (!result) return;
    if (result.ok && result.href) {
      if (window.majakka.openDrawer(result.href, button)) return void stopWaiting(panel);
      location.assign(result.href);
      return;
    }
    window.majakka.toast(result.toast);
    stopWaiting(panel);
    if (!result.ok) return;
    ticked.delete(panel);
    for (const field of panel.querySelectorAll("[data-field]")) delete field.dataset.touched;
    for (const chosen of panel.querySelectorAll("[data-files]")) chosen.value = "";
    if (result.view) views.set(panel, { ...result.view });
    else for (const name of Object.keys(viewOf(panel))) if (name.startsWith("pick.")) delete viewOf(panel)[name];
    load(panel);
  };
  listen("click", (e) => {
    if (editing) return;
    const panel = e.target.closest(".panel");
    let button = e.target.closest("button");
    // Cell.filter: the whole row chooses it, except for what else is in there, if it is the only
    // one in the row. Not while someone selects text.
    if (!e.target.closest("a, button, input, label") && !String(window.getSelection())) {
      const filters = e.target.closest("tbody tr")?.querySelectorAll("[data-choose]") ?? [];
      button = filters.length === 1 ? filters[0] : null;
    }
    if (!panel || !button) return;
    if (button.matches("button.star[data-favorite]")) {
      const on = button.getAttribute("aria-pressed") !== "true";
      window.majakka.showFavorite(button, on);
      const table = button.closest("table").dataset.tableId;
      window.majakka.saveFavorite(table, button.dataset.favorite, on).then((saved) => saved && load(panel));
    } else if (button.dataset.action && button.type !== "submit") press(button);
    else if (button.dataset.choose) setView(panel, button.dataset.choose, button.value, 0);
    else if (button.dataset.page) {
      viewOf(panel)[button.dataset.page] = button.value;
      load(panel);
    } else if ("sort" in button.dataset) {
      const id = button.closest("table").dataset.tableId;
      const down = button.closest("th").getAttribute("aria-sort") === "ascending";
      const sort = (down ? "-" : "+") + button.dataset.sort;
      window.majakka.saveSort(id, sort);
      setView(panel, `sort.${id.split("/").at(-1)}`, sort, 0);
    } else if ("clear" in button.dataset) {
      const number = button.closest("[data-table]").dataset.table;
      ticksOf(panel, number).clear();
      showTicks(panel);
      if (viewOf(panel)[`pick.${number}`]) setView(panel, `pick.${number}`, "", 0);
    } else if ("pick" in button.dataset) {
      // Only its rows, all selected, or back to all rows.
      const number = button.closest("[data-table]").dataset.table;
      const on = button.getAttribute("aria-pressed") !== "true";
      const keys = ticksOf(panel, number);
      keys.clear();
      if (on) for (const key of JSON.parse(button.dataset.keys)) keys.add(key);
      showTicks(panel);
      setView(panel, `pick.${number}`, on ? button.dataset.pick : "", 0);
    }
  });
  // "Reset to default" in the menu of the columns.
  window.addEventListener("majakka:unsorted", ({ detail: id }) => {
    for (const panel of everyPanel()) {
      if (!panel.querySelector(`table[data-table-id="${CSS.escape(id)}"]`)) continue;
      delete viewOf(panel)[`sort.${id.split("/").at(-1)}`];
      load(panel);
    }
  });
  listen("submit", (e) => {
    e.preventDefault();
    // The button that was pressed, of those of a form (Form.more); Enter, the first.
    const button = e.submitter?.dataset.action ? e.submitter : e.target.querySelector("[data-action]");
    if (editing || !button || button.disabled) return;
    const fields = [...e.target.querySelectorAll("[data-field]:enabled")].filter(counts);
    const files = [...(e.target.querySelector("[data-files]:enabled")?.files ?? [])];
    press(button, Object.fromEntries(fields.map((f) => [f.dataset.field, valueOf(f)])), files);
  });

  // Enter in a field next to the buttons for the selected rows presses the first of them.
  listen("keydown", (e) => {
    if (e.key !== "Enter" || editing || !e.target.matches(".table-tools [data-field]")) return;
    e.target.closest(".table-tools").querySelector("[data-selection]").click();
  });

  const filter = (el, wait) => {
    const panel = el.closest(".panel");
    if (viewOf(panel)[el.dataset.filter] !== valueOf(el)) setView(panel, el.dataset.filter, valueOf(el), wait);
  };
  listen("input", (e) => {
    if (e.target.dataset.filter) filter(e.target, 300);
    else if (e.target.dataset.field) e.target.dataset.touched = "1";
  });
  grid.addEventListener("change", async (e) => {
    // InputField.from_file: the file only fills in the field above it, and is not uploaded.
    const { fill } = e.target.dataset;
    if (!fill) return;
    const [file] = e.target.files;
    const field = e.target.form?.querySelector(`[data-field="${CSS.escape(fill)}"]`);
    e.target.value = "";
    if (!file || !field) return;
    const text = file.size > field.maxLength ? null : await file.text();
    if (text === null || text.includes("\0") || text.includes("\ufffd")) {
      window.majakka.toast({ message: `${file.name} is too large, or is not a text file.`, level: "error" });
      return;
    }
    field.value = text;
    field.dataset.touched = "1";
  });
  grid.addEventListener("change", (e) => {
    // A form that is sent as soon as one of its fields changes (Form.instant).
    if (e.target.dataset.field && e.target.form?.hasAttribute("data-instant")) {
      e.target.form.requestSubmit();
      return;
    }
    const el = e.target;
    const table = el.closest("[data-table]");
    if (el.dataset.filter) filter(el, 0);
    if (el.matches("form.panel-fields :is(select, [type=radio])")) {
      showFields(el.closest(".panel-body"));
      fit();
    }
    if (!table || !("key" in el.dataset || "selectAll" in el.dataset)) return;
    const panel = el.closest(".panel");
    const keys = ticksOf(panel, table.dataset.table);
    const boxes = "key" in el.dataset ? [el] : table.querySelectorAll("[data-key]");
    for (const box of boxes) el.checked ? keys.add(box.dataset.key) : keys.delete(box.dataset.key);
    showTicks(panel);
    // What to do with the selected rows is in the row above the table: show it if it is hidden.
    // It stays until the page loads again or its button hides it, but is not saved as a choice.
    if (el.checked && "hideTools" in panel.dataset) {
      delete panel.dataset.hideTools;
      panel.dataset.toolsShownFor = "selection";
      showSearchButton(panel);
      fit();
    }
  });

  // ---------------------------------------------------------------- resize
  const scrollAtEdge = ({ clientY, movementY }) => {
    if (clientY < 50 && movementY < 0) window.scrollBy(0, -14);
    else if (clientY > window.innerHeight - 50 && movementY > 0) window.scrollBy(0, 14);
  };
  // While a panel is resized, the page only scrolls if the pointer is held at the very edge of the window, slowly and
  // at the same speed on every screen. The panel grows with it, so faster would run away. `scrolled` is called after.
  const EDGE = 6; // pixels
  const SCROLL_SPEED = 240; // pixels per second
  const edgeScroll = (scrolled) => {
    let [y, way, frame, before, rest] = [0, 0, 0, 0, 0];
    const wanted = () => (way > 0 && y >= window.innerHeight - EDGE) || (way < 0 && y <= EDGE);
    const tick = (now) => {
      frame = 0;
      if (!wanted()) return;
      rest += (SCROLL_SPEED * clamp(now - before, 0, 50)) / 1000; // not a leap after a slow frame
      before = now;
      const whole = Math.floor(rest);
      rest -= whole;
      if (whole) {
        window.scrollBy({ top: way * whole, behavior: "instant" });
        scrolled();
      }
      frame = requestAnimationFrame(tick);
    };
    return {
      // Turning back stops it at once.
      at: (m) => {
        way = Math.sign(m.clientY - y) || way;
        y = m.clientY;
        if (frame || !wanted()) return;
        [before, rest] = [performance.now(), 0];
        frame = requestAnimationFrame(tick);
      },
      from: (e) => { y = e.clientY; },
      stop: () => cancelAnimationFrame(frame),
    };
  };
  // Follow the pointer until it is released.
  const follow = (e, panel, className, move, done = () => {}) => {
    e.preventDefault();
    panel.classList.add(className);
    const end = () => {
      panel.classList.remove(className);
      done();
      document.removeEventListener("pointermove", move);
      document.removeEventListener("pointerup", end);
      document.removeEventListener("pointercancel", end);
    };
    document.addEventListener("pointermove", move);
    document.addEventListener("pointerup", end);
    document.addEventListener("pointercancel", end);
  };
  // While customizing, sizes and places are part of a layout that is not saved yet.
  // The button that puts the names of a panel's rings in a legend or on the rings. Of this place
  // only. While customizing, it is part of the layout that is not saved yet.
  const showLegendButton = (panel) => {
    const button = panel.querySelector(".panel-legend");
    if (!button) return;
    const on = panel.dataset.legend === "on_ring";
    button.hidden = !panel.querySelector(".panel-body .ring");
    button.title = on ? "Show names in a legend" : "Show names on the ring";
    button.setAttribute("aria-label", button.title);
  };
  grid.addEventListener("click", (e) => {
    const panel = e.target.closest(".panel-legend")?.closest(".panel");
    if (!panel) return;
    if (panel.dataset.legend === "on_ring") delete panel.dataset.legend;
    else panel.dataset.legend = "on_ring";
    drawCharts(panel);
    showLegendButton(panel);
    if (editing) return;
    const legend = panel.dataset.legend ?? "beside";
    send("/dashboard/look", { place: placed.indexOf(panel), panel: panel.dataset.panel, legend }, "names of the ring");
  });
  // The button that shows or hides the row above a panel's tables: search, filters and buttons.
  // Of this place only, as the one above.
  const showSearchButton = (panel) => {
    const button = panel.querySelector(".panel-search");
    if (!button) return;
    const hidden = "hideTools" in panel.dataset;
    button.hidden = !panel.querySelector(".panel-body .table-tools");
    button.title = hidden ? "Show the search bar" : "Hide the search bar";
    button.setAttribute("aria-label", button.title);
    button.setAttribute("aria-pressed", String(!hidden));
  };
  grid.addEventListener("click", (e) => {
    const panel = e.target.closest(".panel-search")?.closest(".panel");
    if (!panel) return;
    delete panel.dataset.toolsShownFor; // from now on it is the user's choice
    if ("hideTools" in panel.dataset) delete panel.dataset.hideTools;
    else panel.dataset.hideTools = "";
    showSearchButton(panel);
    fit(); // a panel that fits its content changes height
    if (editing) return;
    const hide = String("hideTools" in panel.dataset);
    send("/dashboard/look", { place: placed.indexOf(panel), panel: panel.dataset.panel, hide_tools: hide }, "search bar");
  });
  // The button that collapses a panel to its title bar, or a double-click on the title. Of this place only, as those above.
  const toggleCollapsed = (panel) => {
    const collapse = !("collapsed" in panel.dataset);
    if (collapse) panel.dataset.collapsed = "";
    else delete panel.dataset.collapsed;
    const button = panel.querySelector(".panel-collapse");
    const what = collapse ? "Expand" : "Collapse";
    button.title = `${what}, or double-click the title`;
    button.setAttribute("aria-label", `${what} this panel`);
    button.setAttribute("aria-expanded", String(!collapse));
    fit();
    if (!collapse) start(panel); // what it shows may be old
    if (editing) return;
    send("/dashboard/look", { place: placed.indexOf(panel), panel: panel.dataset.panel, collapsed: String(collapse) }, "collapsed panel");
  };
  // Its title, if that can be double-clicked: not on a phone, nor in a panel that cannot be changed.
  const foldingTitle = (e) => {
    const title = !phone.matches && !e.target.closest("button") && e.target.closest(".panel-title");
    return title && title.closest(".panel").querySelector(".panel-collapse") ? title : null;
  };
  grid.addEventListener("click", (e) => {
    const panel = e.target.closest(".panel-collapse")?.closest(".panel");
    if (panel) toggleCollapsed(panel);
  });
  grid.addEventListener("mousedown", (e) => {
    if (e.detail > 1 && foldingTitle(e)) e.preventDefault(); // it selects no text
  });
  grid.addEventListener("dblclick", (e) => {
    const title = foldingTitle(e);
    if (title) toggleCollapsed(title.closest(".panel"));
  });
  // On the dashboard, a title is a link too: it waits a moment for a second click. Not for the keyboard (detail 0), or
  // for a click that opens a new tab.
  const DOUBLE_CLICK = 300; // milliseconds
  let following = 0;
  grid.addEventListener("click", (e) => {
    const link = foldingTitle(e) && e.target.closest("a");
    if (!link || !e.detail || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
    e.preventDefault();
    clearTimeout(following);
    if (e.detail === 1) following = setTimeout(() => location.assign(link.href), DOUBLE_CLICK);
  });
  const startsRow = (panel) => "newRow" in panel.dataset; // also if it would fit on the row before
  const setStartsRow = (panel, on) => {
    if (on) panel.dataset.newRow = "";
    else delete panel.dataset.newRow;
  };
  const newRows = () => JSON.stringify(panels().flatMap((p, i) => (startsRow(p) ? [i] : [])));
  let placed = panels(); // in the order that the server knows
  let placedRows = newRows();
  let sending = Promise.resolve(); // one after the other: a place depends on what came before
  const send = (address, values, what) => {
    const form = new FormData();
    form.set("csrf", csrf);
    form.set("page", layoutForm.elements.page.value);
    for (const [name, value] of Object.entries(values)) form.set(name, value);
    sending = sending.then(async () => {
      try {
        const response = await fetch(address, { method: "POST", body: form, keepalive: true });
        if (leftTheApp(response)) return;
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
      } catch {
        window.majakka.toast({ message: `The ${what} could not be saved. Reload the page and try again.`, level: "error" });
      }
    });
  };
  const waiting = new Map(); // a panel, or the grid for the order -> [timer, what to do]
  const later = (key, action, wait) => {
    clearTimeout(waiting.get(key)?.[0]);
    const run = () => {
      waiting.delete(key);
      action();
    };
    waiting.set(key, [setTimeout(run, wait), run]);
  };
  const saveNow = () => {
    for (const [timer, run] of [...waiting.values()]) {
      clearTimeout(timer);
      run();
    }
  };
  const saveSize = (panel, wait = 0) => {
    if (editing) return;
    later(panel, () => {
      const size = { width: panel.dataset.width, height: panel.dataset.height, chosen: "chosen" in panel.dataset };
      // The same panel can be there twice.
      send("/dashboard/size", { place: placed.indexOf(panel), panel: panel.dataset.panel, ...size }, "size of the panel");
    }, wait);
  };
  const saveOrder = (wait = 0) => {
    if (editing) return;
    later(grid, () => {
      const now = panels();
      const rows = newRows();
      if (rows === placedRows && now.every((p, i) => p === placed[i])) return;
      const order = {
        places: JSON.stringify(now.map((p) => placed.indexOf(p))),
        panels: JSON.stringify(now.map((p) => p.dataset.panel)),
        new_rows: rows,
      };
      placed = now;
      placedRows = rows;
      send("/dashboard/order", order, "order of the panels");
    }, wait);
  };
  // A panel that fits its content becomes one with the size that the user chose, from the size it
  // has now. Its usual size can be chosen too.
  const startAtDrawn = (panel) => {
    if (!("fit" in panel.dataset) || "chosen" in panel.dataset) return;
    panel.dataset.width = Number(panel.style.getPropertyValue("--w")) / TRACKS;
    panel.dataset.height = Number(panel.style.getPropertyValue("--h")) / TRACKS;
    panel.dataset.chosen = "";
  };
  grid.addEventListener("pointerdown", (e) => {
    const panel = e.target.closest(".panel-resize")?.closest(".panel");
    if (!panel || e.button !== 0) return;
    const { gap, row, column } = metrics();
    const [x, y] = [e.clientX + window.scrollX, e.clientY + window.scrollY];
    const box = panel.getBoundingClientRect();
    const before = sizeOf(panel);
    const chosen = "chosen" in panel.dataset;
    startAtDrawn(panel); // so that it does not jump
    let moved = null; // the last move of the pointer
    const snap = (pixels, track) => Math.round((pixels + gap) / (track * STEP)) * STEP / TRACKS;
    const draw = () => {
      // The page does not get shorter until the end: at its bottom, that would scroll it, and so shrink the panel more.
      grid.style.minHeight = `${grid.offsetHeight}px`;
      const w = box.width + moved.clientX + window.scrollX - x;
      const h = box.height + moved.clientY + window.scrollY - y;
      resize(panel, snap(w, column), snap(h, row));
    };
    const edge = edgeScroll(draw);
    edge.from(e);
    follow(e, panel, "resizing", (m) => {
      moved = m;
      draw();
      edge.at(m);
    }, () => {
      edge.stop();
      grid.style.minHeight = "";
      if (!moved && !chosen) { // a click: it stays as it was
        [panel.dataset.width, panel.dataset.height] = before.split(" ");
        delete panel.dataset.chosen;
      }
      fit();
      if (sizeOf(panel) !== before || chosen !== ("chosen" in panel.dataset)) saveSize(panel);
    });
  });
  const arrow = (e) => ({
    ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1],
  })[e.key];
  grid.addEventListener("keydown", (e) => {
    const step = arrow(e);
    if (!step || !e.target.matches(".panel-resize")) return;
    const panel = e.target.closest(".panel");
    startAtDrawn(panel);
    const now = (name) => Number(panel.style.getPropertyValue(name));
    resize(panel, nextStep(now("--w"), step[0]) / TRACKS, nextStep(now("--h"), step[1]) / TRACKS);
    saveSize(panel, 400);
    e.preventDefault();
  });

  grid.addEventListener("dblclick", (e) => {
    const panel = e.target.closest(".panel-resize")?.closest(".panel");
    if (!panel) return;
    [panel.dataset.width, panel.dataset.height] = panel.dataset.usual.split(" ");
    delete panel.dataset.chosen;
    fit();
    saveSize(panel);
  });

  // ---------------------------------------------------------------- move
  // Move `panel` to where `other` is. The panels in between are the ones that
  // change place in the page, so the one being dragged keeps its pointer events.
  const moveTo = (panel, other) => {
    const all = panels();
    const [from, to] = [all.indexOf(panel), all.indexOf(other)];
    const bodies = all.map((p) => p.querySelector(".panel-body"));
    const scrolled = bodies.map((b) => [b.scrollTop, b.scrollLeft]); // lost when a panel moves
    if (from < to) panel.before(...all.slice(from + 1, to + 1));
    else if (from > to) panel.after(...all.slice(to, from));
    bodies.forEach((b, i) => ([b.scrollTop, b.scrollLeft] = scrolled[i]));
  };
  // What a move of the pointer does to the panel being dragged. Over another panel, it takes the
  // place of that one, also as the start of a row. Over empty space it goes there: below a row,
  // or between two, it starts a new one.
  const dragging = (panel) => {
    const others = panels().filter((p) => p !== panel);
    const stacked = getComputedStyle(grid).gridTemplateColumns.split(" ").length === 1; // a narrow screen
    const atLeft = (p) => p.getBoundingClientRect().left - grid.getBoundingClientRect().left < 2;
    const starts = new Map(others.map((p) => [p, startsRow(p)]));
    const next = panels()[panels().indexOf(panel) + 1];
    // If it leaves the row that it started, the rest of that row stays where it is.
    if (startsRow(panel) && next && next.offsetTop === panel.offsetTop) starts.set(next, true);
    const put = (index, first, other, otherFirst) => {
      if (!stacked) {
        for (const p of others) setStartsRow(p, p === other ? otherFirst : starts.get(p));
        setStartsRow(panel, first);
      }
      const now = panels()[index];
      if (now !== panel) moveTo(panel, now);
    };
    let last = null; // don't swap back and forth with a panel still under the pointer
    return (m) => {
      scrollAtEdge(m);
      const [x, y] = [m.clientX, m.clientY];
      const over = document.elementFromPoint(x, y)?.closest(".panel") ?? null;
      if (over === last && over) return;
      last = over === panel ? null : over;
      if (over === panel) return;
      if (over) {
        const index = others.indexOf(over);
        if (index < 0) return;
        const forward = panels().indexOf(panel) <= index;
        const first = !forward && index > 0 && atLeft(over);
        if (first) put(index, true, over, false);
        else put(forward ? index + 1 : index, false);
        return;
      }
      const area = grid.getBoundingClientRect();
      if (x < area.left || x > area.right || y < area.top) return;
      const boxes = others.map((p) => p.getBoundingClientRect());
      const beside = boxes.some((b) => b.top <= y && b.bottom >= y && b.right <= x);
      const index = boxes.findLastIndex((b) => b.top <= y && !(beside && b.bottom >= y && b.left > x)) + 1;
      const first = !beside && index > 0;
      const after = others[index];
      if (first && after && atLeft(after)) put(index, true, after, true); // between two rows
      else put(index, first);
    };
  };
  grid.addEventListener("pointerdown", (e) => {
    const panel = e.target.closest(".panel");
    if (!panel || e.button !== 0) return;
    // While customizing, the whole title moves the panel.
    const title = editing && e.target.closest(".panel-head") && !e.target.closest("button, a");
    if (e.target.closest(".panel-move") || title) {
      follow(e, panel, "dragging", dragging(panel), () => saveOrder());
    }
  });
  grid.addEventListener("keydown", (e) => {
    const step = arrow(e);
    if (!e.target.matches(".panel-move")) return;
    const panel = e.target.closest(".panel");
    if (e.key === "Enter" && !e.repeat) {
      setStartsRow(panel, !startsRow(panel));
      saveOrder(400);
      e.preventDefault();
    }
    if (!step) return;
    const all = panels();
    const other = all[all.indexOf(panel) + step[0] + step[1]];
    if (other) {
      moveTo(panel, other);
      saveOrder(400);
    }
    e.preventDefault();
  });

  // ---------------------------------------------------------------- add to the dashboard
  // With several dashboards, a menu asks to which one.
  const dashboards = JSON.parse(grid.dataset.dashboards ?? "[]");
  const addMenu = html("div", "item-menu");
  addMenu.popover = "auto";
  addMenu.setAttribute("role", "menu");
  addMenu.setAttribute("aria-label", "Add to dashboard");
  if (dashboards.length) document.body.append(addMenu);
  addMenu.addEventListener("keydown", (e) => {
    const step = { ArrowDown: 1, ArrowUp: -1 }[e.key];
    if (!step) return;
    e.preventDefault();
    const all = [...addMenu.children];
    all[(all.indexOf(document.activeElement) + step + all.length) % all.length].focus();
  });
  grid.addEventListener("click", (e) => {
    const button = e.target.closest(".panel-add");
    if (!button) return;
    if (!dashboards.length) return void addPanel(button);
    addMenu.replaceChildren(...dashboards.map(({ page, name }) => {
      const item = html("button", "", name);
      item.type = "button";
      item.setAttribute("role", "menuitem");
      item.addEventListener("click", () => {
        addMenu.hidePopover();
        addPanel(button, page);
      });
      return item;
    }));
    addMenu.showPopover();
    const [at, size] = [button.getBoundingClientRect(), addMenu.getBoundingClientRect()];
    addMenu.style.left = `${Math.max(8, at.right - size.width)}px`;
    addMenu.style.top = `${at.bottom + size.height + 8 > window.innerHeight ? Math.max(8, at.top - size.height - 4) : at.bottom + 4}px`;
    addMenu.firstElementChild.focus();
  });
  const addPanel = async (button, page) => {
    button.disabled = true; // not twice
    button.ariaBusy = "true";
    const form = new FormData();
    form.set("csrf", csrf);
    form.set("panel", button.closest(".panel").dataset.panel);
    if (page) form.set("to", page);
    let result = { ok: false, message: "The panel could not be added. Reload the page and try again." };
    try {
      const response = await fetch("/dashboard/add", { method: "POST", body: form });
      if (leftTheApp(response)) return;
      if (response.ok || response.status === 409) result = await response.json();
    } catch {
      // keep the result above
    }
    button.ariaBusy = null;
    window.majakka.toast({ message: result.message, level: result.ok ? "success" : "error" });
    if (result.ok && result.everywhere && !("multiple" in button.dataset)) {
      button.title = "On your dashboard";
      button.setAttribute("aria-label", button.title);
    } else button.disabled = false;
  };

  // ---------------------------------------------------------------- widgets
  // Numbers in the title bar: each loads its own, and again every WidgetSpec.refresh_seconds.
  const strip = document.getElementById("widgets");
  const widgetTimers = new Map();
  const loadWidget = async (widget) => {
    clearTimeout(widgetTimers.get(widget));
    if (!widget.isConnected || "static" in widget.dataset) return; // a link widget: drawn with the page
    if (!document.hidden && !phone.matches) {
      const value = widget.querySelector(".widget-value");
      const title = widget.querySelector(".widget-title");
      try {
        // Where it is: the job widgets of core count the jobs of the time the user chose on the
        // Jobs page, and on the pages of plugins, of that plugin.
        // And what follows "?" in the address of the page, for a widget about it (WidgetSpec.page).
        const params = new URLSearchParams(strip?.dataset.query || "");
        if (strip?.dataset.page) params.set("page", strip.dataset.page);
        const query = params.size ? `?${params}` : "";
        const response = await fetch(`/dashboard/widgets/${widget.dataset.widget}${query}`);
        if (response.redirected) return; // signed out
        const got = await response.json();
        widget.classList.toggle("failed", !response.ok);
        if (response.ok) {
          value.textContent = got.total == null
            ? number.format(got.value)
            : `${number.format(got.value)} of ${number.format(got.total)}`;
          if (got.unit) {
            const unit = document.createElement("small");
            unit.className = "widget-unit";
            unit.textContent = got.unit;
            value.append(unit);
          }
          value.removeAttribute("title");
          if (got.href) title.href = got.href;
          else title.removeAttribute("href");
        } else {
          value.textContent = "?";
          value.title = `This number could not be read: ${got.error ?? response.status}`;
        }
      } catch {
        // Majakka may be restarting: next time.
      }
    }
    widgetTimers.set(widget, setTimeout(loadWidget, Number(widget.dataset.refresh) * 1000, widget));
  };
  const widgets = () => [...(strip?.querySelectorAll(".widget") ?? [])];
  widgets().forEach(loadWidget);
  // Another time on the Jobs page: the job widgets count its jobs.
  document.addEventListener("majakka:range", () => widgets().forEach(loadWidget));
  // Back from another tab: what was skipped meanwhile.
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) widgets().forEach(loadWidget);
  });
  phone.addEventListener("change", () => {
    panels().filter((p) => !loaded.has(p)).forEach(start);
    widgets().forEach(loadWidget);
  });

  if (!layoutForm) {
    watchSizes();
    fit();
    panels().forEach(start);
    return;
  }

  // ---------------------------------------------------------------- customize
  const picks = [...document.querySelectorAll("[data-add]")];
  const onGrid = (key) => panels().find((p) => p.dataset.panel === key);
  const sync = () => {
    for (const b of picks) b.disabled = !("multiple" in b.dataset) && Boolean(onGrid(b.dataset.add));
    document.getElementById("no-panels").hidden = panels().length > 0;
  };
  // Each word must be in the title, the name of the plugin or the description.
  const search = document.getElementById("panel-search");
  const words = new Map(
    picks.map((b) => [b, [...b.querySelectorAll("strong, small, .help")].map((e) => e.textContent).join(" ").toLowerCase()]),
  );
  // The buttons next to it show only the panels of the plugins that are on, or all if none is.
  const sources = [...document.querySelectorAll(".picker-sources [data-source]")];
  const filterPicks = () => {
    const wanted = search.value.toLowerCase().split(/\s+/);
    const chosen = new Set(sources.filter((s) => s.getAttribute("aria-pressed") === "true").map((s) => s.dataset.source));
    for (const b of picks) {
      b.hidden = !wanted.every((w) => words.get(b).includes(w)) || (chosen.size > 0 && !chosen.has(b.dataset.source));
    }
    document.getElementById("no-picks").hidden = picks.some((b) => !b.hidden);
    // The widgets too, by their title, plugin and description.
    const widgetPicks = [...document.querySelectorAll("[data-add-widget]")];
    for (const b of widgetPicks) {
      const text = b.dataset.words.toLowerCase();
      b.hidden = !wanted.every((w) => text.includes(w)) || (chosen.size > 0 && !chosen.has(b.dataset.source));
    }
    document.getElementById("no-widget-picks").hidden = !widgetPicks.length || widgetPicks.some((b) => !b.hidden);
  };
  search.addEventListener("input", filterPicks);
  for (const s of sources) {
    s.addEventListener("click", () => {
      s.setAttribute("aria-pressed", s.getAttribute("aria-pressed") === "true" ? "false" : "true");
      filterPicks();
    });
  }
  // Widgets: add them from the list, remove them with their x, and drag them, or move them with
  // the arrow keys, to change the order. Saved with the panels.
  const widgetPicks = [...document.querySelectorAll("[data-add-widget]")];
  const LINK = "_core/link"; // the link widget: as often as the user likes, see LINK_WIDGET
  const syncWidgets = () => {
    const there = new Set(widgets().map((w) => w.dataset.widget));
    for (const b of widgetPicks) {
      b.disabled = b.dataset.addWidget !== LINK && there.has(b.dataset.addWidget);
      b.title = b.disabled ? b.dataset.addedTitle : b.dataset.addTitle;
    }
  };
  const newWidget = (key) => {
    const template = [...document.querySelectorAll("[data-widget-template]")]
      .find((t) => t.dataset.widgetTemplate === key);
    const widget = template.content.firstElementChild.cloneNode(true);
    widget.tabIndex = 0;
    return widget;
  };
  // What a link widget shows: an icon, a text, or both, that go to an address. Asked for in a
  // dialog when it is added, and with its pencil while customizing; saved with the layout.
  const linkDialog = document.getElementById("link-widget");
  let linkFor = null; // the widget the dialog is about, or null for a new one
  const showLink = (widget, link) => {
    widget.dataset.link = JSON.stringify(link);
    const value = widget.querySelector(".widget-value");
    value.href = link.url;
    value.target = "_blank";
    value.rel = "noopener noreferrer";
    const preview = linkDialog.querySelector(".icon-preview").cloneNode(true).childNodes;
    const text = link.text.trim() ? [html("span", "", link.text)] : [];
    value.replaceChildren(...[...preview].filter((n) => n.nodeType === 1), ...text);
    const name = link.text.trim() || link.url;
    widget.title = name;
    if (text.length) value.removeAttribute("aria-label");
    else value.setAttribute("aria-label", name);
  };
  const editLink = (widget) => {
    linkFor = widget;
    const link = widget ? JSON.parse(widget.dataset.link || "{}") : {};
    const form = linkDialog.querySelector("form");
    for (const name of ["icon", "text", "url"]) form.elements[name].value = link[name] ?? "";
    form.elements.icon.dispatchEvent(new Event("icon:show", { bubbles: true })); // its preview, see icons.js
    form.querySelector(".error-text").hidden = true;
    linkDialog.showModal();
    form.elements[link.url ? "text" : "icon"].focus();
  };
  linkDialog?.addEventListener("click", (e) => {
    if (e.target.closest("[data-close]")) linkDialog.close();
  });
  linkDialog?.querySelector("form").addEventListener("submit", (e) => {
    const form = e.target;
    const link = Object.fromEntries(["icon", "text", "url"].map((n) => [n, form.elements[n].value.trim()]));
    const error = form.querySelector(".error-text");
    // Checked again when the page is saved: this only catches what is missing.
    const missing = !link.url ? "Enter a link." : !link.icon && !link.text ? "Enter an icon, a text, or both." : "";
    if (missing) {
      e.preventDefault();
      error.textContent = missing;
      error.hidden = false;
      return;
    }
    const widget = linkFor ?? newWidget(LINK);
    showLink(widget, link);
    if (!linkFor) strip.append(widget);
    syncWidgets();
  });
  for (const b of widgetPicks) {
    b.addEventListener("click", () => {
      if (b.dataset.addWidget === LINK) {
        editLink(null);
        return;
      }
      const widget = newWidget(b.dataset.addWidget);
      strip.append(widget);
      loadWidget(widget);
      syncWidgets();
    });
  }
  strip?.addEventListener("click", (e) => {
    if (!editing) return;
    e.preventDefault(); // the title is a link, but not now
    const edit = e.target.closest(".widget-edit");
    if (edit) {
      editLink(edit.closest(".widget"));
      return;
    }
    const remove = e.target.closest(".widget-remove");
    if (!remove) return;
    const widget = remove.closest(".widget");
    clearTimeout(widgetTimers.get(widget));
    widget.remove();
    syncWidgets();
  });
  strip?.addEventListener("pointerdown", (e) => {
    const widget = e.target.closest(".widget");
    if (!editing || !widget || e.button !== 0 || e.target.closest(".widget-remove, .widget-edit")) return;
    e.preventDefault();
    widget.focus();
    widget.classList.add("dragging");
    const move = (m) => {
      const next = widgets().find((other) => {
        const box = other.getBoundingClientRect();
        return other !== widget && m.clientX < box.left + box.width / 2;
      });
      if (next ? next.previousElementSibling === widget : strip.lastElementChild === widget) return;
      if (next) next.before(widget);
      else strip.append(widget);
    };
    const end = () => {
      widget.classList.remove("dragging");
      document.removeEventListener("pointermove", move);
      document.removeEventListener("pointerup", end);
      document.removeEventListener("pointercancel", end);
    };
    document.addEventListener("pointermove", move);
    document.addEventListener("pointerup", end);
    document.addEventListener("pointercancel", end);
  });
  strip?.addEventListener("keydown", (e) => {
    const widget = e.target.closest(".widget");
    if (!editing || !widget || e.target !== widget) return;
    if (e.key === "Delete" || e.key === "Backspace") {
      e.preventDefault();
      widget.querySelector(".widget-remove").click();
      return;
    }
    const step = { ArrowLeft: -1, ArrowRight: 1 }[e.key];
    if (!step) return;
    e.preventDefault();
    const other = step < 0 ? widget.previousElementSibling : widget.nextElementSibling;
    if (other) step < 0 ? other.before(widget) : other.after(widget);
    widget.focus();
  });

  const startEditing = () => {
    saveNow();
    editing = true;
    strip?.classList.add("editing");
    for (const w of widgets()) w.tabIndex = 0;
    syncWidgets();
    widgetPicks.forEach(loadWidget); // they show their numbers, as they would be
    grid.classList.add("editing");
    document.getElementById("customize").hidden = true;
    document.getElementById("edit-actions").hidden = false;
    document.getElementById("picker").hidden = false;
  };
  document.getElementById("customize").addEventListener("click", startEditing);

  // Title and settings. They are part of the layout: nothing is saved before that is.
  const configure = (panel) => {
    const dialog = panel.querySelector("dialog");
    const settings = settingsOf(panel);
    dialog.querySelector("[data-own-title]").value = panel.dataset.title;
    for (const field of dialog.querySelectorAll("[data-setting]")) {
      const value = settings[field.dataset.setting];
      if (value === undefined) continue; // still the default, as drawn
      if (field.type === "checkbox") field.checked = value === "true";
      else field.value = value;
    }
    dialog.showModal();
  };
  grid.addEventListener("submit", (e) => {
    const dialog = e.target.closest("dialog");
    if (!dialog) return;
    const panel = dialog.closest(".panel");
    const fields = [...dialog.querySelectorAll("[data-setting]")];
    const chosen = Object.fromEntries(fields.map((f) => [f.dataset.setting, valueOf(f)]));
    panel.dataset.settings = JSON.stringify({ ...settingsOf(panel), ...chosen }); // the host stays
    const title = dialog.querySelector("[data-own-title]");
    panel.dataset.title = title.value.trim();
    const shown = panel.dataset.title || title.placeholder;
    panel.querySelector("h2").textContent = shown;
    panel.setAttribute("aria-label", shown);
    dialog.close();
    load(panel);
  });

  for (const b of picks) {
    b.addEventListener("click", () => {
      const template = [...document.querySelectorAll("[data-template]")]
        .find((t) => t.dataset.template === b.dataset.add);
      const panel = template.content.firstElementChild.cloneNode(true);
      grid.append(panel);
      fit();
      sync();
      start(panel);
      panel.scrollIntoView({ block: "nearest" });
      if ("multiple" in b.dataset && panel.querySelector("dialog")) configure(panel);
    });
  }
  layoutForm.addEventListener("submit", () => {
    // A link widget with what it shows, the others by their key.
    const entry = (w) => (w.dataset.link ? { key: w.dataset.widget, ...JSON.parse(w.dataset.link) } : w.dataset.widget);
    if (strip) layoutForm.elements.widgets.value = JSON.stringify(widgets().map(entry));
    layoutForm.elements.layout.value = JSON.stringify(panels().map((p) => ({
      panel: p.dataset.panel,
      width: Number(p.dataset.width),
      height: Number(p.dataset.height),
      chosen: "chosen" in p.dataset,
      new_row: startsRow(p),
      title: p.dataset.title,
      settings: settingsOf(p),
      legend: p.dataset.legend ?? "beside",
      hide_tools: "hideTools" in p.dataset || "toolsShownFor" in p.dataset,
      collapsed: "collapsed" in p.dataset,
      id: p.dataset.id ?? "",
    })));
  });
  document.getElementById("reset-form").addEventListener("submit", (e) => {
    const links = grid.querySelector(".links") ? " This deletes the links in your Links panels." : "";
    if (!window.confirm(`Go back to the default panels?${links}`)) e.preventDefault();
  });

  grid.addEventListener("click", (e) => {
    const edit = e.target.closest(".panel-edit");
    if (edit && editing) {
      // Save first: the panel may be new, and the other changes would be lost.
      e.preventDefault();
      layoutForm.elements.edit.value = panels().indexOf(edit.closest(".panel"));
      layoutForm.requestSubmit();
    }
    if (e.target.closest(".panel-settings")) configure(e.target.closest(".panel"));
    if (e.target.closest("[data-close]")) e.target.closest("dialog").close();
    const button = e.target.closest(".panel-remove");
    if (!button) return;
    const panel = button.closest(".panel");
    observer.unobserve(panel.querySelector(".panel-body"));
    clearTimeout(timers.get(panel));
    panel.remove();
    sync();
  });
  watchSizes();
  fit();
  sync();
  panels().forEach(start);
})();
