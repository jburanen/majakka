// Where the things of the Topology page go: those with many connections among each other end up
// together, in a grid of the shape of the window. Always the same for the same things.
(() => {
  const CELL = [230, 68]; // room for a card
  const FILLED = 0.62; // of the grid. The rest separates groups
  const APART = 90; // what it costs to be next to a card of another group, in pixels of line

  // Numbers that look random and are the same each time.
  const dice = (seed) => () => {
    seed = (seed + 0x6d2b79f5) | 0;
    let t = Math.imul(seed ^ (seed >>> 15), 1 | seed);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };

  // Groups with more connections inside than chance would give: Louvain's method, by modularity.
  const communities = (count, near) => {
    let group = Array.from({ length: count }, (_, i) => i);
    let graph = near.map((all) => new Map(all));
    let own = new Array(count).fill(0); // connections inside of what became one
    for (let level = 0; level < 10; level += 1) {
      const n = graph.length;
      const degree = graph.map((all, i) => own[i] + [...all.values()].reduce((a, b) => a + b, 0));
      const total = degree.reduce((a, b) => a + b, 0);
      if (!total) break;
      const at = Array.from({ length: n }, (_, i) => i);
      const sum = [...degree];
      let moved = false;
      for (let round = 0, again = true; again && round < 20; round += 1) {
        again = false;
        for (let i = 0; i < n; i += 1) {
          const to = new Map([[at[i], 0]]);
          for (const [j, w] of graph[i]) to.set(at[j], (to.get(at[j]) ?? 0) + w);
          sum[at[i]] -= degree[i];
          let best = at[i];
          let gain = to.get(at[i]) - (sum[at[i]] * degree[i]) / total;
          for (const [c, w] of to) {
            const g = w - (sum[c] * degree[i]) / total;
            if (g > gain + 1e-9) [best, gain] = [c, g];
          }
          sum[best] += degree[i];
          if (best !== at[i]) {
            at[i] = best;
            again = moved = true;
          }
        }
      }
      if (!moved) break;
      const names = new Map();
      for (const c of at) if (!names.has(c)) names.set(c, names.size);
      const next = Array.from({ length: names.size }, () => new Map());
      const inside = new Array(names.size).fill(0);
      graph.forEach((all, i) => {
        const a = names.get(at[i]);
        inside[a] += own[i];
        for (const [j, w] of all) {
          const b = names.get(at[j]);
          if (a === b) inside[a] += w;
          else next[a].set(b, (next[a].get(b) ?? 0) + w);
        }
      });
      group = group.map((g) => names.get(at[g]));
      [graph, own] = [next, inside];
    }
    return group;
  };

  // ``ids``, and ``edges`` as [from, to]. ``shape``: width divided by height. Returns id -> {x, y}.
  const arrange = (ids, edges, shape) => {
    const n = ids.length;
    const places = new Map();
    if (!n) return places;
    const number = new Map(ids.map((id, i) => [id, i]));
    const near = ids.map(() => new Map());
    for (const [from, to] of edges) {
      const [a, b] = [number.get(from), number.get(to)];
      if (a === undefined || b === undefined || a === b) continue;
      near[a].set(b, 1);
      near[b].set(a, 1);
    }
    // One of the many connections of a hub says less than one of a few.
    const degree = near.map((all) => all.size);
    near.forEach((all, i) => {
      for (const j of all.keys()) all.set(j, 1 / Math.sqrt(Math.max(degree[i], degree[j])));
    });
    const group = communities(n, near);
    const random = dice(n);

    // First pulled together by their connections and pushed apart by all others, in cells.
    const wide = Math.max(0.4, Math.min(4, shape));
    const cells = n / FILLED;
    const columns = Math.max(1, Math.round(Math.sqrt((cells * wide * CELL[1]) / CELL[0])));
    const rows = Math.max(1, Math.ceil(cells / columns));
    const sizes = new Map();
    for (const g of group) sizes.set(g, (sizes.get(g) ?? 0) + 1);
    const order = new Map([...sizes.keys()].sort((a, b) => sizes.get(b) - sizes.get(a)).map((g, i) => [g, i]));
    const x = ids.map((_, i) => Math.cos(order.get(group[i]) * 2.4) * 5 + random());
    const y = ids.map((_, i) => Math.sin(order.get(group[i]) * 2.4) * 5 + random());
    const rounds = Math.max(30, Math.min(250, Math.round(2e7 / (n * n))));
    for (let round = 0; round < rounds; round += 1) {
      const heat = 2 * (1 - round / rounds) + 0.05;
      const [fx, fy] = [new Float64Array(n), new Float64Array(n)];
      for (let i = 0; i < n; i += 1) {
        for (let j = i + 1; j < n; j += 1) {
          const [dx, dy] = [x[i] - x[j], y[i] - y[j]];
          const push = (group[i] === group[j] ? 1 : 1.6) / (dx * dx + dy * dy + 0.05);
          fx[i] += dx * push;
          fy[i] += dy * push;
          fx[j] -= dx * push;
          fy[j] -= dy * push;
        }
        for (const [j, w] of near[i]) {
          fx[i] -= (x[i] - x[j]) * w;
          fy[i] -= (y[i] - y[j]) * w;
        }
        fx[i] -= x[i] * 0.08;
        fy[i] -= y[i] * 0.08;
      }
      for (let i = 0; i < n; i += 1) {
        const size = Math.hypot(fx[i], fy[i]) || 1;
        x[i] += (fx[i] / size) * Math.min(size, heat);
        y[i] += (fy[i] / size) * Math.min(size, heat);
      }
    }

    // Then into the grid: as many in each column, in their order.
    const cell = new Int32Array(columns * rows).fill(-1);
    const at = new Int32Array(n);
    const sorted = ids.map((_, i) => i).sort((a, b) => x[a] - x[b] || a - b);
    for (let c = 0; c < columns; c += 1) {
      const some = sorted.slice(Math.round((c * n) / columns), Math.round(((c + 1) * n) / columns)).sort((a, b) => y[a] - y[b] || a - b);
      some.forEach((i, k) => {
        at[i] = Math.floor(((k + 0.5) * rows) / some.length) * columns + c;
        cell[at[i]] = i;
      });
    }
    // And then two cells change places while that makes lines shorter, or groups more separate.
    const middle = [((columns - 1) / 2) * CELL[0], ((rows - 1) / 2) * CELL[1]];
    const cost = (i, spot) => {
      const [c, r] = [spot % columns, Math.floor(spot / columns)];
      let sum = 0;
      for (const [j, w] of near[i]) {
        sum += w * Math.hypot((c - (at[j] % columns)) * CELL[0], (r - Math.floor(at[j] / columns)) * CELL[1]);
      }
      const beside = (s) => {
        if (cell[s] >= 0 && cell[s] !== i && group[cell[s]] !== group[i]) sum += APART;
      };
      if (c) beside(spot - 1);
      if (c < columns - 1) beside(spot + 1);
      if (r) beside(spot - columns);
      if (r < rows - 1) beside(spot + columns);
      return sum + 0.03 * Math.hypot(c * CELL[0] - middle[0], r * CELL[1] - middle[1]);
    };
    const swap = (i, j, a, b) => {
      cell[a] = j;
      cell[b] = i;
      at[i] = b;
      if (j >= 0) at[j] = a;
    };
    const tries = Math.min(400_000, n * 2500);
    for (let k = 0; k < tries && cell.length > 1; k += 1) {
      const heat = 60 * (1 - k / tries) ** 2 + 0.01;
      const i = Math.floor(random() * n);
      const a = at[i];
      // Anywhere at first, later mostly close by, or next to something that it is connected to.
      let b = Math.floor(random() * cell.length);
      const friends = near[i].size && random() < 0.6 ? [...near[i].keys()] : null;
      if (friends || random() < k / tries) {
        const from = friends ? at[friends[Math.floor(random() * friends.length)]] : a;
        const c = (from % columns) + Math.round((random() - 0.5) * 4);
        const r = Math.floor(from / columns) + Math.round((random() - 0.5) * 8);
        if (c < 0 || c >= columns || r < 0 || r >= rows) continue;
        b = r * columns + c;
      }
      if (a === b) continue;
      const j = cell[b];
      const before = cost(i, a) + (j >= 0 ? cost(j, b) : 0);
      swap(i, j, a, b);
      const more = cost(i, b) + (j >= 0 ? cost(j, a) : 0) - before;
      if (more > 0 && random() >= Math.exp(-more / heat)) swap(i, j, b, a);
    }
    ids.forEach((id, i) => places.set(id, { x: (at[i] % columns) * CELL[0], y: Math.floor(at[i] / columns) * CELL[1] }));
    return places;
  };

  // Room for ``ids`` that have no place in ``spots`` yet: right below what they are in, on new rows.
  // What is above stays where it is, and what is below moves down, all by the same.
  const makeRoom = (spots, ids, parentOf) => {
    const blocks = new Map(); // what they are in -> those that are new
    for (const id of ids) {
      if (spots.has(id)) continue;
      let above = parentOf(id);
      while (above && !spots.has(above)) above = parentOf(above);
      if (!blocks.has(above || "")) blocks.set(above || "", []);
      blocks.get(above || "").push(id);
    }
    const loose = blocks.get("") ?? [];
    blocks.delete("");
    const rows = new Map();
    for (const [above, all] of blocks) {
      const { x, y } = spots.get(above);
      rows.set(y, [...(rows.get(y) ?? []), { x, all }]);
    }
    const found = new Map(); // id -> [column, row in the block, the y that it belongs to]
    const added = [];
    for (const [y, list] of rows) {
      list.sort((a, b) => a.x - b.x);
      let [free, high] = [-Infinity, 0];
      for (const { x, all } of list) {
        const wide = Math.ceil(Math.sqrt(all.length));
        const start = Math.max(free, Math.round(x / CELL[0]) - Math.floor((wide - 1) / 2));
        all.forEach((id, i) => found.set(id, [start + (i % wide), 1 + Math.floor(i / wide), y]));
        free = start + wide;
        high = Math.max(high, Math.ceil(all.length / wide));
      }
      added.push([y, high * CELL[1]]);
    }
    const down = (y) => added.reduce((sum, [row, height]) => sum + (row < y ? height : 0), 0);
    const places = new Map();
    for (const [id, { x, y }] of spots) places.set(id, { x, y: y + down(y) });
    for (const [id, [c, r, y]] of found) places.set(id, { x: c * CELL[0], y: y + down(y) + r * CELL[1] });
    const bottom = Math.max(-CELL[1], ...[...places.values()].map((p) => p.y)) + CELL[1];
    const wide = Math.ceil(Math.sqrt(loose.length));
    loose.forEach((id, i) => places.set(id, { x: (i % wide) * CELL[0], y: bottom + Math.floor(i / wide) * CELL[1] }));
    return places;
  };

  // ``spots`` (id -> {x, y}) next to each other, in about the order that they have, at the closest
  // free place. ``taken``: what is in the way, as {x, y, width, height}. ``edge``: around them.
  const gather = (spots, taken, edge) => {
    const n = spots.size;
    const columns = Math.ceil(Math.sqrt(n / 2));
    const rows = Math.ceil(n / columns);
    const [width, height] = [columns * CELL[0], rows * CELL[1]];
    const all = [...spots].map(([id, p]) => ({ id, ...p }));
    const [cx, cy] = ["x", "y"].map((k) => all.reduce((sum, p) => sum + p[k], 0) / n);
    const from = [cx - ((columns - 1) * CELL[0]) / 2, cy - ((rows - 1) * CELL[1]) / 2];
    const isFree = (x, y) => taken.every((t) => t.x >= x + width + edge || t.x + t.width <= x - edge
      || t.y >= y + height + edge || t.y + t.height <= y - edge);
    const steps = [];
    for (let i = -60; i <= 60; i += 1) {
      for (let j = -100; j <= 100; j += 1) steps.push([(i * CELL[0]) / 2, (j * CELL[1]) / 2]);
    }
    steps.sort((a, b) => Math.hypot(...a) - Math.hypot(...b));
    const step = steps.find(([x, y]) => isFree(from[0] + x, from[1] + y))
      ?? [0, Math.max(...taken.map((t) => t.y + t.height)) + edge - from[1]];
    const places = new Map();
    all.sort((a, b) => a.y - b.y || a.x - b.x);
    for (let r = 0; r < rows; r += 1) {
      all.slice(r * columns, (r + 1) * columns).sort((a, b) => a.x - b.x).forEach(({ id }, c) => {
        places.set(id, { x: Math.round(from[0] + step[0] + c * CELL[0]), y: Math.round(from[1] + step[1] + r * CELL[1]) });
      });
    }
    return places;
  };

  window.majakka = { ...window.majakka, arrangeGroups: arrange, makeRoom, gather };
})();
