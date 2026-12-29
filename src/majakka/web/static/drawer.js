// Drawers: forms that slide in over the page from the right, to add or edit one thing.
// A drawer has an address, such as /hosts/web-01/edit, /workflows/new or /drawers/<plugin>/<drawer>?..., which
// returns its contents (web/drawers.py). While it is open, that is in the address of the page as
// ?drawer=..., so a reload, Back and a copied link work. The page behind it is dimmed and locked.
(() => {
  const HEADER = "X-Majakka-Drawer";
  const OWN = /^\/(hosts\/(new|[^/]+\/(details|edit|bootstrap|host-keys|reboot))|workflows\/(new|[^/]+\/edit)|dashboard\/links\/[^/]+)$/;
  const NOTICES = "/notifications";
  const drawer = document.getElementById("drawer");
  const content = document.getElementById("drawer-content");
  const shade = document.getElementById("drawer-shade");
  const behind = [document.getElementById("main"), document.getElementById("sidebar")];
  const csrf = drawer.dataset.csrf;
  const $ = (selector) => drawer.querySelector(selector);
  const form = () => document.getElementById("drawer-form");
  // The Host details drawer has a form for each plugin, and one Save: it sends those that changed.
  const forms = () => [...drawer.querySelectorAll("#drawer-form, form[data-each][data-post]")];
  let now = null; // the address of the drawer that is open
  let opener = null; // the link that opened it
  let pushed = false; // whether opening it added a step to the history
  let stale = false; // something was saved already, before a next step: the page is old
  let was = new Map(); // the fields of each form as they were
  let request = 0;

  // ---------------------------------------------------------------- addresses
  const addressIn = (url) => {
    const { origin, pathname, search, searchParams } = new URL(url, location.href);
    if (origin !== location.origin) return null;
    const given = searchParams.get("drawer");
    if (given) return given.startsWith("/") && !given.startsWith("//") ? given : null;
    if (pathname === NOTICES) return pathname;
    // The details of a host, by its name too, and at the address that they had in each plugin. They have
    // panels: without dashboard.js, on a page that has none itself, the link goes to a page that has it.
    const old = pathname.match(/^\/plugins\/([^/]+)\/hosts\/([^/]+)$/);
    const named = pathname.startsWith("/hosts/named/");
    if ((old || named || /^\/hosts\/[^/]+\/details$/.test(pathname)) && !document.getElementById("dashboard")) return null;
    if (old) return `/hosts/${old[2]}/details?plugin=${old[1]}`;
    return named || OWN.test(pathname) ? pathname + search : null;
  };
  const pageWith = (address) => {
    const url = new URL(location.href);
    if (address) url.searchParams.set("drawer", address);
    else url.searchParams.delete("drawer");
    return url;
  };

  // ---------------------------------------------------------------- changes
  const rowsOf = (list) =>
    [...list.children].map((row) =>
      [...row.querySelectorAll("input")].map((el) => ("kept" in el.dataset ? null : el.value.trim())));
  // The value of every field of a form by its name, and of rows together.
  const valuesOf = (one) => {
    const found = {};
    for (const el of one.elements) {
      const name = el.dataset.field ?? ("files" in el.dataset ? "files" : el.name);
      if (!name || el.type === "hidden" || "switch" in el.dataset || el.closest("[data-rows]")) continue;
      const value = ["checkbox", "radio"].includes(el.type) ? el.checked && el.value : el.value;
      (found[name] ??= []).push(value);
    }
    for (const list of one.querySelectorAll("[data-rows]")) found[list.dataset.rows] = rowsOf(list).filter((r) => r.some((v) => v !== ""));
    if (one.extra) found.extra = one.extra(); // the steps of a workflow, or the links of a panel
    return Object.fromEntries(Object.entries(found).map(([k, v]) => [k, JSON.stringify(v)]));
  };
  const snapshot = () => new Map(forms().map((one) => [one, valuesOf(one)]));
  const changesIn = (one) => {
    const [is, before] = [valuesOf(one), was.get(one) ?? {}];
    return Object.keys(is).filter((k) => is[k] !== before[k]).length;
  };
  const changes = () => forms().reduce((sum, one) => sum + changesIn(one), 0);
  const showChanges = () => {
    const count = changes();
    const place = $("[data-changes]");
    if (place) place.textContent = count ? `${count} unsaved change${count > 1 ? "s" : ""}` : "";
  };

  // ---------------------------------------------------------------- what is shown
  const showParts = () => {
    if (!forms().length) return;
    const chosen = $("[data-switch]:checked")?.value;
    for (const part of drawer.querySelectorAll("[data-shown-for]")) part.hidden = part.dataset.shownFor !== chosen;
    for (const one of forms()) if (one.dataset.plugin) window.majakka.showForm(one);
  };
  const reveal = (el) => {
    const part = el.closest("[data-shown-for]");
    const pick = part && $(`[data-switch][value="${CSS.escape(part.dataset.shownFor)}"]`);
    if (pick && !pick.checked) {
      pick.checked = true;
      showParts();
    }
    for (let fold = el.closest("details"); fold; fold = fold.parentElement.closest("details")) fold.open = true;
  };
  const clearErrors = (within = drawer) => {
    for (const el of within.querySelectorAll(".wrong-text")) el.remove();
    for (const el of within.querySelectorAll(".wrong")) {
      el.classList.remove("wrong");
      el.removeAttribute("aria-invalid");
    }
  };
  const showError = (el, text) => {
    el.classList.add("wrong");
    el.setAttribute("aria-invalid", "true");
    const row = el.closest(".rows > div");
    const message = window.majakka.html("p", "wrong-text", text);
    if (row) row.after(message);
    else (el.closest(".field") ?? el.parentElement).append(message);
  };
  const goTo = (el) => {
    reveal(el);
    el.focus();
    el.scrollIntoView({ block: "nearest" });
  };
  // ActionResult.errors: by the name of a field, of rows, or "ports.1" for the second of the rows.
  // Returns those that have no place.
  const placeErrors = (errors, within) => {
    const lost = [];
    let first = null;
    for (const [name, text] of Object.entries(errors)) {
      const [, list, number] = name.match(/^(.*)\.(\d+)$/) ?? [];
      const rows = within.querySelector(`[data-rows="${CSS.escape(list ?? name)}"]`);
      const filled = rows ? [...rows.children].filter((r) => r.matches("div") && [...r.querySelectorAll("input")].some((i) => i.value.trim() || "kept" in i.dataset)) : [];
      const fields = [...within.querySelectorAll(`[data-field="${CSS.escape(name)}"]`)];
      const el = fields.find((f) => f.checked) ?? fields[0] ?? filled[number ?? 0]?.querySelector("input") ?? rows?.parentElement.querySelector("[data-add-row]");
      if (!el) {
        lost.push(text);
        continue;
      }
      showError(el, text);
      first ??= el;
    }
    if (first) goTo(first);
    return lost;
  };
  const say = (text) => {
    const place = $("[data-said]");
    if (!place) return;
    place.textContent = text;
    place.hidden = !text;
  };
  // Majakka's own forms name the field in front of the message: show those at the field too.
  const placeMessages = () => {
    const labels = [...drawer.querySelectorAll("#drawer-form .field label[for]")];
    let first = null;
    for (const item of drawer.querySelectorAll("[data-answer] .flash.error li")) {
      const [, name, text] = item.textContent.match(/^([^:]{1,60}): (.+)$/s) ?? [];
      const own = labels.find((l) => l.firstChild.textContent.trim().toLowerCase() === name?.toLowerCase().replaceAll("_", " ") && !l.closest("[hidden]"));
      const el = own && document.getElementById(own.htmlFor);
      if (!el) continue;
      showError(el, text.charAt(0).toUpperCase() + text.slice(1));
      first ??= el;
      item.remove();
    }
    for (const box of drawer.querySelectorAll("[data-answer] .flash.error")) if (!box.querySelector("li")) box.remove();
    if (first) goTo(first);
    else $("[data-answer]")?.scrollIntoView({ block: "nearest" });
  };
  const firstInvalid = (fields) => [...fields].find((el) => el.willValidate && !el.checkValidity());

  // The row of the link that opened it, also after its table loads again.
  window.majakka.markOpener = () => {
    for (const row of document.querySelectorAll("tr.in-drawer")) row.classList.remove("in-drawer");
    if (!now || !opener) return;
    if (!opener.isConnected) {
      const href = opener.getAttribute("href");
      opener = document.querySelector(`#main a[href="${CSS.escape(href)}"]`) ?? opener;
    }
    opener.closest("tbody tr")?.classList.add("in-drawer");
  };

  // How wide each kind of drawer was, so that it opens at that width before its contents are there.
  const KINDS = "majakka.drawers";
  const kindOf = (address) => address.split("?")[0].replace(/^\/hosts\/named\/.*/, "/hosts/*/details").replace(/^\/(hosts|workflows)\/[^/]+\/(?=[^/]+$)/, "/$1/*/").replace(/^(\/dashboard\/links)\/.*/, "$1");
  const kinds = () => JSON.parse(localStorage.getItem(KINDS) ?? "{}");
  const showWidth = (key, columns) => {
    const kept = Number(localStorage.getItem(`majakka.drawer.${key}`));
    drawer.style.setProperty("--drawer", kept ? `${kept}px` : `${{ 1: 32, 2: 54, 3: 78 }[columns]}rem`);
  };
  const slideIn = () => {
    drawer.classList.add("open");
    shade.classList.add("open");
    for (const el of behind) el.inert = true;
    window.majakka.markOpener();
  };
  // The drawer without its contents: a spinner, or why they cannot be shown.
  const drawEmpty = (title, message = "") => {
    const { html } = window.majakka;
    const head = html("header", "drawer-head");
    const heading = html("h2", "", title, html("div", "", "", head));
    heading.id = "drawer-title";
    const shut = html("button", "link", "Close", head);
    shut.type = "button";
    shut.dataset.close = "";
    const body = html("div", "drawer-body");
    if (message) html("p", "status failed", message, body).setAttribute("role", "alert");
    else {
      const wait = html("div", "drawer-wait", "", body);
      wait.setAttribute("role", "status");
      wait.setAttribute("aria-label", "Loading");
    }
    content.replaceChildren(head, body);
    slideIn();
    drawer.focus({ preventScroll: true });
  };

  const draw = (html, address) => {
    now = address;
    content.innerHTML = html; // rendered and escaped by the server
    const { key, columns } = $(".drawer-head").dataset;
    showWidth(key, columns);
    localStorage.setItem(KINDS, JSON.stringify({ ...kinds(), [kindOf(address)]: [key, columns] }));
    window.majakka.setUpForms(content);
    window.majakka.localTimes(content);
    window.majakka.arrangeTables?.(content);
    window.majakka.setUpWorkflow();
    window.majakka.setUpLinks();
    window.majakka.setUpIcons(content);
    showParts();
    was = snapshot();
    slideIn();
    if (!drawer.contains(document.activeElement)) drawer.focus({ preventScroll: true });
    // Not on a touch screen: its keyboard would cover the drawer.
    const field = form()?.querySelector("input[type=text]:enabled, input[type=number]:enabled, select:enabled, textarea:enabled");
    if (field && matchMedia("(pointer: fine)").matches) field.focus({ preventScroll: true });
    if (form()) placeMessages();
    document.dispatchEvent(new Event("majakka:drawer")); // dashboard.js loads the panels in it
  };
  const hide = () => {
    now = null;
    request += 1;
    drawer.classList.remove("open");
    shade.classList.remove("open");
    for (const el of behind) el.inert = false;
    window.majakka.markOpener();
    if (opener?.isConnected) opener.focus({ preventScroll: true });
    else if (opener) document.querySelector(`#main a[href="${CSS.escape(opener.getAttribute("href"))}"]`)?.focus({ preventScroll: true });
    opener = null;
    content.replaceChildren();
  };
  const reloadPage = () => {
    history.replaceState(null, "", pageWith(null));
    location.reload();
  };
  const close = () => {
    const back = pushed;
    if (stale) return void reloadPage();
    hide();
    pushed = false;
    if (back) history.back();
    else history.replaceState(null, "", pageWith(null));
  };
  const mayLeave = async () =>
    !now || !changes() ||
    (await window.majakka.ask("Discard your changes? They are not saved yet.", [], [], "Discard")) !== null;
  let asking = false;
  const tryClose = async () => {
    if (asking) return;
    asking = true;
    if (await mayLeave()) close();
    asking = false;
  };

  const failed = (message) => window.majakka.toast({ message, level: "error" });
  // Opens at once, with a spinner until its contents are there: a plugin may have to read them from
  // a host first. Returns whether they are shown.
  const open = async (address, { from = null, history: step = "push" } = {}) => {
    const mine = (request += 1);
    const first = !now;
    if (first) opener = from;
    if (step === "push" && first) {
      history.pushState(null, "", pageWith(address));
      pushed = true;
    } else if (step) history.replaceState(null, "", pageWith(address));
    now = address;
    const title = from?.title || from?.ariaLabel || from?.textContent.trim() || "Loading…";
    const known = kinds()[kindOf(address)];
    if (known) showWidth(...known);
    else if (first) showWidth("", 2);
    drawEmpty(title);
    const failed = (message) => {
      if (mine === request) drawEmpty(title, message);
      return false;
    };
    let response;
    let html;
    try {
      response = await fetch(address, { headers: { [HEADER]: "1" } });
      html = await response.text();
    } catch {
      return failed("This could not be loaded. Majakka may be restarting.");
    }
    if (mine !== request) return false;
    if (!response.headers.has(HEADER)) {
      if (response.redirected) return void location.reload(); // signed out
      return failed(response.status === 403 ? "Your role does not allow this." : "This is not there any more. Reload the page.");
    }
    draw(html, address);
    return true;
  };

  // ---------------------------------------------------------------- opening
  // Whether this is the address of a drawer. It then opens over this page.
  window.majakka.openDrawer = (href, from) => {
    const address = addressIn(href);
    if (address) open(address, { from });
    return Boolean(address);
  };
  document.addEventListener("click", async (e) => {
    const link = e.target instanceof Element ? e.target.closest("a[href]") : null;
    if (!link || e.defaultPrevented || e.button || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey || link.target) return;
    let address = addressIn(link.href);
    if (!address) return;
    e.preventDefault();
    if ("sharedView" in link.dataset) {
      const view = {};
      window.dispatchEvent(new CustomEvent("majakka:view", { detail: view }));
      const url = new URL(address, location.origin);
      for (const [name, value] of Object.entries(view)) url.searchParams.set(name, value);
      address = url.pathname + url.search;
    }
    if (drawer.contains(link) && !(await mayLeave())) return;
    open(address, { from: link });
  });
  window.addEventListener("popstate", async () => {
    const address = addressIn(location.href);
    if (address === now) return;
    const page = location.href;
    if (now && !(await mayLeave())) {
      history.pushState(null, "", pageWith(now));
      pushed = true;
      return;
    }
    if (location.href !== page) return; // went on meanwhile
    pushed = false;
    if (address) open(address, { history: "" });
    else if (stale) location.reload();
    else hide();
  });
  window.addEventListener("beforeunload", (e) => {
    if (now && !leaving && changes()) e.preventDefault();
  });

  // The notifications are open and others came, or some were dismissed in another tab.
  document.addEventListener("majakka:notices", async () => {
    const mine = request;
    if (now !== NOTICES || !$("[data-notices]")) return;
    try {
      const response = await fetch(NOTICES, { headers: { [HEADER]: "1", "X-Majakka-Background": "1" } });
      if (!response.headers.has(HEADER)) return;
      const page = new DOMParser().parseFromString(await response.text(), "text/html");
      if (mine !== request) return;
      const list = $("[data-notices]");
      const focused = document.activeElement?.closest("[data-notice]")?.dataset.notice;
      list.replaceChildren(...page.querySelector("[data-notices]").children);
      window.majakka.localTimes(list);
      if (focused) (list.querySelector(`[data-notice="${focused}"] [data-dismiss]`) ?? drawer).focus({ preventScroll: true });
    } catch {
      // Majakka may be restarting: the next poll tries again.
    }
  });

  // ---------------------------------------------------------------- closing and width
  shade.addEventListener("click", tryClose);
  for (const kind of ["wheel", "touchmove"]) shade.addEventListener(kind, (e) => e.preventDefault(), { passive: false });
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape" || !now || e.defaultPrevented || document.querySelector("dialog[open], :popover-open")) return;
    e.preventDefault();
    tryClose();
  });
  const setWidth = (pixels) => {
    const width = Math.round(Math.max(360, Math.min(pixels, window.innerWidth - 56)));
    drawer.style.setProperty("--drawer", `${width}px`);
    const { key } = $(".drawer-head").dataset;
    if (key) localStorage.setItem(`majakka.drawer.${key}`, width);
  };
  const edge = $(".drawer-edge");
  edge.addEventListener("pointerdown", (e) => {
    if (e.button) return;
    e.preventDefault();
    edge.setPointerCapture(e.pointerId);
    drawer.classList.add("sizing");
    const offset = e.clientX - drawer.getBoundingClientRect().left;
    const move = (at) => setWidth(window.innerWidth - at.clientX + offset);
    const stop = () => {
      drawer.classList.remove("sizing");
      edge.removeEventListener("pointermove", move);
    };
    edge.addEventListener("pointermove", move);
    edge.addEventListener("lostpointercapture", stop, { once: true });
  });
  edge.addEventListener("keydown", (e) => {
    const step = { ArrowLeft: 40, ArrowRight: -40 }[e.key];
    if (!step) return;
    e.preventDefault();
    setWidth(drawer.offsetWidth + step);
  });

  // ---------------------------------------------------------------- fields
  drawer.addEventListener("input", (e) => {
    if (e.target.closest(".panel")) return; // dashboard.js
    delete e.target.dataset.kept;
    const field = e.target.closest(".rows, .field");
    if (field) clearErrors(field);
    say("");
    showParts();
    showChanges();
  });
  drawer.addEventListener("change", () => {
    showParts();
    showChanges();
  });
  drawer.addEventListener("click", (e) => {
    const button = e.target.closest("button");
    if (!button || button.closest(".panel")) return;
    if ("close" in button.dataset) tryClose();
    else if ("saveEach" in button.dataset) saveEach(button);
    else if ("addRow" in button.dataset) {
      const place = button.parentElement;
      const list = place.querySelector("[data-rows]");
      clearErrors(place);
      list.append(place.querySelector("template").content.cloneNode(true));
      list.lastElementChild.querySelector("input").focus();
    } else if ("removeRow" in button.dataset) {
      const list = button.closest("[data-rows]");
      clearErrors(list.parentElement);
      button.closest("[data-rows] > div").remove();
      (list.lastElementChild?.querySelector("input") ?? list.parentElement.querySelector("[data-add-row]")).focus();
      showChanges();
    } else if ("alone" in button.dataset) act(button, {});
  });
  // Enter in a row adds the next one, and does not save.
  drawer.addEventListener("keydown", (e) => {
    if (e.key !== "Enter" || !e.target.matches(".rows input")) return;
    e.preventDefault();
    if (e.target.value.trim()) e.target.closest(".field").querySelector("[data-add-row]").click();
  });

  // ---------------------------------------------------------------- saving
  let leaving = false; // it was saved: no question about changes
  const busy = (button, on) => {
    button.ariaBusy = on ? "true" : null;
    for (const b of drawer.querySelectorAll(".drawer-foot button")) {
      if (on && !b.disabled) {
        b.disabled = true;
        b.dataset.held = "";
      } else if (!on && "held" in b.dataset) {
        b.disabled = false;
        delete b.dataset.held;
      }
    }
  };
  const signedOut = (response) => {
    if (response.redirected) location.reload();
    return response.redirected;
  };
  // What a form of a plugin sends.
  const fieldsOf = (sent) => {
    const fields = {};
    for (const el of sent.querySelectorAll("[data-field]:enabled")) {
      if (el.type === "radio" && !el.checked) continue;
      fields[el.dataset.field] = el.type === "checkbox" ? String(el.checked) : el.value;
    }
    for (const list of sent.querySelectorAll("[data-rows]")) {
      fields[list.dataset.rows] = JSON.stringify(rowsOf(list).filter((r) => r.some((v) => v !== "")));
    }
    return fields;
  };
  const filesOf = (sent) => [...(sent.querySelector("[data-files]:enabled")?.files ?? [])];
  // Whether everything can be sent. If not, says it at the first field that is wrong.
  const isValid = (sent) => {
    const wrong = firstInvalid(sent.elements);
    if (!wrong) return true;
    clearErrors();
    showError(wrong, wrong.validity.valueMissing ? "Fill this in." : wrong.validationMessage);
    goTo(wrong);
    return false;
  };
  const dataWith = (files) => {
    const data = new FormData();
    data.set("csrf", csrf);
    for (const file of files) data.append("files", file, file.name);
    return data;
  };
  // The panels of a plugin load again, as after a job.
  const reloadPanels = (plugin) => document.dispatchEvent(new CustomEvent("majakka:live", { detail: { topic: "plugin", id: plugin } }));
  // The settings that plugins have for a host: one after the other, until one is refused. Those that
  // are saved by then are not sent again.
  const saveEach = async (button) => {
    if (drawer.querySelector(".drawer-foot [aria-busy=true]")) return;
    // DrawerContent.confirm: also what is only confirmed, where the user can see it.
    const confirms = (one) => "confirmShown" in one.dataset && !one.closest("details:not([open])");
    const changed = forms().filter((one) => changesIn(one) || confirms(one));
    if (!changed.every(isValid)) return;
    if (!changed.length) return void close();
    const address = now;
    clearErrors();
    say("");
    for (const one of changed) {
      const params = { ...JSON.parse(one.dataset.params), ...fieldsOf(one) };
      const result = await window.majakka.sendAction(one.dataset.post, dataWith(filesOf(one)), params, {
        start: () => busy(button, true),
        stop: () => busy(button, false),
        left: signedOut,
      });
      if (result?.ok) reloadPanels(one.dataset.plugin);
      if (now !== address) return void (result?.toast && window.majakka.toast(result.toast)); // closed meanwhile
      if (!result?.ok) {
        busy(button, false);
        if (!result) return; // a question was answered with no
        const lost = placeErrors(result.errors ?? {}, one);
        say([`${one.dataset.name}:`, result.message, ...lost].filter(Boolean).join(" "));
        showChanges();
        return;
      }
      window.majakka.toast(result.toast);
      was.set(one, valuesOf(one));
      delete one.dataset.confirmShown;
    }
    busy(button, false);
    close();
  };
  // A button of a plugin's drawer.
  const act = async (button, fields, files = []) => {
    const { action, confirm: question } = button.dataset;
    if (question && (await window.majakka.ask(question)) === null) return;
    const { post, plugin } = form().dataset;
    const address = now;
    const data = dataWith(files);
    clearErrors();
    say("");
    const params = { ...JSON.parse(button.dataset.params), ...fields };
    const result = await window.majakka.sendAction(post + action, data, params, {
      start: () => busy(button, true),
      stop: () => busy(button, false),
      left: signedOut,
    });
    busy(button, false);
    if (!result) return;
    if (now !== address) return void (result.toast && window.majakka.toast(result.toast)); // closed meanwhile
    if (!result.ok) {
      const lost = placeErrors(result.errors ?? {}, form());
      say([result.message, ...lost].filter(Boolean).join(" "));
      return;
    }
    leaving = true;
    if (result.href && addressIn(result.href)) {
      window.majakka.toast(result.toast);
      await open(addressIn(result.href));
      leaving = false;
      return;
    }
    if (result.href) {
      history.replaceState(null, "", pageWith(null));
      location.assign(result.href);
      return;
    }
    window.majakka.toast(result.toast);
    close();
    leaving = false;
    reloadPanels(plugin);
  };
  // A form of Majakka itself: the answer is the next step, the same form with what is wrong, or
  // that it is done.
  const send = async (sent, button) => {
    const address = now;
    const data = new FormData(sent, button);
    clearErrors();
    if (button) busy(button, true);
    let response;
    let html = "";
    let answer = null;
    try {
      response = await fetch(sent.action, { method: "POST", body: data, headers: { [HEADER]: "1" } });
      if (signedOut(response)) return;
      if (response.headers.has(HEADER)) html = await response.text();
      else if (response.ok) answer = await response.json();
    } catch {
      // see below
    }
    if (button) busy(button, false);
    if (now !== address) return;
    if (answer?.done) {
      leaving = true;
      reloadPage();
    } else if (answer?.drawer) {
      stale = true;
      for (const message of answer.messages) window.majakka.toast(message);
      if (!(await open(answer.drawer))) reloadPage();
    } else if (html && response.status === 400) {
      // Only what is wrong: what was typed stays, also passwords.
      const page = new DOMParser().parseFromString(html, "text/html");
      $("[data-answer]").innerHTML = page.querySelector("[data-answer]").innerHTML;
      placeMessages();
    } else if (html) {
      stale = true;
      draw(html, address);
    } else failed("The request failed. Reload the page and try again.");
  };
  drawer.addEventListener("submit", (e) => {
    if (e.defaultPrevented) return; // a question was answered with no
    e.preventDefault();
    const sent = e.target;
    if ("each" in sent.dataset) return void saveEach($("[data-save-each]")); // Enter in a field
    const button = e.submitter ?? $(`.drawer-foot [type=submit]`);
    if (drawer.querySelector("[aria-busy=true]")) return;
    if (!isValid(sent)) return;
    if (!sent.dataset.plugin) return void send(sent, button);
    act(button, fieldsOf(sent), filesOf(sent));
  });

  const asked = new URL(location.href).searchParams.get("drawer") && addressIn(location.href);
  if (asked) open(asked, { history: "" });
})();
