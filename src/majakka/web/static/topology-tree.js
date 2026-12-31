// Where the things of the Topology page go in columns and in rows: each at the middle of what is in
// it, which is on as many lines as it takes to fill the window. How they are divided into lines is
// decided once, in a plan. After that, opening or hiding something never moves others to another line.
// "Along" is the direction of a line, and "across" the one from a thing to what is in it.
(() => {
  const CARD = [200, 44];
  const SIZES = {
    rows: { along: 230, across: 64, head: 96, gaps: [20, 34] },
    columns: { along: 64, across: 230, head: 270, gaps: [16, 40] },
  };
  const SHAPES = [0.25, 0.5, 1, 1.5, 2.3, 4, 8]; // to try, as width divided by height

  // Blocks next to each other, on lines that are centered.
  const flow = (lines) => {
    const all = lines.filter((line) => line.length).map((line) => ({
      line,
      along: line.reduce((sum, b) => sum + b.along, 0),
      across: Math.max(...line.map((b) => b.across)),
    }));
    const along = Math.max(0, ...all.map((l) => l.along));
    return {
      along,
      across: all.reduce((sum, l) => sum + l.across, 0),
      put: (a, c) => {
        for (const l of all) {
          let at = a + (along - l.along) / 2;
          for (const block of l.line) {
            block.put(at, c);
            at += block.along;
          }
          c += l.across;
        }
      },
    };
  };
  const split = (list, wide) => Array.from({ length: Math.ceil(list.length / wide) }, (_, i) => list.slice(i * wide, (i + 1) * wide));

  // ``roots``: ids. ``below(id)``: those that are shown in it. ``networks(id)``: the interfaces of a
  // host that is in nothing, as lists: the closest first. They go on the other side of it.
  const build = (mode, { roots, below, networks }, plan, spots) => {
    const size = SIZES[mode];
    const [gapAlong, gapAcross] = size.gaps;
    const shapeOf = (block, shape) => {
      const [w, h] = mode === "rows" ? [block.along, block.across] : [block.across, block.along];
      return Math.max(w / shape, h) + (w + h) / 1000; // how small it has to be drawn. Then, the smaller one
    };
    const card = (id) => ({
      along: size.along,
      across: size.across,
      put: (a, c) => {
        const middle = a + size.along / 2;
        spots.set(id, mode === "rows" ? { x: middle - CARD[0] / 2, y: c } : { x: c, y: middle - CARD[1] / 2 });
      },
    });

    // The lines for what is in ``id``: those with something in them, the largest first, and all others
    // in a grid that is like one of them.
    const decide = (blocks, shape, isTop) => {
      const large = [...blocks].filter(([, b]) => b.large).sort((a, b) => b[1].across - a[1].across);
      const small = [...blocks].filter(([, b]) => !b.large).map(([id]) => id);
      const wides = small.length ? new Set([1, 2, 3, 4, 5, 6, 8, 10, 12, 16, 20, 30, small.length].filter((n) => n <= small.length)) : [0];
      let best = null;
      for (const wide of wides) {
        const items = large.map(([id, b]) => [id, b]);
        if (wide) items.push([null, { along: wide * size.along, across: Math.ceil(small.length / wide) * size.across }]);
        const total = items.reduce((sum, [, b]) => sum + b.along, 0);
        const widest = Math.max(...items.map(([, b]) => b.along));
        for (let count = 1; count <= Math.min(items.length, 8); count += 1) {
          const limit = Math.max(widest, (total / count) * (count > 1 ? 1.1 : 1)) + 1;
          const lines = [[]];
          let used = 0;
          for (const item of items) {
            if (used + item[1].along > limit) {
              lines.push([]);
              used = 0;
            }
            lines.at(-1).push(item);
            used += item[1].along;
          }
          const score = shapeOf(flow(lines.map((line) => line.map(([, b]) => b))), shape);
          if (!best || score < best.score) best = { score, wide, lines: lines.map((line) => line.map(([id]) => id)) };
        }
      }
      // A line with only the grid goes first: many short connections, and only a few long ones past it.
      // Hosts that are in nothing have no connections.
      if (!isTop) best.lines.sort((a, b) => Number(b.length === 1 && b[0] === null) - Number(a.length === 1 && a[0] === null));
      return { lines: best.lines, wide: best.wide || 4, grid: best.wide ? split(small, best.wide) : [] };
    };
    const inside = (key, ids, depth) => {
      const blocks = new Map(ids.map((id) => [id, block(id, depth)]));
      let lines = plan.nodes.get(key);
      if (!lines) {
        lines = decide(blocks, plan.shapes[Math.min(depth, 2)], !depth);
        plan.nodes.set(key, lines);
      }
      // What was not there yet goes to the end of the grid.
      const known = new Set([...lines.lines.flat(), ...lines.grid.flat()]);
      for (const id of ids) {
        if (known.has(id)) continue;
        if (!lines.grid.length && !known.has(null)) lines.lines.push([null]);
        known.add(null);
        if (lines.grid.length && lines.grid.at(-1).length < lines.wide) lines.grid.at(-1).push(id);
        else lines.grid.push([id]);
      }
      const shown = (line) => line.filter((id) => blocks.has(id)).map((id) => blocks.get(id));
      const grid = flow(lines.grid.map(shown));
      return flow(lines.lines.map((line) => line.flatMap((id) => (id === null ? (grid.along ? [grid] : []) : shown([id])))));
    };
    const block = (id, depth) => {
      const ids = below(id);
      const nets = depth ? [] : networks(id);
      if (!ids.length && !nets.length) return card(id);
      const content = ids.length ? inside(id, ids, depth + 1) : { along: 0, across: 0, put: () => {} };
      if (nets.length && !plan.wides.has(id)) plan.wides.set(id, Math.max(4, Math.floor(content.along / size.along)));
      const sides = nets.map((list) => flow(split(list, plan.wides.get(id)).map((line) => line.map(card)))).reverse();
      const between = size.head - size.across; // so that lines have room
      const before = sides.reduce((sum, s) => sum + s.across + between, 0);
      const along = Math.max(size.along, content.along, ...sides.map((s) => s.along)) + gapAlong;
      return {
        along,
        across: before + (ids.length ? size.head + content.across : size.across) + gapAcross,
        large: true,
        put: (a, c) => {
          for (const side of sides) {
            side.put(a + (along - side.along) / 2, c);
            c += side.across + between;
          }
          card(id).put(a + (along - size.along) / 2, c);
          content.put(a + (along - content.along) / 2, c + size.head);
        },
      };
    };
    const all = inside("", roots, 0);
    return { all, score: shapeOf(all, plan.shapes[0]) };
  };

  // For a window of this shape: the one of all plans in which everything can be drawn the largest.
  const planTree = (mode, tree, shape) => {
    let best = null;
    for (const outer of [...SHAPES, shape]) {
      for (const inner of SHAPES) {
        const plan = { nodes: new Map(), wides: new Map(), shapes: [shape, outer, inner] };
        const { score } = build(mode, tree, plan, new Map());
        if (!best || score < best.score) best = { score, plan };
      }
    }
    return best.plan;
  };
  const placeTree = (mode, tree, plan) => {
    const spots = new Map();
    if (tree.roots.length) build(mode, tree, plan, spots).all.put(0, 0);
    return spots;
  };
  window.majakka = { ...window.majakka, planTree, placeTree };
})();
