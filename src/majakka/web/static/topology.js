// The Topology page. At first, what has many connections among each other is together, see
// topology-groups.js. In columns: hosts with what runs on them to the right, and their network
// interfaces to the left. Names come from hosts and plugins: they are always set as text, never as HTML.
(() => {
  const box = document.querySelector(".topology");
  if (!box) return;
  const view = box.querySelector(".topology-view");
  const canvas = box.querySelector(".topology-canvas");
  const svg = canvas.querySelector("svg");
  const empty = box.querySelector(".topology-empty");
  const kinds = box.querySelector(".topology-kinds");
  const search = box.querySelector("input[type=search]");
  const REFRESH = 60_000;
  const [WIDTH, HEIGHT, COLUMN, ROW, GAP] = [200, 44, 270, 54, 26];
  const [MIN, MAX] = [0.1, 2.5];
  const MANY = 80; // with more than this, containers of projects start folded

  let nodes = new Map();
  let links = [];
  let children = new Map();
  let saved = { arrange: "groups", moved: {}, moved_groups: {}, folds: {}, hidden: [] };
  let at = { x: 0, y: 0, zoom: 1 };
  let places = new Map(); // of the nodes that are shown
  let shown = new Map(); // node -> its element
  let first = true;
  let dragging = false;
  let selected = new Set(); // nodes that move together

  const el = (tag, className, text) => {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text != null) node.textContent = text;
    return node;
  };

  // ---------------------------------------------------------------- what is saved, for this user
  let saving = null;
  const send = () => {
    clearTimeout(saving);
    saving = null;
    const body = new URLSearchParams({ csrf: box.dataset.csrf, view: JSON.stringify(saved) });
    return fetch("/topology/view", { method: "POST", body, keepalive: body.toString().length < 60_000 })
      .then((r) => { if (!r.ok) throw new Error(r.status); })
      .catch(() => window.majakka.toast({ message: "The arrangement could not be saved.", level: "error" }));
  };
  const save = () => {
    clearTimeout(saving);
    saving = setTimeout(send, 600);
  };
  addEventListener("pagehide", () => { if (saving) send(); });

  // ---------------------------------------------------------------- where everything goes
  // A kind of item can be hidden: what is in it goes to what it is in.
  const isShown = (node) => !saved.hidden.includes(chip(node));
  const chip = (node) => (node.group === "host" ? "Host" : node.group === "network" ? "Network" : node.kind);
  const parentOf = (node) => {
    let above = nodes.get(node.parent);
    while (above && !isShown(above)) above = nodes.get(above.parent);
    return above;
  };
  const isOpen = (node) => {
    if (search.value.trim()) return true; // what is found may be in it
    if (node.id in saved.folds) return saved.folds[node.id];
    return node.group === "host" || nodes.size <= MANY;
  };

  // [from, to, what the line is] between those that have a place.
  const connections = () => {
    const found = [];
    const isNetwork = (id) => nodes.get(id).group === "network";
    // A port is connected through the bridge that uses it.
    const through = new Set(links.filter(([from, to]) => places.has(from) && isNetwork(from) && places.has(to)).map(([, to]) => to));
    for (const id of places.keys()) {
      const above = parentOf(nodes.get(id));
      if (above && places.has(above.id) && !through.has(id)) found.push([above.id, id, "in"]);
    }
    // From the closest thing that is shown, if what it is about is folded.
    const visible = (id) => {
      let node = nodes.get(id);
      while (node && !places.has(node.id)) node = nodes.get(node.parent);
      return node?.id;
    };
    const done = new Set();
    for (const [from, to] of links) {
      const a = visible(from);
      if (!a || !places.has(to) || a === to || nodes.get(to).parent === a || done.has(`${a} ${to}`)) continue;
      done.add(`${a} ${to}`);
      found.push([a, to, "net"]);
    }
    return found;
  };
  const inGroups = () => saved.arrange === "groups";
  const moves = () => (inGroups() ? saved.moved_groups : saved.moved); // each has its own
  // Those on screen in groups, and their connections: what is folded leaves its own to what it is in.
  let shape = 0; // of the window when the page opened: later, nothing jumps
  let kept = ["", null];
  const placeGroups = (roots) => {
    const ids = [];
    const waiting = [...roots];
    for (let node = waiting.pop(); node; node = waiting.pop()) {
      ids.push(node.id);
      if (isOpen(node)) waiting.push(...(children.get(node.id) ?? []));
    }
    ids.sort();
    for (const id of ids) places.set(id, null);
    const edges = connections().map(([from, to]) => [from, to]);
    shape ||= view.clientWidth / Math.max(1, view.clientHeight);
    const key = JSON.stringify([ids, edges]);
    if (kept[0] !== key) kept = [key, window.majakka.arrangeGroups(ids, edges, shape)];
    for (const [id, spot] of kept[1]) places.set(id, spot);
  };

  const layout = () => {
    places = new Map();
    children = new Map();
    const roots = [];
    for (const node of nodes.values()) {
      if (!isShown(node)) continue;
      const above = parentOf(node);
      if (!above) roots.push(node);
      else children.set(above.id, [...(children.get(above.id) ?? []), node]);
    }
    const order = { network: 0, host: 1, item: 1 };
    const byName = (a, b) => order[a.group] - order[b.group] || a.kind.localeCompare(b.kind)
      || a.name.localeCompare(b.name, undefined, { numeric: true });
    for (const list of children.values()) list.sort(byName);
    // Hosts with something on them first: those without are a plain list below.
    const inside = (n) => (children.has(n.id) ? 0 : 1);
    roots.sort((a, b) => inside(a) - inside(b) || byName(a, b));

    // Of the interfaces of a host at the far left, ports are left of the bridges that use them.
    const networks = (host, list, top) => {
      const here = new Set(list.map((n) => n.id));
      const depths = new Map();
      const depth = (id, seen = new Set()) => {
        if (depths.has(id) || seen.has(id)) return depths.get(id) ?? 0;
        seen.add(id);
        const users = links.filter(([from, to]) => to === id && here.has(from)).map(([from]) => from);
        depths.set(id, users.length ? 1 + Math.max(...users.map((u) => depth(u, seen))) : 0);
        return depths.get(id);
      };
      const rows = [];
      for (const n of list) {
        const d = depth(n.id);
        rows[d] = (rows[d] ?? 0) + 1;
        places.set(n.id, { x: -COLUMN * (d + 1), y: top + (rows[d] - 1) * ROW });
      }
      return Math.max(0, ...rows.filter(Boolean)) * ROW;
    };
    const place = (node, depth, top) => {
      const all = isOpen(node) ? children.get(node.id) ?? [] : [];
      const left = depth ? [] : all.filter((n) => n.group === "network");
      const right = all.filter((n) => !left.includes(n));
      let y = top;
      for (const child of right) y += place(child, depth + 1, y);
      const height = Math.max(ROW, y - top, left.length ? networks(node, left, top) : 0);
      places.set(node.id, { x: depth * COLUMN, y: top + ((y - top || ROW) - ROW) / 2 });
      return height;
    };
    let top = 0;
    if (inGroups()) placeGroups(roots);
    else for (const root of roots) top += place(root, 0, top) + (children.has(root.id) ? GAP : 0);
    // What was dragged, with what is in it.
    const usual = new Map(places);
    for (const [id, spot] of usual) {
      let { x, y } = spot;
      const seen = new Set();
      for (let n = nodes.get(id); n && !seen.has(n.id); n = parentOf(n)) {
        seen.add(n.id);
        const [dx, dy] = moves()[n.id] ?? [0, 0];
        x += dx;
        y += dy;
      }
      places.set(id, { x, y });
    }
  };

  // ---------------------------------------------------------------- drawing
  const line = (from, to, className) => {
    const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
    const [a, b] = [places.get(from), places.get(to)];
    const [ya, yb] = [a.y + HEIGHT / 2, b.y + HEIGHT / 2];
    const straight = `M${a.x + WIDTH / 2} ${ya}L${b.x + WIDTH / 2} ${yb}`; // below the cards, in any direction
    const right = b.x >= a.x;
    const [xa, xb] = right ? [a.x + WIDTH, b.x] : [a.x, b.x + WIDTH];
    const bend = Math.max(30, Math.abs(xb - xa) / 2) * (right ? 1 : -1);
    path.setAttribute("d", inGroups() ? straight : `M${xa} ${ya}C${xa + bend} ${ya} ${xb - bend} ${yb} ${xb} ${yb}`);
    path.setAttribute("class", className);
    path.dataset.from = from;
    path.dataset.to = to;
    return path;
  };
  const drawLines = () => svg.replaceChildren(...connections().map((c) => line(...c)));
  const STATUS = { up: ["ok", "Up"], down: ["bad", "Down"], unknown: ["unknown", "Not known"] };
  const element = (node) => {
    const card = el("div", `topology-node ${node.group}`);
    card.dataset.id = node.id;
    const [dot, said] = STATUS[node.status];
    const mark = el("span", `dot ${dot}`);
    mark.setAttribute("role", "img");
    mark.setAttribute("aria-label", said);
    const words = el("div", "words");
    const name = el(node.href ? "a" : "span", "name", node.name);
    if (node.href) {
      name.href = node.href;
      name.draggable = false;
    }
    words.append(name, el("span", "kind", node.kind));
    card.title = [node.name, `${node.kind}, ${said.toLowerCase()}`, node.source && `Known from ${node.source}`]
      .filter(Boolean).join("\n");
    card.append(mark, words);
    const inside = children.get(node.id)?.length;
    if (inside) {
      const open = isOpen(node);
      const fold = el("button", "node-fold", open ? "−" : String(inside));
      fold.type = "button";
      fold.setAttribute("aria-expanded", String(open));
      fold.setAttribute("aria-label", `${open ? "Fold" : "Show"} what is in ${node.name}`);
      fold.title = open ? "Fold" : `Show ${inside}`;
      card.append(fold);
    }
    return card;
  };
  const put = () => {
    for (const [id, card] of shown) {
      const { x, y } = places.get(id);
      card.style.translate = `${x}px ${y}px`;
    }
  };
  const move = () => {
    canvas.style.transform = `translate(${at.x}px, ${at.y}px) scale(${at.zoom})`;
  };
  const mark = () => {
    const wanted = search.value.trim().toLowerCase();
    for (const [id, card] of shown) {
      const node = nodes.get(id);
      card.classList.toggle("other", !!wanted && !`${node.name} ${node.kind}`.toLowerCase().includes(wanted));
    }
  };
  const markSelected = () => {
    for (const [id, card] of shown) card.classList.toggle("selected", selected.has(id));
  };
  const draw = () => {
    const focused = document.activeElement?.closest?.(".topology-node")?.dataset.id;
    const was = document.activeElement?.className;
    layout();
    shown = new Map([...places.keys()].map((id) => [id, element(nodes.get(id))]));
    canvas.replaceChildren(svg, ...shown.values());
    put();
    drawLines();
    mark();
    selected = new Set([...selected].filter((id) => places.has(id)));
    markSelected();
    if (focused && was) shown.get(focused)?.querySelector(`.${was}`)?.focus({ preventScroll: true });
    const arrange = box.querySelector("[data-do=arrange]");
    arrange.title = inGroups() ? "Arrange in columns" : "Arrange in groups, by their connections";
    arrange.setAttribute("aria-label", arrange.title);
    empty.hidden = places.size > 0;
    if (!places.size) empty.textContent = nodes.size ? "Every kind is hidden." : "There are no hosts yet.";
  };
  const drawKinds = () => {
    const counts = new Map([["Host", 0], ["Network", 0]]);
    for (const node of nodes.values()) counts.set(chip(node), (counts.get(chip(node)) ?? 0) + 1);
    kinds.replaceChildren(...[...counts].filter(([, count]) => count).map(([kind, count]) => {
      const button = el("button", "", `${kind[0].toUpperCase()}${kind.slice(1)} ${count}`);
      button.type = "button";
      button.setAttribute("aria-pressed", String(!saved.hidden.includes(kind)));
      button.addEventListener("click", () => {
        const hide = !saved.hidden.includes(kind);
        saved.hidden = hide ? [...saved.hidden, kind] : saved.hidden.filter((k) => k !== kind);
        button.setAttribute("aria-pressed", String(!hide));
        save();
        draw();
      });
      return button;
    }));
  };

  // ---------------------------------------------------------------- moving and zooming
  const bounds = (ids) => {
    const all = [...ids].map((id) => places.get(id));
    const [xs, ys] = [all.map((p) => p.x), all.map((p) => p.y)];
    const [x, y] = [Math.min(...xs), Math.min(...ys)];
    return { x, y, width: Math.max(...xs) + WIDTH - x, height: Math.max(...ys) + HEIGHT - y };
  };
  const show = (ids, closest = 1) => {
    if (!ids.length) return;
    const { x, y, width, height } = bounds(ids);
    const [w, h] = [view.clientWidth, view.clientHeight];
    const zoom = Math.max(MIN, Math.min(closest, (w - 40) / width, (h - 40) / height));
    at = { zoom, x: (w - width * zoom) / 2 - x * zoom, y: (h - height * zoom) / 2 - y * zoom };
    move();
  };
  const zoomTo = (zoom, x = view.clientWidth / 2, y = view.clientHeight / 2) => {
    const next = Math.max(MIN, Math.min(MAX, zoom));
    at = { zoom: next, x: x - ((x - at.x) * next) / at.zoom, y: y - ((y - at.y) * next) / at.zoom };
    move();
  };
  const inView = (e) => {
    const r = view.getBoundingClientRect();
    return [e.clientX - r.left, e.clientY - r.top];
  };
  view.addEventListener("wheel", (e) => {
    e.preventDefault();
    const pixels = e.deltaY * (e.deltaMode === 1 ? 33 : e.deltaMode === 2 ? 400 : 1);
    zoomTo(at.zoom * Math.exp(-Math.max(-240, Math.min(240, pixels)) * 0.0018), ...inView(e));
  }, { passive: false });
  view.addEventListener("keydown", (e) => {
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    const [dx, dy] = { ArrowLeft: [60, 0], ArrowRight: [-60, 0], ArrowUp: [0, 60], ArrowDown: [0, -60] }[e.key] ?? [0, 0];
    if (dx || dy) {
      at = { ...at, x: at.x + dx, y: at.y + dy };
      move();
    } else if (e.key === "Escape" && selected.size) select([]);
    else if (e.key === "+" || e.key === "=") zoomTo(at.zoom * 1.25);
    else if (e.key === "-") zoomTo(at.zoom / 1.25);
    else return;
    e.preventDefault();
  });
  // Something that got the focus with Tab may be out of sight. The browser must not scroll to it.
  view.addEventListener("scroll", () => view.scrollTo(0, 0));
  view.addEventListener("focusin", (e) => {
    const id = e.target.closest(".topology-node")?.dataset.id;
    if (!id || !e.target.matches(":focus-visible")) return;
    const [r, v] = [e.target.closest(".topology-node").getBoundingClientRect(), view.getBoundingClientRect()];
    if (r.left >= v.left && r.right <= v.right && r.top >= v.top && r.bottom <= v.bottom) return;
    at = { ...at, x: at.x + v.left + v.width / 2 - (r.left + r.width / 2), y: at.y + v.top + v.height / 2 - (r.top + r.height / 2) };
    move();
  });

  // While Space is down, dragging moves the view. Not where Space presses a button or types.
  let space = false;
  const setSpace = (on) => {
    space = on;
    view.classList.toggle("panning", on);
  };
  document.addEventListener("keydown", (e) => {
    if (e.key !== " " || e.ctrlKey || e.metaKey || e.altKey) return;
    const on = e.target;
    if (on.matches("input, textarea, select") || (on !== view && on.matches(":focus-visible"))) return;
    if (!space && on !== view && !view.matches(":hover")) return;
    e.preventDefault(); // it would scroll the page
    setSpace(true);
  });
  document.addEventListener("keyup", (e) => { if (e.key === " ") setSpace(false); });
  addEventListener("blur", () => setSpace(false));

  const select = (ids) => {
    selected = new Set(ids);
    markSelected();
  };
  const frame = el("div", "topology-box");
  frame.hidden = true;
  view.append(frame);
  // From where the drag began to the pointer, and what it touches. Its start stays in place when zooming.
  const drawBox = (x, y) => {
    const [x0, y0] = [from.start[0] * at.zoom + at.x, from.start[1] * at.zoom + at.y];
    const [left, top, right, bottom] = [Math.min(x, x0), Math.min(y, y0), Math.max(x, x0), Math.max(y, y0)];
    frame.hidden = false;
    Object.assign(frame.style, { left: `${left}px`, top: `${top}px`, width: `${right - left}px`, height: `${bottom - top}px` });
    const [l, t, r, b] = [(left - at.x) / at.zoom, (top - at.y) / at.zoom, (right - at.x) / at.zoom, (bottom - at.y) / at.zoom];
    const touched = [...places].filter(([, p]) => p.x < r && p.x + WIDTH > l && p.y < b && p.y + HEIGHT > t).map(([id]) => id);
    select([...from.before, ...touched]);
  };
  // What each node has to be moved by itself, as it also moves with what it is in: of a selection, only
  // what is selected moves. A node that is dragged alone takes along what is in it.
  const movers = () => {
    if (!selected.has(held)) return new Map([[held, 1]]);
    const found = new Map();
    for (const id of places.keys()) {
      const own = Number(selected.has(id)) - Number(selected.has(parentOf(nodes.get(id))?.id));
      if (own) found.set(id, own);
    }
    return found;
  };

  const pointers = new Map();
  let held = null; // the node under the first pointer
  let doing = ""; // what the first pointer does when it is dragged: "nodes", "view" or "box"
  let from = null;
  let moved = false;
  let pinch = null;
  const spread = () => {
    const [a, b] = [...pointers.values()];
    return { size: Math.hypot(a[0] - b[0], a[1] - b[1]), x: (a[0] + b[0]) / 2, y: (a[1] + b[1]) / 2 };
  };
  view.addEventListener("pointerdown", (e) => {
    const middle = e.button === 1;
    if ((e.button && !middle) || (!middle && !space && e.target.closest(".node-fold"))) return;
    if (!pointers.size) moved = false;
    pointers.set(e.pointerId, inView(e));
    dragging = true;
    if (pointers.size === 1) {
      const [x, y] = inView(e);
      const pan = middle || space;
      held = pan ? null : e.target.closest(".topology-node")?.dataset.id ?? null;
      // Touch screens have no keys: there, dragging moves the view.
      doing = held ? "nodes" : pan || e.pointerType === "touch" ? "view" : "box";
      from = {
        x: e.clientX, y: e.clientY, at: { ...at }, start: [(x - at.x) / at.zoom, (y - at.y) / at.zoom],
        before: e.shiftKey ? [...selected] : [], shift: e.shiftKey, own: null, pan,
      };
    } else if (pointers.size === 2) {
      if (doing === "nodes" && moved) save();
      [held, doing] = [null, ""];
      frame.hidden = true;
      moved = true;
      pinch = { ...spread(), zoom: at.zoom };
    }
  });
  view.addEventListener("pointermove", (e) => {
    if (!pointers.has(e.pointerId)) return;
    pointers.set(e.pointerId, inView(e));
    if (pointers.size === 2 && pinch) {
      const now = spread();
      at = { ...at, x: at.x + now.x - pinch.x, y: at.y + now.y - pinch.y };
      zoomTo((pinch.zoom * now.size) / pinch.size, now.x, now.y);
      [pinch.x, pinch.y] = [now.x, now.y];
      return;
    }
    if (pointers.size !== 1 || !from) return;
    const [dx, dy] = [e.clientX - from.x, e.clientY - from.y];
    if (!moved && Math.hypot(dx, dy) < 5) return; // still a click
    if (!moved) {
      moved = true;
      view.setPointerCapture(e.pointerId); // not before: a click would be on the view then
      view.classList.add(doing === "box" ? "boxing" : "dragging");
      if (held) {
        if (!selected.has(held)) select([]);
        from.own = [...movers()].map(([id, by]) => [id, by, moves()[id] ?? [0, 0]]);
      }
    }
    if (doing === "box") drawBox(...inView(e));
    else if (held) {
      const [mx, my] = [Math.round(dx / at.zoom), Math.round(dy / at.zoom)];
      for (const [id, by, [x, y]] of from.own) {
        const spot = [x + by * mx, y + by * my];
        if (spot[0] || spot[1]) moves()[id] = spot;
        else delete moves()[id]; // in its usual place
      }
      layout();
      put();
      drawLines();
    } else {
      at = { ...at, x: from.at.x + dx, y: from.at.y + dy };
      move();
    }
  });
  const release = (e) => {
    if (!pointers.delete(e.pointerId)) return;
    if (held && moved) save();
    else if (from && !moved && !from.pan && e.type === "pointerup") { // a click
      if (held && from.shift) select(selected.has(held) ? [...selected].filter((id) => id !== held) : [...selected, held]);
      else if (!from.shift && !selected.has(held)) select([]);
    }
    [held, from, pinch, doing] = [null, null, null, ""];
    frame.hidden = true;
    if (pointers.size) return;
    dragging = false;
    view.classList.remove("dragging", "boxing");
  };
  view.addEventListener("pointerup", release);
  view.addEventListener("pointercancel", release);
  view.addEventListener("mousedown", (e) => { if (e.button === 1) e.preventDefault(); }); // no automatic scrolling
  // The end of a drag is no click on the link that was dragged, and neither is one that selects.
  const noClick = (e) => {
    if (e.detail === 0 && e.type === "click") return; // from the keyboard
    const selects = e.type === "click" && e.shiftKey && e.target.closest(".topology-node") && !e.target.closest(".node-fold");
    if (!moved && !selects && !space) return;
    moved = false;
    e.preventDefault();
    e.stopPropagation();
  };
  view.addEventListener("click", noClick, true);
  view.addEventListener("auxclick", noClick, true);
  view.addEventListener("click", (e) => {
    const id = e.target.closest(".node-fold")?.closest(".topology-node").dataset.id;
    if (!id) return;
    const before = places.get(id);
    saved.folds[id] = !isOpen(nodes.get(id));
    save();
    draw();
    // It stays under the pointer, wherever the rest goes.
    const after = places.get(id);
    at = { ...at, x: at.x + (before.x - after.x) * at.zoom, y: at.y + (before.y - after.y) * at.zoom };
    move();
  });
  // The lines of the node under the pointer stand out.
  const light = (e) => {
    const id = e.target.closest?.(".topology-node")?.dataset.id;
    for (const path of svg.children) path.classList.toggle("lit", !!id && (path.dataset.from === id || path.dataset.to === id));
  };
  view.addEventListener("pointerover", (e) => { if (!dragging) light(e); });
  view.addEventListener("focusin", light);

  box.querySelector(".topology-buttons").addEventListener("click", (e) => {
    const what = e.target.closest("[data-do]")?.dataset.do;
    if (what === "in") zoomTo(at.zoom * 1.25);
    if (what === "out") zoomTo(at.zoom / 1.25);
    if (what === "reset") {
      saved[inGroups() ? "moved_groups" : "moved"] = {};
      save();
      draw();
    }
    if (what === "arrange") {
      saved.arrange = inGroups() ? "columns" : "groups";
      save();
      draw();
    }
    if (["fit", "reset", "arrange"].includes(what)) show([...places.keys()]);
  });
  search.addEventListener("input", () => {
    draw();
    const found = [...shown].filter(([, card]) => !card.classList.contains("other")).map(([id]) => id);
    if (search.value.trim()) show(found);
  });

  // ---------------------------------------------------------------- loading
  const load = async () => {
    let data;
    try {
      const answer = await fetch("/topology/data", { headers: { Accept: "application/json" } });
      if (!answer.ok || answer.redirected) throw new Error(answer.status);
      data = await answer.json();
    } catch {
      if (first) empty.textContent = "This could not be loaded. Majakka tries again in a minute.";
      return;
    }
    if (dragging) return; // the next time
    nodes = new Map(data.nodes.map((n) => [n.id, n]));
    links = data.links;
    if (first) saved = data.view;
    drawKinds();
    draw();
    if (first) show([...places.keys()]);
    first = false;
  };
  const fill = () => {
    const top = box.getBoundingClientRect().top + scrollY;
    box.style.height = `${Math.max(320, innerHeight - top - 24)}px`;
  };
  fill();
  addEventListener("resize", fill);
  load();
  setInterval(() => { if (!document.hidden) load(); }, REFRESH);
})();
