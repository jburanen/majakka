// Maps: the Map panel (on the Map page and the dashboard) and the small map of a host's location in
// the host form. Leaflet is loaded only when a page has one. Names come from hosts: they are
// always set as text, never as HTML.
(() => {
  const version = document.currentScript?.src.split("?")[1] ?? "";
  const REFRESH = 60_000;
  let leaflet = null;
  const loadLeaflet = () => {
    leaflet ??= new Promise((resolve, reject) => {
      const css = document.createElement("link");
      css.rel = "stylesheet";
      css.href = `/static/vendor/leaflet/leaflet.css?${version}`;
      document.head.append(css);
      const script = document.createElement("script");
      script.src = `/static/vendor/leaflet/leaflet.js?${version}`;
      script.onload = () => resolve(window.L);
      script.onerror = reject;
      document.head.append(script);
    });
    return leaflet;
  };
  const el = (tag, className, text) => {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text != null) node.textContent = text;
    return node;
  };
  // Maps show roughly where hosts are, by region, not to find them in a building: little detail,
  // which also means few tiles. Outlines are simplified to a few kilometres: no closer than this.
  const MAX_ZOOM = { tiles: 12, outlines: 7 };
  const ZOOM = 6; // a state or so around one place
  let outlines = null;
  const loadOutlines = () => (outlines ??= fetch(`/static/map/outlines.json?${version}`).then((r) => r.json()));
  // What is below the hosts: the tiles of a tile server, or the outlines that come with Majakka.
  const basemap = async (L, map, data) => {
    const style = data.style === "outlines" ? "outlines" : "tiles";
    const key = style === "outlines" ? style : data.tiles;
    if (map._majakkaBase === key) return;
    map._majakkaBase = key;
    if (map._majakkaLayer) map.removeLayer(map._majakkaLayer);
    map.getContainer().classList.toggle("outlines", style === "outlines");
    map.setMaxZoom(MAX_ZOOM[style]);
    let layer;
    if (style === "outlines") {
      const shapes = await loadOutlines();
      if (map._majakkaBase !== key) return; // changed meanwhile
      layer = L.geoJSON(shapes, {
        pane: "outlines",
        interactive: false,
        attribution: data.attribution,
        style: (f) => ({ className: f.properties.k === "state" ? "map-state" : "map-country" }),
      });
    } else {
      // Tile servers such as OpenStreetMap's ask who is using them: these requests send the origin of
      // Majakka as Referer (never the path), though its pages otherwise send none elsewhere. And only
      // one ring of tiles around the view is kept, to load as few as possible.
      layer = L.tileLayer(data.tiles, {
        maxZoom: MAX_ZOOM.tiles,
        attribution: data.attribution,
        keepBuffer: 1,
        referrerPolicy: "strict-origin-when-cross-origin",
      });
    }
    map._majakkaLayer = layer.addTo(map);
  };
  const newMap = (L, box, options = {}) => {
    const map = L.map(box, { worldCopyJump: true, minZoom: 2, maxZoom: MAX_ZOOM.tiles, ...options });
    map.attributionControl.setPrefix(false);
    map.createPane("outlines").style.zIndex = 250; // above tiles, below the hosts
    // Panels change size when they are resized, moved or the window is.
    new ResizeObserver(() => map.invalidateSize()).observe(box);
    return map;
  };

  // ------------------------------------------------------------------ the Map panel
  const STATUS = { up: "ok", down: "bad", unknown: "unknown" };
  const PING = { up: "Answers to a ping", down: "No answer to a ping", "": "Not pinged" };
  const marker = (L, place) => {
    const icon = L.divIcon({
      className: "",
      html: `<span class="map-marker ${STATUS[place.status] ?? "unknown"}"></span>`,
      iconSize: [28, 28],
      iconAnchor: [14, 14],
      popupAnchor: [0, -12],
    });
    const m = L.marker([place.lat, place.lon], { icon, title: place.label, keyboard: true });
    m.on("add", () => {
      const span = m.getElement()?.querySelector(".map-marker");
      if (span) span.textContent = String(place.hosts.length);
    });
    const popup = el("div", "map-popup");
    popup.append(el("strong", "", place.label));
    const list = el("ul");
    for (const h of place.hosts) {
      const item = el("li");
      const dot = el("span", `dot ${STATUS[h.ping] ?? "unknown"}`);
      dot.title = PING[h.ping] ?? PING[""];
      item.append(dot, " ");
      if (h.href) {
        const a = el("a", "", h.name);
        a.href = h.href;
        item.append(a);
      } else item.append(h.name);
      list.append(item);
    }
    popup.append(list);
    m.bindPopup(popup);
    return m;
  };
  const drawPanel = async (box) => {
    const L = await loadLeaflet();
    const map = newMap(L, box, { zoomSnap: 0.5 });
    const layer = L.layerGroup().addTo(map);
    const note = L.control({ position: "bottomleft" });
    note.onAdd = () => el("div", "map-note");
    note.addTo(map);
    let first = true;
    const refresh = async () => {
      let data;
      try {
        const response = await fetch(box.dataset.places);
        if (!response.ok || response.redirected) throw new Error(`HTTP ${response.status}`);
        data = await response.json();
      } catch {
        note.getContainer().textContent = "The hosts could not be loaded.";
        return;
      }
      basemap(L, map, data);
      layer.clearLayers();
      for (const place of data.places) layer.addLayer(marker(L, place));
      const unplaced = data.unplaced
        ? `${data.unplaced} host${data.unplaced === 1 ? " has a location" : "s have locations"} that Majakka cannot place.`
        : "";
      const empty = data.places.length ? "" : "No host has a location yet. Add one under Metadata when you edit a host.";
      note.getContainer().textContent = [empty, unplaced].filter(Boolean).join(" ");
      note.getContainer().hidden = !note.getContainer().textContent;
      // Only the first time: after that, the user's own view stays.
      if (first) {
        first = false;
        const points = data.places.map((p) => [p.lat, p.lon]);
        if (points.length > 1) map.fitBounds(points, { padding: [30, 30], maxZoom: ZOOM });
        else if (points.length) map.setView(points[0], ZOOM);
        else map.setView([39.5, -98.35], 3); // the contiguous US
      }
    };
    await refresh();
    setInterval(() => document.hidden || refresh(), REFRESH);
  };

  // ------------------------------------------------------------------ the host form
  const drawLocation = (input) => {
    const help = document.getElementById(input.getAttribute("aria-describedby"));
    const holder = document.querySelector("[data-location-map]");
    if (!help || !holder) return;
    let map = null;
    let pin = null;
    let asked = 0;
    const placeholder = (text) => {
      holder.replaceChildren(...(text ? [el("div", "map-placeholder", text)] : []));
      map = pin = null;
    };
    const show = async () => {
      const text = input.value.trim();
      const request = ++asked;
      let data = { kind: "" };
      if (text) {
        try {
          const response = await fetch(`/map/locate?text=${encodeURIComponent(text)}`);
          if (response.ok && !response.redirected) data = await response.json();
        } catch {
          return;
        }
      }
      if (request !== asked) return;
      for (const li of help.querySelectorAll("[data-kind]")) li.classList.toggle("match", li.dataset.kind === data.kind);
      if (data.lat == null) {
        const known = data.kind && data.kind !== "text";
        placeholder(known ? `Majakka does not know where ${text} is.` : "");
        return;
      }
      const L = await loadLeaflet();
      if (request !== asked) return;
      if (!map) {
        holder.replaceChildren();
        const box = el("div", "host-map mini");
        box.setAttribute("role", "img");
        holder.append(box);
        map = newMap(L, box, { scrollWheelZoom: false });
      }
      holder.querySelector(".host-map").setAttribute("aria-label", `Map of ${data.name || text}`);
      basemap(L, map, data);
      const at = [data.lat, data.lon];
      const zoom = ZOOM;
      // The same point, as while "Minneapolis, M" becomes "Minneapolis, MN": no new tiles.
      if (pin && pin.getLatLng().equals(at) && map.getZoom() === zoom) return;
      if (pin) pin.setLatLng(at);
      else pin = L.circleMarker(at, { radius: 7, className: "map-pin" }).addTo(map);
      pin.unbindTooltip();
      if (data.name) pin.bindTooltip(data.name);
      map.setView(at, zoom);
    };
    let timer = 0;
    input.addEventListener("input", () => {
      clearTimeout(timer);
      timer = setTimeout(show, 300);
    });
    show();
  };

  // The map of the Map page reaches the bottom of the window, without a scrollbar.
  const fitWindow = (box) => {
    const fit = () => {
      const below = parseFloat(getComputedStyle(document.getElementById("main") ?? document.body).paddingBottom) || 0;
      const top = box.getBoundingClientRect().top + window.scrollY;
      box.style.height = `${Math.max(240, window.innerHeight - top - below)}px`;
    };
    fit();
    window.addEventListener("resize", fit);
  };
  const start = (root) => {
    const location = root.querySelector("input[data-locate]:not([data-ready])");
    if (location) {
      location.dataset.ready = "";
      drawLocation(location);
    }
    for (const box of root.querySelectorAll(".host-map[data-places]:not([data-ready])")) {
      box.dataset.ready = "";
      if (box.classList.contains("full")) fitWindow(box);
      drawPanel(box);
    }
  };
  document.addEventListener("DOMContentLoaded", () => {
    start(document);
    // Panels added while customizing the dashboard, and the form of a host in its drawer.
    new MutationObserver((changes) => {
      for (const c of changes) for (const n of c.addedNodes) if (n instanceof Element) start(n.parentElement ?? n);
    }).observe(document.body, { childList: true, subtree: true });
  });
})();
