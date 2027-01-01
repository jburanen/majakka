// Uploads that go straight to the server of a plugin (InputField.direct), and not through Majakka. Majakka gives an
// address and a ticket for each file, the browser sends it there, and Majakka tells the plugin how it ended.
// See web/direct_uploads.py. dashboard.js and drawer.js call majakka.sendDirect() in place of sendAction().
(() => {
  const FAILED = "The request failed. Reload the page and try again.";
  const running = new Map(); // the .upload control -> its job
  const pause = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

  const UNITS = ["bytes", "KiB", "MiB", "GiB", "TiB"];
  const amount = (sent, total) => {
    const unit = Math.min(UNITS.length - 1, Math.floor(Math.log2(Math.max(total, 1)) / 10));
    const number = window.majakka.numberFormat({ maximumFractionDigits: unit > 1 ? 1 : 0 });
    return `${number.format(sent / 1024 ** unit)} of ${number.format(total / 1024 ** unit)} ${UNITS[unit]}`;
  };

  const formOf = (fields) => {
    const form = new FormData();
    for (const [name, value] of Object.entries(fields)) form.set(name, value);
    return form;
  };
  // To Majakka. Returns its answer, or null if the user is signed out.
  const ask = async (job, address, fields) => {
    try {
      // keepalive: it is sent too if the page is closed right now.
      const response = await fetch(address, { method: "POST", body: formOf({ csrf: job.csrf, ...fields }), keepalive: "problem" in fields });
      if (response.redirected) {
        running.delete(job.box); // no question about leaving the page
        job.left(response);
        return null;
      }
      if (response.ok) return await response.json();
    } catch {
      // see below
    }
    return { ok: false, message: FAILED, toast: { message: FAILED, level: "error", persistent: true } };
  };
  // Once for each ticket.
  const end = (job, how) => {
    const address = job.ends;
    job.ends = null;
    return address ? ask(job, address, how) : null;
  };

  // Sends the file. Returns how that went, as Majakka wants to know it: {problem: ""} if all is well.
  const put = async (job, { address, ticket }, file, progress) => {
    let blocked = false; // by the Content-Security-Policy of this page
    const refuse = (e) => (blocked ||= e.effectiveDirective === "connect-src");
    document.addEventListener("securitypolicyviolation", refuse);
    try {
      const status = await new Promise((resolve) => {
        const request = new XMLHttpRequest(); // fetch() cannot say how much was sent
        job.abort = () => request.abort();
        request.open("PUT", address);
        request.withCredentials = false; // no cookies
        request.setRequestHeader("Authorization", ticket);
        request.setRequestHeader("Content-Type", "application/octet-stream");
        request.upload.addEventListener("progress", (e) => progress(e.loaded));
        request.addEventListener("loadend", () => resolve(request.status));
        request.send(file);
      });
      job.abort = null;
      if (job.cancelled) return { problem: "cancelled" };
      if (status >= 200 && status < 300) return { problem: "" };
      if (status) return { problem: "refused", status };
      await pause(100); // the event of the policy comes after that of the request
      if (blocked) return { problem: "outdated" };
      try {
        await file.slice(0, 1).arrayBuffer();
      } catch {
        return { problem: "unreadable" };
      }
      // Browsers do not say why it failed. Whether anything there answers is a start: Majakka finds out the rest.
      let reached = true;
      try {
        const look = { mode: "no-cors", credentials: "omit", cache: "no-store", signal: AbortSignal.timeout(10000) };
        await fetch(new URL("/favicon.ico", address), look);
      } catch {
        await pause(100);
        reached = blocked; // it answered, and sent the browser on to somewhere else
      }
      return job.cancelled ? { problem: "cancelled" } : { problem: "unknown", reached };
    } finally {
      document.removeEventListener("securitypolicyviolation", refuse);
    }
  };

  // ``address``: of the action. ``start`` and ``stop`` are called around it, and ``left`` if the user is signed out, as
  // for sendAction(). Returns what the plugin said about the last file, or what went wrong, or null if it was cancelled.
  window.majakka.sendDirect = async (address, input, csrf, params, { start, stop, left }) => {
    const box = input.closest(".upload");
    const place = box.querySelector(".upload-progress");
    const bar = place.querySelector("progress");
    const text = place.querySelector(".upload-sent");
    const job = { box, csrf, left, ends: null, abort: null, cancelled: false };
    const files = [...input.files];
    const unsent = [...files];
    running.set(box, job);
    box.dataset.uploading = "";
    input.disabled = true;
    place.hidden = false;
    start();
    let result = null;
    try {
      for (const [i, file] of files.entries()) {
        const which = files.length > 1 ? `${file.name} (${i + 1} of ${files.length}): ` : "";
        const progress = (sent) => {
          sent = Math.min(sent, file.size);
          const percent = file.size ? Math.floor((100 * sent) / file.size) : 100;
          bar.value = percent;
          text.textContent = percent < 100 ? `${which}${percent}%, ${amount(sent, file.size)}` : `${which}Waiting for the server…`;
        };
        bar.value = 0;
        text.textContent = `${which}Starting…`;
        const ticket = await ask(job, `${address}/uploads`, { params: JSON.stringify(params), name: file.name, size: file.size });
        if (!ticket?.ok) return job.cancelled ? null : (result = ticket);
        job.ends = `${address}/uploads/${ticket.upload}`;
        const how = job.cancelled ? { problem: "cancelled" } : await put(job, ticket, file, progress);
        if (!how.problem) text.textContent = `${which}Checking…`;
        result = await end(job, how);
        if (how.problem === "cancelled") return (result = null);
        if (!result?.ok) return result;
        unsent.shift();
        if (unsent.length) window.majakka.toast(result.toast);
        if (job.cancelled && unsent.length) return (result = null); // cancelled while this one was checked
      }
      return result;
    } finally {
      running.delete(box);
      delete box.dataset.uploading;
      input.disabled = false;
      place.hidden = true;
      if (unsent.length && unsent.length < files.length) {
        // To try again, only with the others.
        const rest = new DataTransfer();
        for (const file of unsent) rest.items.add(file);
        input.files = rest.files;
        window.majakka.showChosen(input);
      }
      if (!result) stop();
    }
  };

  const cancel = (job) => {
    job.cancelled = true;
    job.abort?.();
  };
  const within = (root) => [...running.values()].filter((job) => root.contains(job.box));
  window.majakka.uploads = {
    running: (root) => within(root).length > 0,
    cancel: (root) => within(root).forEach(cancel),
  };
  document.addEventListener("click", (e) => {
    const job = e.target instanceof Element && e.target.closest(".upload-progress button") && running.get(e.target.closest(".upload"));
    if (job) cancel(job);
  });
  window.addEventListener("beforeunload", (e) => {
    if (running.size) e.preventDefault();
  });
  window.addEventListener("pagehide", () => {
    for (const job of running.values()) {
      const address = job.ends;
      job.ends = null;
      if (address) navigator.sendBeacon(address, formOf({ csrf: job.csrf, problem: "cancelled" }));
      cancel(job);
    }
  });
})();
