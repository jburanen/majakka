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

  window.majakka = { ...window.majakka, arrangeGroups: arrange };
})();
