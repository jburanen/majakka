// The search over everything, in its drawer (search.html). What the user types goes to Majakka only,
// also for the documentation. drawer.js opens it, also with Ctrl+K and /.
(() => {
  const DELAY = 150;
  let timer = null;
  let run = 0;
  const $ = (id) => document.getElementById(id);
  const links = () => [...document.querySelectorAll("#search .search-groups a")];

  // Returns when the results of Majakka itself are there. ``all`` also waits for the documentation.
  let all = Promise.resolve();
  const search = async (text) => {
    const mine = (run += 1);
    if (!$("search")) return; // closed meanwhile
    const typed = text.trim();
    const places = [["/search/results", $("search-here")], ["/search/docs", $("search-docs")]];
    $("search-hint").hidden = typed.length >= 2;
    $("search-none").hidden = true;
    if (typed.length < 2) return void places.forEach(([, place]) => place.replaceChildren());
    let problem = false;
    const asked = places.map(async ([address, place]) => {
      place.ariaBusy = "true";
      let html = "";
      try {
        const answer = await fetch(`${address}?${new URLSearchParams({ q: typed })}`);
        if (!answer.ok || answer.redirected) throw new Error(answer.status);
        html = await answer.text();
      } catch {
        problem = true;
      }
      if (mine !== run || !place.isConnected) return;
      place.innerHTML = html; // rendered and escaped by the server
      place.ariaBusy = null;
    });
    all = Promise.all(asked).then(() => finish(mine, problem, typed));
    await asked[0];
  };
  const finish = (mine, problem, typed) => {
    const none = $("search-none");
    if (mine !== run || !none) return;
    none.hidden = !problem && links().length > 0;
    none.textContent = problem ? "Majakka could not search everything. Try again." : `Nothing found for “${typed}”.`;
  };

  document.addEventListener("majakka:drawer", () => {
    clearTimeout(timer);
    run += 1;
    $("search-text")?.focus({ preventScroll: true });
  });
  document.addEventListener("input", (e) => {
    if (e.target.id !== "search-text") return;
    clearTimeout(timer);
    timer = setTimeout(() => search(e.target.value), DELAY);
  });
  document.addEventListener("keydown", async (e) => {
    const box = $("search");
    if (!box?.contains(e.target) || e.isComposing) return;
    const field = $("search-text");
    if (e.key === "Enter" && e.target === field) {
      e.preventDefault();
      // What is there may be for what was typed before.
      clearTimeout(timer);
      const typed = field.value;
      await search(typed);
      if (!links().length) await all;
      if (field.isConnected && field.value === typed) links()[0]?.click();
      return;
    }
    const step = { ArrowDown: 1, ArrowUp: -1 }[e.key];
    if (!step) return;
    e.preventDefault();
    const stops = [field, ...links()];
    stops[Math.max(0, Math.min(stops.length - 1, stops.indexOf(e.target) + step))]?.focus();
  });
})();
