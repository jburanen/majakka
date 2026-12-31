// The Topology page. At first, what has many connections among each other is together, see
// topology-groups.js. In columns: hosts with what runs on them to the right, and their network
// interfaces to the left. In rows: the same, below and above them. Users put a box with a name
// around what belongs together for them, whatever it runs on: a group. Names come from hosts and plugins: they are always set as text, never as HTML.
(() => {
  const box = document.querySelector(".topology");
  if (!box) return;
  const view = box.querySelector(".topology-view");
  const canvas = box.querySelector(".topology-canvas");
  const svg = canvas.querySelector("svg");
  const empty = box.querySelector(".topology-empty");
  const kinds = box.querySelector(".topology-kinds");
  const search = box.querySelector("input[type=search]");
  const tools = box.querySelector(".topology-group-tools");
  const groupLayer = canvas.querySelector(".topology-groups");
  const calm = matchMedia("(prefers-reduced-motion: reduce)");
  const REFRESH = 60_000;
  const [WIDTH, HEIGHT, COLUMN, ROW, GAP] = [200, 44, 270, 64, 26];
  const [STEP, LEVEL] = [230, 120]; // in rows: to the next one, and to what is in it
  const [MIN, MAX] = [0.1, 2.5];
  const MANY = 80; // with more than this, containers of projects start folded

  let nodes = new Map();
  let links = [];
  let current = null; // the tree() of what is shown
  let children = new Map(); // from it
  let saved = { arrange: "groups", moved: {}, moved_groups: {}, moved_rows: {}, folds: {}, hidden: [], arranged: null, groups: [] };
  let at = { x: 0, y: 0, zoom: 1 };
  let places = new Map(); // of the nodes that are shown
  let spots = places; // where they are drawn: on the way to their places, after a change
  let shown = new Map(); // node -> its element
  let first = true;
  let dragging = false;
  let selected = new Set(); // nodes that move together
  let over = null; // the node under the pointer
  let drawing = false; // the next box that is drawn is a group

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
  const chip = (node) => (node.group === "host" ? "Host" : node.group === "network" ? "Network" : node.kind);
  const isOpenIn = (folds, node) => folds[node.id] ?? (node.group === "host" || nodes.size <= MANY);
  // While searching, everything is open: what is found may be in it.
  const isOpen = (node) => !!search.value.trim() || isOpenIn(saved.folds, node);

  // What is in what. A kind of item can be hidden: what is in it goes to what it is in.
  const tree = (hidden) => {
    const isShown = (node) => !hidden.includes(chip(node));
    const parent = (node) => {
      let above = nodes.get(node.parent);
      while (above && !isShown(above)) above = nodes.get(above.parent);
      return above;
    };
    const below = new Map();
    const roots = [];
    for (const node of nodes.values()) {
      if (!isShown(node)) continue;
      const above = parent(node);
      if (!above) roots.push(node);
      else if (below.has(above.id)) below.get(above.id).push(node);
      else below.set(above.id, [node]);
    }
    const order = { network: 0, host: 1, item: 1 };
    const byName = (a, b) => order[a.group] - order[b.group] || a.kind.localeCompare(b.kind)
      || a.name.localeCompare(b.name, undefined, { numeric: true });
    for (const list of below.values()) list.sort(byName);
    // Hosts with something on them first: those without are a plain list after them.
    const inside = (n) => (below.has(n.id) ? 0 : 1);
    roots.sort((a, b) => inside(a) - inside(b) || byName(a, b));
    return { parent, below, roots };
  };
  const listed = ({ below, roots }, open) => {
    const ids = [];
    const add = (node) => {
      ids.push(node.id);
      if (open(node)) (below.get(node.id) ?? []).forEach(add);
    };
    roots.forEach(add);
    return ids;
  };
  const parentOf = (node) => current.parent(node);

  // [from, to, what the line is] between ``ids``, a Set.
  const connections = (ids, parent) => {
    const found = [];
    const isNetwork = (id) => nodes.get(id).group === "network";
    // A port is connected through the bridge that uses it.
    const through = new Set(links.filter(([from, to]) => ids.has(from) && isNetwork(from) && ids.has(to)).map(([, to]) => to));
    for (const id of ids) {
      const above = parent(nodes.get(id));
      if (above && ids.has(above.id) && !through.has(id)) found.push([above.id, id, "in"]);
    }
    // From the closest thing that is shown, if what it is about is folded.
    const visible = (id) => {
      let node = nodes.get(id);
      while (node && !ids.has(node.id)) node = nodes.get(node.parent);
      return node?.id;
    };
    const done = new Set();
    for (const [from, to] of links) {
      const a = visible(from);
      if (!a || !ids.has(to) || a === to || nodes.get(to).parent === a || done.has(`${a} ${to}`)) continue;
      done.add(`${a} ${to}`);
      found.push([a, to, "net"]);
    }
    return found;
  };
  const MOVED = { groups: "moved_groups", columns: "moved", rows: "moved_rows" }; // each has its own
  const moves = () => saved[MOVED[saved.arrange]];

  // By connections. The places are for what was shown when everything was last arranged. What is
  // folded since leaves a gap, and what is opened gets new rows, so that all others keep their order.
  let shape = 0; // of the window when the page opened: later, nothing jumps
  let kept = ["", null];
  const placeConnected = (ids) => {
    const { folds, hidden } = saved.arranged;
    const usual = tree(hidden);
    const all = listed(usual, (node) => isOpenIn(folds, node)).sort();
    const edges = connections(new Set(all), usual.parent).map(([from, to]) => [from, to]);
    shape ||= view.clientWidth / Math.max(1, view.clientHeight);
    const key = JSON.stringify([all, edges]);
    if (kept[0] !== key) kept = [key, window.majakka.arrangeGroups(all, edges, shape)];
    const found = window.majakka.makeRoom(kept[1], ids, (id) => nodes.get(id)?.parent);
    for (const id of ids) places.set(id, found.get(id));
  };

  // How far each of these interfaces of a host is from it: ports are further than the bridges that use them.
  const depthsOf = (list) => {
    const here = new Set(list.map((n) => n.id));
    const depths = new Map();
    const depth = (id, seen = new Set()) => {
      if (depths.has(id) || seen.has(id)) return depths.get(id) ?? 0;
      seen.add(id);
      const users = links.filter(([from, to]) => to === id && here.has(from)).map(([from]) => from);
      depths.set(id, users.length ? 1 + Math.max(...users.map((u) => depth(u, seen))) : 0);
      return depths.get(id);
    };
    list.forEach((n) => depth(n.id));
    return depths;
  };
  // What is in a node, and for hosts that are in nothing, their interfaces on the other side.
  const contents = (node, depth) => {
    const all = isOpen(node) ? children.get(node.id) ?? [] : [];
    const networks = depth ? [] : all.filter((n) => n.group === "network");
    return [networks, all.filter((n) => !networks.includes(n))];
  };
  // In both, a node is at the start of what is in it: opening it only moves what comes after it.
  const placeColumns = (roots) => {
    const place = (node, depth, top) => {
      const [networks, inside] = contents(node, depth);
      let y = top;
      for (const child of inside) y += place(child, depth + 1, y);
      const rows = [];
      for (const [id, d] of depthsOf(networks)) {
        rows[d] = (rows[d] ?? 0) + 1;
        places.set(id, { x: -COLUMN * (d + 1), y: top + (rows[d] - 1) * ROW });
      }
      places.set(node.id, { x: depth * COLUMN, y: top });
      return Math.max(ROW, y - top, ...rows.filter(Boolean).map((n) => n * ROW));
    };
    let top = 0;
    for (const root of roots) top += place(root, 0, top) + (children.has(root.id) ? GAP : 0);
  };
  // Each host with something on it has rows of its own, below those of the one before it: next to
  // each other, they would be too wide to read.
  const placeRows = (roots) => {
    let low = 0; // the bottom of what has a place
    const put = (id, x, y) => {
      places.set(id, { x, y });
      low = Math.max(low, y + ROW);
    };
    const place = (node, depth, left, top) => {
      const [networks, inside] = contents(node, depth);
      const columns = [];
      const depths = depthsOf(networks);
      const y = top + (networks.length ? Math.max(...depths.values()) + 1 : 0) * LEVEL;
      for (const [id, d] of depths) {
        columns[d] = (columns[d] ?? 0) + 1;
        put(id, left + (columns[d] - 1) * STEP, y - LEVEL * (d + 1));
      }
      put(node.id, left, y);
      let x = left;
      for (const child of inside.filter((n) => children.has(n.id))) x += place(child, depth + 1, x, y + LEVEL);
      x += inLines(inside.filter((n) => !children.has(n.id)), x, y + LEVEL);
      return Math.max(STEP, x - left, ...columns.filter(Boolean).map((n) => n * STEP));
    };
    // Those with nothing in them. Many go on more than one line.
    const inLines = (list, left, top) => {
      const wide = Math.min(list.length, Math.max(4, Math.ceil(Math.sqrt(list.length))));
      list.forEach((n, i) => put(n.id, left + (i % wide) * STEP, top + Math.floor(i / wide) * ROW));
      return wide * STEP;
    };
    for (const root of roots.filter((n) => children.has(n.id))) {
      place(root, 0, 0, low);
      low += GAP;
    }
    inLines(roots.filter((n) => !children.has(n.id)), 0, low);
  };

  let lines = []; // the connections() of what is shown
  let gliding = 0;
  const layout = () => {
    places = new Map();
    current = tree(saved.hidden);
    children = current.below;
    if (saved.arrange === "columns") placeColumns(current.roots);
    else if (saved.arrange === "rows") placeRows(current.roots);
    else placeConnected(listed(current, isOpen));
    // What was dragged, with what is in it, also if a kind between them is hidden.
    for (const [id, spot] of places) {
      let { x, y } = spot;
      const seen = new Set();
      for (let n = nodes.get(id); n && !seen.has(n.id); n = nodes.get(n.parent)) {
        seen.add(n.id);
        const [dx, dy] = moves()[n.id] ?? [0, 0];
        x += dx;
        y += dy;
      }
      places.set(id, { x, y });
    }
    lines = connections(new Set(places.keys()), parentOf);
    cancelAnimationFrame(gliding);
    spots = places;
  };
  // What each node has to be moved by itself so that those in ``given`` (id -> [x, y]) move by that
  // and all others that are shown stay, as each also moves with what it is in. What is folded goes along.
  const ownMoves = (given) => {
    const known = new Map();
    const total = (node) => {
      if (!node) return [0, 0];
      if (!known.has(node.id)) {
        known.set(node.id, [0, 0]); // if it is in itself
        known.set(node.id, given.get(node.id) ?? (places.has(node.id) ? [0, 0] : total(nodes.get(node.parent))));
      }
      return known.get(node.id);
    };
    const found = new Map();
    for (const node of nodes.values()) {
      const [[x, y], [px, py]] = [total(node), total(nodes.get(node.parent))];
      if (x !== px || y !== py) found.set(node.id, [x - px, y - py]);
    }
    return found;
  };
  const setMove = (id, x, y) => {
    if (x || y) moves()[id] = [x, y];
    else delete moves()[id]; // in its usual place
  };

  // ---------------------------------------------------------------- groups
  const bounds = (ids, where = places) => {
    const all = [...ids].map((id) => where.get(id));
    const [xs, ys] = [all.map((p) => p.x), all.map((p) => p.y)];
    const [x, y] = [Math.min(...xs), Math.min(...ys)];
    return { x, y, width: Math.max(...xs) + WIDTH - x, height: Math.max(...ys) + HEIGHT - y };
  };
  const shownIn = (group) => group.nodes.filter((id) => places.has(id));
  // Those with their middle between ``ids`` that are not one of them.
  const between = (ids) => {
    const { x, y, width, height } = bounds(ids);
    const mine = new Set(ids);
    return [...places].filter(([id, p]) => !mine.has(id) && p.x + WIDTH / 2 > x && p.x + WIDTH / 2 < x + width
      && p.y + HEIGHT / 2 > y && p.y + HEIGHT / 2 < y + height).map(([id]) => id);
  };
  const gather = (group) => {
    const ids = shownIn(group);
    if (ids.length < 2) return;
    const mine = new Set(ids);
    const taken = [...places].filter(([id]) => !mine.has(id)).map(([, p]) => ({ ...p, width: WIDTH, height: HEIGHT }));
    for (const other of saved.groups) {
      const all = shownIn(other);
      if (all.length && !all.some((id) => mine.has(id))) taken.push(bounds(all));
    }
    const to = window.majakka.gather(new Map(ids.map((id) => [id, places.get(id)])), taken, 30);
    const by = ownMoves(new Map(ids.map((id) => [id, [to.get(id).x - places.get(id).x, to.get(id).y - places.get(id).y]])));
    for (const [id, [x, y]] of by) {
      const [dx, dy] = moves()[id] ?? [0, 0];
      setMove(id, dx + x, dy + y);
    }
    layout();
  };
  // A box around a group must not look as if others were in it.
  const separate = (group) => {
    const ids = shownIn(group);
    if (ids.length && between(ids).length) gather(group);
  };
  const separateAll = () => {
    layout();
    saved.groups.forEach(separate);
  };

  let boxes = []; // [group, its element, how many others are in it]
  const drawGroups = () => {
    // Boxes in others are smaller and in front of them.
    const depths = new Map();
    const bySize = [...saved.groups].sort((a, b) => a.nodes.length - b.nodes.length);
    for (const group of bySize) {
      const mine = new Set(group.nodes);
      depths.set(group, Math.max(0, ...[...depths].filter(([g]) => g.nodes.some((id) => mine.has(id))).map(([, d]) => d + 1)));
    }
    boxes = bySize.reverse().filter((group) => shownIn(group).length).map((group) => {
      const area = el("div", "topology-group");
      area.setAttribute("role", "group");
      area.setAttribute("aria-label", group.name);
      const bar = el("div", "group-bar");
      const name = el("button", "group-name", group.name);
      name.type = "button";
      name.title = `${group.name}\nRename`;
      bar.append(name, tools.content.cloneNode(true));
      area.append(bar);
      return [group, area, depths.get(group)];
    });
    groupLayer.replaceChildren(...boxes.map(([, area]) => area));
  };
  const putGroups = () => {
    for (const [group, area, depth] of boxes) {
      const { x, y, width, height } = bounds(shownIn(group), spots);
      const [side, top] = [10 + 5 * depth, 24 + 22 * depth];
      area.style.translate = `${x - side}px ${y - top}px`;
      area.style.width = `${width + 2 * side}px`;
      area.style.height = `${height + top + side}px`;
    }
  };
  const groupAt = (target) => boxes.find(([, area]) => area === target.closest?.(".topology-group"))?.[0];

  // ---------------------------------------------------------------- drawing
  const line = (from, to, className) => {
    const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
    const [a, b] = [spots.get(from), spots.get(to)];
    const [ya, yb] = [a.y + HEIGHT / 2, b.y + HEIGHT / 2];
    const straight = `M${a.x + WIDTH / 2} ${ya}L${b.x + WIDTH / 2} ${yb}`; // below the cards, in any direction
    const right = b.x >= a.x;
    const [xa, xb] = right ? [a.x + WIDTH, b.x] : [a.x, b.x + WIDTH];
    const bend = Math.max(30, Math.abs(xb - xa) / 2) * (right ? 1 : -1);
    const curves = {
      groups: () => straight,
      columns: () => `M${xa} ${ya}C${xa + bend} ${ya} ${xb - bend} ${yb} ${xb} ${yb}`,
      rows: () => {
        const down = b.y >= a.y;
        const [from, to] = down ? [a.y + HEIGHT, b.y] : [a.y, b.y + HEIGHT];
        const by = Math.max(30, Math.abs(to - from) / 2) * (down ? 1 : -1);
        const [x1, x2] = [a.x + WIDTH / 2, b.x + WIDTH / 2];
        return `M${x1} ${from}C${x1} ${from + by} ${x2} ${to - by} ${x2} ${to}`;
      },
    };
    path.setAttribute("d", curves[saved.arrange]());
    path.setAttribute("class", className);
    path.dataset.from = from;
    path.dataset.to = to;
    return path;
  };
  // The node under the pointer stands out with its lines, and with everything in it, however deep.
  const light = () => {
    const lit = new Set();
    const add = (id) => {
      if (lit.has(id) || !places.has(id)) return;
      lit.add(id);
      for (const child of children.get(id) ?? []) add(child.id);
    };
    if (over) add(over);
    for (const [id, card] of shown) card.classList.toggle("lit", id !== over && lit.has(id));
    for (const { classList, dataset: { from, to } } of svg.children) {
      classList.toggle("lit", from === over || to === over || (lit.has(from) && lit.has(to)));
    }
  };
  const drawLines = () => {
    svg.replaceChildren(...lines.map((c) => line(...c)));
    light();
  };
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
      const { x, y } = spots.get(id);
      card.style.translate = `${x}px ${y}px`;
    }
    putGroups();
  };
  const move = () => {
    canvas.style.transform = `translate(${at.x}px, ${at.y}px) scale(${at.zoom})`;
  };
  const mark = () => {
    const wanted = search.value.trim().toLowerCase();
    const found = new Set(saved.groups.filter((g) => g.name.toLowerCase().includes(wanted)).flatMap((g) => g.nodes));
    for (const [id, card] of shown) {
      const node = nodes.get(id);
      card.classList.toggle("other", !!wanted && !found.has(id) && !`${node.name} ${node.kind}`.toLowerCase().includes(wanted));
    }
  };
  const setTool = () => {
    const button = box.querySelector("[data-do=group]");
    button.title = selected.size && !drawing ? "Make a group of what is selected" : "Draw a group";
    button.setAttribute("aria-label", button.title);
    button.setAttribute("aria-pressed", String(drawing));
    view.classList.toggle("boxing", drawing);
  };
  const markSelected = () => {
    for (const [id, card] of shown) card.classList.toggle("selected", selected.has(id));
    groupLayer.classList.toggle("can-take", selected.size > 0);
    setTool();
  };
  const draw = () => {
    const focused = document.activeElement?.closest?.(".topology-node")?.dataset.id;
    const was = document.activeElement?.className;
    layout();
    shown = new Map([...places.keys()].map((id) => [id, element(nodes.get(id))]));
    canvas.replaceChildren(groupLayer, svg, ...shown.values());
    drawGroups();
    put();
    drawLines();
    mark();
    selected = new Set([...selected].filter((id) => places.has(id)));
    markSelected();
    if (focused && was) shown.get(focused)?.querySelector(`.${was}`)?.focus({ preventScroll: true });
    for (const button of box.querySelectorAll("[data-arrange]")) {
      button.setAttribute("aria-pressed", String(button.dataset.arrange === saved.arrange));
    }
    empty.hidden = places.size > 0;
    if (!places.size) empty.textContent = nodes.size ? "Every kind is hidden." : "There are no hosts yet.";
  };
  // After a change, everything goes to its new place where one can follow it. What is new comes out
  // of what it is in.
  const glide = (before) => {
    if (calm.matches) return;
    const start = new Map();
    for (const id of places.keys()) {
      let node = nodes.get(id);
      while (node && !before.has(node.id)) node = nodes.get(node.parent);
      start.set(id, before.get(node?.id) ?? places.get(id));
    }
    const began = performance.now();
    const step = (now) => {
      const done = Math.max(0, Math.min(1, (now - began) / 280));
      const part = 1 - (1 - done) ** 3;
      spots = done === 1 ? places : new Map([...places].map(([id, to]) => {
        const at = start.get(id);
        return [id, { x: at.x + (to.x - at.x) * part, y: at.y + (to.y - at.y) * part }];
      }));
      put();
      drawLines();
      if (done < 1) gliding = requestAnimationFrame(step);
    };
    step(began);
  };
  // ``still``: a node that stays where it is in the window.
  const change = (how, still) => {
    const before = new Map(spots);
    how();
    save();
    draw();
    const [a, b] = [before.get(still), places.get(still)];
    if (a && b) {
      const [dx, dy] = [b.x - a.x, b.y - a.y];
      at = { ...at, x: at.x - dx * at.zoom, y: at.y - dy * at.zoom };
      move();
      for (const [id, { x, y }] of before) before.set(id, { x: x + dx, y: y + dy });
    }
    glide(before);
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
        button.setAttribute("aria-pressed", String(!hide));
        change(() => { saved.hidden = hide ? [...saved.hidden, kind] : saved.hidden.filter((k) => k !== kind); });
      });
      return button;
    }));
  };

  // ---------------------------------------------------------------- moving and zooming
  const show = (ids, closest = 1) => {
    if (!ids.length) return;
    const { x, y, width, height } = bounds(ids);
    const [w, h] = [view.clientWidth, view.clientHeight];
    const zoom = Math.max(MIN, Math.min(closest, (w - 40) / width, (h - 40) / height));
    at = { zoom, x: (w - width * zoom) / 2 - x * zoom, y: (h - height * zoom) / 2 - y * zoom };
    move();
  };
  // Moves the view only as far as it takes to see them.
  const reveal = (ids) => {
    const { x, y, width, height } = bounds(ids);
    const by = (start, size, room) => (start < 40 || size > room - 80 ? 40 - start : Math.min(0, room - 40 - start - size));
    at = {
      ...at,
      x: at.x + by(x * at.zoom + at.x, width * at.zoom, view.clientWidth),
      y: at.y + by(y * at.zoom + at.y, height * at.zoom, view.clientHeight),
    };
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
    if (e.ctrlKey || e.metaKey || e.altKey || e.target.matches("input")) return;
    const [dx, dy] = { ArrowLeft: [60, 0], ArrowRight: [-60, 0], ArrowUp: [0, 60], ArrowDown: [0, -60] }[e.key] ?? [0, 0];
    if (dx || dy) {
      at = { ...at, x: at.x + dx, y: at.y + dy };
      move();
    } else if (e.key === "Escape" && drawing) {
      drawing = false;
      setTool();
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
  // Of a selection, only what is selected moves. A node that is dragged alone takes along what is in it.
  const movers = () => {
    if (doing === "nodes" && !selected.has(held)) return new Map([[held, [1, 1]]]);
    const all = doing === "group" ? shownIn(from.group) : [...selected];
    return ownMoves(new Map(all.map((id) => [id, [1, 1]])));
  };

  const rename = (group) => {
    const name = boxes.find(([g]) => g === group)?.[1].querySelector(".group-name");
    if (!name) return;
    const input = el("input", "group-name");
    input.value = group.name;
    input.maxLength = 80;
    input.setAttribute("aria-label", "Name of the group");
    let done = false;
    const finish = (keep) => {
      if (done) return;
      done = true; // removing it is a blur too
      const wanted = input.value.trim();
      if (keep && wanted && wanted !== group.name) {
        group.name = wanted;
        save();
      }
      drawGroups();
      putGroups();
      mark();
    };
    input.addEventListener("keydown", (e) => {
      e.stopPropagation();
      if (e.key !== "Enter" && e.key !== "Escape") return;
      finish(e.key === "Enter");
      view.focus({ preventScroll: true });
    });
    input.addEventListener("blur", () => finish(true));
    name.replaceWith(input);
    input.focus({ preventScroll: true });
    input.select();
  };
  const addGroup = (ids) => {
    const group = { name: "New group", nodes: ids };
    change(() => {
      saved.groups.push(group);
      selected = new Set();
      drawing = false;
      separate(group);
    });
    reveal(ids);
    rename(group);
  };
  // What a drawn box touches, with all that the box around those has in it.
  const drawnGroup = () => {
    const ids = [...selected];
    for (let more = ids; ids.length && more.length;) {
      more = between(ids);
      ids.push(...more);
    }
    if (ids.length) return addGroup(ids);
    drawing = false;
    setTool();
    window.majakka.toast({ message: "There is nothing in that box. Draw it around what belongs together.", level: "warning" });
  };
  groupLayer.addEventListener("click", (e) => {
    const group = groupAt(e.target);
    if (!group) return;
    if (e.target.closest("button.group-name")) rename(group);
    const what = e.target.closest("[data-box]")?.dataset.box;
    if (what === "remove") change(() => { saved.groups = saved.groups.filter((g) => g !== group); });
    if (what === "gather") change(() => gather(group));
    if (what === "take") {
      change(() => {
        group.nodes = [...selected, ...group.nodes.filter((id) => !places.has(id))]; // what is folded stays in it
        selected = new Set();
        separate(group);
      });
    }
    if (what === "gather" || what === "take") reveal(shownIn(group));
  });

  const pointers = new Map();
  let held = null; // the node under the first pointer
  let doing = ""; // what the first pointer does when it is dragged: "nodes", "group", "view" or "box"
  let from = null;
  let moved = false;
  let pinch = null;
  const spread = () => {
    const [a, b] = [...pointers.values()];
    return { size: Math.hypot(a[0] - b[0], a[1] - b[1]), x: (a[0] + b[0]) / 2, y: (a[1] + b[1]) / 2 };
  };
  view.addEventListener("pointerdown", (e) => {
    const middle = e.button === 1;
    if ((e.button && !middle) || (!middle && !space && e.target.closest(".node-fold, [data-box], input"))) return;
    if (!pointers.size) moved = false;
    pointers.set(e.pointerId, inView(e));
    dragging = true;
    if (pointers.size === 1) {
      const [x, y] = inView(e);
      const pan = middle || space;
      const boxed = !pan && drawing;
      held = pan || boxed ? null : e.target.closest(".topology-node")?.dataset.id ?? null;
      // Touch screens have no keys: there, dragging moves the view.
      const group = held || pan || boxed || e.shiftKey ? null : groupAt(e.target);
      doing = held ? "nodes" : group ? "group" : boxed ? "box" : pan || e.pointerType === "touch" ? "view" : "box";
      from = {
        x: e.clientX, y: e.clientY, at: { ...at }, start: [(x - at.x) / at.zoom, (y - at.y) / at.zoom],
        before: e.shiftKey && !boxed ? [...selected] : [], shift: e.shiftKey, own: null, pan, group, boxed,
      };
    } else if (pointers.size === 2) {
      if (from?.own) save();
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
      if (held || from.group) {
        if (!selected.has(held)) select([]);
        from.own = [...movers()].map(([id, by]) => [id, by, moves()[id] ?? [0, 0]]);
      }
    }
    if (doing === "box") drawBox(...inView(e));
    else if (from.own) {
      const [mx, my] = [Math.round(dx / at.zoom), Math.round(dy / at.zoom)];
      for (const [id, [bx, by], [x, y]] of from.own) setMove(id, x + bx * mx, y + by * my);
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
    const drawn = doing === "box" && from?.boxed && moved && e.type === "pointerup";
    if (from?.own) save();
    else if (from && !moved && !from.pan && e.type === "pointerup") { // a click
      if (held && from.shift) select(selected.has(held) ? [...selected].filter((id) => id !== held) : [...selected, held]);
      else if (from.group) select(shownIn(from.group));
      else if (!from.shift && !selected.has(held)) select([]);
    }
    [held, from, pinch, doing] = [null, null, null, ""];
    frame.hidden = true;
    if (pointers.size) return;
    dragging = false;
    view.classList.remove("dragging", "boxing");
    if (drawn) drawnGroup();
    else setTool();
  };
  view.addEventListener("pointerup", release);
  view.addEventListener("pointercancel", release);
  view.addEventListener("mousedown", (e) => { if (e.button === 1) e.preventDefault(); }); // no automatic scrolling
  // The end of a drag is no click on the link that was dragged, and neither is one that selects.
  const noClick = (e) => {
    if (e.detail === 0 && e.type === "click") return; // from the keyboard
    const selects = e.type === "click" && e.shiftKey && e.target.closest(".topology-node") && !e.target.closest(".node-fold");
    if (!moved && !selects && !space && !drawing) return;
    moved = false;
    e.preventDefault();
    e.stopPropagation();
  };
  view.addEventListener("click", noClick, true);
  view.addEventListener("auxclick", noClick, true);
  view.addEventListener("click", (e) => {
    const id = e.target.closest(".node-fold")?.closest(".topology-node").dataset.id;
    if (!id) return;
    change(() => { saved.folds[id] = !isOpen(nodes.get(id)); }, id);
  });
  const setOver = (e) => {
    const id = e.type === "pointerleave" ? null : e.target.closest?.(".topology-node")?.dataset.id ?? null;
    if (id === over) return;
    over = id;
    light();
  };
  view.addEventListener("pointerover", (e) => { if (!dragging) setOver(e); });
  view.addEventListener("pointerleave", (e) => { if (!dragging) setOver(e); });
  view.addEventListener("focusin", setOver);

  box.querySelector(".topology-tools").addEventListener("click", (e) => {
    const what = e.target.closest("[data-do]")?.dataset.do;
    const arrange = e.target.closest("[data-arrange]")?.dataset.arrange;
    if (what === "in") zoomTo(at.zoom * 1.25);
    if (what === "out") zoomTo(at.zoom / 1.25);
    if (what === "reset") {
      saved[MOVED[saved.arrange]] = {};
      if (saved.arrange === "groups") saved.arranged = { folds: { ...saved.folds }, hidden: [...saved.hidden] };
    }
    if (arrange) saved.arrange = arrange;
    if (what === "reset" || arrange) {
      separateAll();
      save();
      draw();
    }
    if (what === "group") {
      if (selected.size && !drawing) addGroup([...selected]);
      else {
        drawing = !drawing;
        setTool();
      }
    }
    if (what === "fit" || what === "reset" || arrange) show([...places.keys()]);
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
    if (dragging || groupLayer.querySelector("input")) return; // the next time
    nodes = new Map(data.nodes.map((n) => [n.id, n]));
    links = data.links;
    if (first) saved = data.view;
    saved.arranged ??= { folds: { ...saved.folds }, hidden: [...saved.hidden] };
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
