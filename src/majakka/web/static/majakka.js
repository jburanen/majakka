// Progressive enhancement only: every page works without this file, except
// resizing the sidebar.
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

  // Majakka's own address: the browser knows it, the server behind a proxy may not.
  for (const input of document.querySelectorAll("[data-browser-origin]")) {
    input.value = window.location.origin;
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
