// The page of a console: console.html. See console_routes.py for what goes over the WebSocket.
const at = (id) => document.getElementById(id);
const view = at("console-view");
const said = at("console-said");
const again = at("console-again");
const keys = at("console-keys");
const address = new URL(document.body.dataset.socket, location.href);
address.protocol = location.protocol === "https:" ? "wss:" : "ws:";

const say = (text, over = false) => {
  said.hidden = !text;
  said.querySelector("p").textContent = text;
  again.hidden = !over;
  if (over) again.focus();
};

let cleanUp = () => {};

// Each connects a viewer to the socket, and returns what the server needs to know to begin.
const viewers = {
  async screen(socket, { password }) {
    const { default: RFB } = await import("/static/vendor/novnc/core/rfb.js");
    const rfb = new RFB(view, socket, { credentials: { password } });
    rfb.scaleViewport = true;
    rfb.addEventListener("connect", () => rfb.focus());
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
