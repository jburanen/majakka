import { LAYOUTS, clean, missing, typeText } from "./console-typing.js";

// The page of a console: console.html. See console_routes.py for what goes over the WebSocket.
const at = (id) => document.getElementById(id);
const view = at("console-view");
const said = at("console-said");
const again = at("console-again");
const keys = at("console-keys");
const copy = at("console-copy");
const paste = at("console-paste");
const address = new URL(document.body.dataset.socket, location.href);
address.protocol = location.protocol === "https:" ? "wss:" : "ws:";

const say = (text, over = false) => {
  said.hidden = !text;
  said.querySelector("p").textContent = text;
  again.hidden = !over;
  if (over) again.focus();
};

let cleanUp = () => {};

// ---------------------------------------------------------------- copy and paste
// Both only when the user presses a button: what runs in the console never gets the clipboard of the
// user by itself, and cannot put something on it.
const text = at("console-text");
const pasted = at("console-pasted");
const layout = at("console-layout");
const wrong = at("console-wrong");
const typeIt = at("console-type");
const share = at("console-share");
let typing = false;
let connected = null; // { paste(text), type(text, progress), share(text), focus() } of the viewer
let copied = ""; // what was copied or selected in the console

for (const [id, { label }] of Object.entries(LAYOUTS)) layout.add(new Option(label, id));
const LAYOUT = "majakka:console-layout";
if (localStorage.getItem(LAYOUT) in LAYOUTS) layout.value = localStorage.getItem(LAYOUT);
layout.addEventListener("change", () => localStorage.setItem(LAYOUT, layout.value));

const complain = (problem) => {
  wrong.textContent = problem;
  wrong.hidden = !problem;
};
const closeText = () => {
  typing = false; // stops it
  pasted.value = ""; // it may be a password
  text.hidden = true;
  complain("");
  connected?.focus();
};
const offer = (found) => {
  copied = found;
  copy.hidden = !found;
};
const connectText = (viewer) => {
  connected = viewer;
  paste.hidden = !viewer;
  at("console-typing").hidden = !viewer?.type;
  typeIt.textContent = viewer?.type ? "Type it" : "Paste it";
  share.hidden = !viewer?.share;
  offer("");
  if (!viewer) closeText();
};

paste.addEventListener("click", async () => {
  if (!text.hidden) return closeText();
  text.hidden = false;
  pasted.focus();
  try { // only over HTTPS, and if the user allows it. Otherwise they paste it themselves.
    const found = await navigator.clipboard.readText();
    if (!text.hidden && !pasted.value) pasted.value = found.slice(0, pasted.maxLength);
  } catch {
    // the box stays empty
  }
});
at("console-cancel").addEventListener("click", closeText);
text.addEventListener("keydown", (e) => e.key === "Escape" && closeText());
text.addEventListener("submit", async (e) => {
  e.preventDefault();
  const viewer = connected;
  const sent = clean(pasted.value);
  if (!sent || typing || !viewer) return;
  complain("");
  if (!viewer.type) {
    viewer.paste(sent);
    return closeText();
  }
  const none = missing(sent, layout.value);
  if (none.length) return complain(`This keyboard layout has no key for: ${none.slice(0, 20).join(" ")}. Nothing was typed.`);
  const total = [...sent].length;
  typing = typeIt.disabled = share.disabled = pasted.readOnly = layout.disabled = true;
  at("console-cancel").textContent = "Stop";
  await viewer.type(sent, (done) => {
    typeIt.textContent = `Typed ${done} of ${total}`;
    return typing && connected === viewer;
  });
  typeIt.disabled = share.disabled = pasted.readOnly = layout.disabled = false;
  typeIt.textContent = "Type it";
  at("console-cancel").textContent = "Close";
  if (typing) closeText();
});
share.addEventListener("click", () => {
  if (!pasted.value) return;
  connected.share(clean(pasted.value));
  closeText();
  say("It is on the clipboard of the console. Paste it there, such as with Ctrl+V.");
  setTimeout(() => connected && say(""), 4000);
});
copy.addEventListener("click", async () => {
  try {
    await navigator.clipboard.writeText(copied);
  } catch { // not over HTTPS
    const box = document.createElement("textarea");
    box.value = copied;
    document.body.append(box);
    box.select();
    document.execCommand("copy");
    box.remove();
  }
  copy.textContent = "Copied";
  setTimeout(() => { copy.textContent = "Copy"; }, 1500);
  connected?.focus();
});

// Each connects a viewer to the socket, and returns what the server needs to know to begin.
const viewers = {
  async screen(socket, { password, clipboard }) {
    const { default: RFB } = await import("/static/vendor/novnc/core/rfb.js");
    const rfb = new RFB(view, socket, { credentials: { password } });
    rfb.scaleViewport = true;
    rfb.addEventListener("connect", () => {
      connectText({
        type: (sent, progress) => typeText(rfb, sent, layout.value, progress),
        share: clipboard ? (sent) => rfb.clipboardPasteFrom(sent) : null,
        focus: () => rfb.focus(),
      });
      rfb.focus();
    });
    rfb.addEventListener("clipboard", (e) => offer(e.detail.text));
    keys.hidden = false;
    keys.onclick = () => {
      rfb.sendCtrlAltDel();
      rfb.focus();
    };
    return {};
  },
  async terminal(socket) {
    const [{ Terminal }, { FitAddon }] = await Promise.all([
      import("/static/vendor/xterm/xterm.mjs"),
      import("/static/vendor/xterm/addon-fit.mjs"),
    ]);
    const term = new Terminal({ cursorBlink: true, fontSize: 14, scrollback: 5000 });
    const fit = new FitAddon();
    term.loadAddon(fit);
    term.open(view);
    fit.fit();
    const send = (data) => socket.readyState === WebSocket.OPEN && socket.send(data);
    const encoder = new TextEncoder();
    socket.onmessage = (e) => term.write(new Uint8Array(e.data));
    term.onData((text) => send(encoder.encode(text)));
    term.onBinary((text) => send(Uint8Array.from(text, (c) => c.charCodeAt(0))));
    term.onResize(({ cols, rows }) => send(JSON.stringify({ columns: cols, rows })));
    term.onSelectionChange(() => offer(term.getSelection()));
    connectText({ paste: (sent) => term.paste(sent), focus: () => term.focus() });
    const watcher = new ResizeObserver(() => fit.fit());
    watcher.observe(view);
    cleanUp = () => {
      watcher.disconnect();
      term.dispose();
    };
    term.focus();
    return { columns: term.cols, rows: term.rows };
  },
};

const connect = () => {
  cleanUp();
  cleanUp = () => {};
  view.replaceChildren();
  say("Connecting...");
  const socket = new WebSocket(address);
  socket.binaryType = "arraybuffer";
  let heard = false;
  let problem = "";
  socket.addEventListener("message", async (e) => {
    heard = true;
    const hello = JSON.parse(e.data);
    if (hello.error) {
      problem = hello.error;
      return;
    }
    if (hello.name) {
      at("console-name").textContent = hello.name;
      document.title = `Console › ${hello.name}`;
    }
    try {
      const begin = await viewers[hello.kind](socket, hello);
      say("");
      socket.send(JSON.stringify(begin));
    } catch (error) {
      console.error(error);
      problem = "The console could not be shown in this browser.";
      socket.close();
    }
  }, { once: true });
  socket.addEventListener("close", (e) => {
    keys.hidden = true;
    connectText(null);
    const none = "No connection to Majakka. You may have to sign in again. A reverse proxy in front of Majakka has to pass on WebSockets.";
    say(problem || e.reason || (heard ? "The connection was closed." : none), true);
  });
};

again.addEventListener("click", connect);
at("console-full").addEventListener("click", () => {
  if (document.fullscreenElement) document.exitFullscreen();
  else document.documentElement.requestFullscreen();
});
connect();
