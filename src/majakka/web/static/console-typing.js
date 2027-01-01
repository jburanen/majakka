// Typing a text into the screen of a console, for what has no shared clipboard: used by console.js.
//
// VNC sends which key was pressed, and the system there decides which character that is. So this has
// to know the keyboard layout that is set there. The layouts are from xkeyboard-config.
const CODES = (
  "Backquote Digit1 Digit2 Digit3 Digit4 Digit5 Digit6 Digit7 Digit8 Digit9 Digit0 Minus " +
  "Equal KeyQ KeyW KeyE KeyR KeyT KeyY KeyU KeyI KeyO KeyP BracketLeft " +
  "BracketRight KeyA KeyS KeyD KeyF KeyG KeyH KeyJ KeyK KeyL Semicolon Quote " +
  "Backslash IntlBackslash KeyZ KeyX KeyC KeyV KeyB KeyN KeyM Comma Period Slash"
).split(" ");
// The character of each of those keys: alone, with Shift, and with AltGr. ``dead``: these only
// appear with the next key, which is the space bar here.
export const LAYOUTS = {
  us: {
    label: "English (US)",
    levels: [
      "`1234567890-=qwertyuiop[]asdfghjkl;'\\ zxcvbnm,./",
      "~!@#$%^&*()_+QWERTYUIOP{}ASDFGHJKL:\"| ZXCVBNM<>?",
      "",
    ],
    dead: "",
  },
  gb: {
    label: "English (UK)",
    levels: [
      "`1234567890-=qwertyuiop[]asdfghjkl;'#\\zxcvbnm,./",
      "¬!\"£$%^&*()_+QWERTYUIOP{}ASDFGHJKL:@~|ZXCVBNM<>?",
      "    €",
    ],
    dead: "",
  },
  de: {
    label: "German",
    levels: [
      "^1234567890ß´qwertzuiopü+asdfghjklöä#<yxcvbnm,.-",
      "°!\"§$%&/()=?`QWERTZUIOPÜ*ASDFGHJKLÖÄ'>YXCVBNM;:_",
      "       {[]}\\ @ €        ~            |",
    ],
    dead: "´^`",
  },
  se: {
    label: "Swedish, Finnish",
    levels: [
      "§1234567890+´qwertyuiopå¨asdfghjklöä'<zxcvbnm,.-",
      "½!\"#¤%&/()=?`QWERTYUIOPÅ^ASDFGHJKLÖÄ*>ZXCVBNM;:_",
      "  @£$  {[]}\\   €        ~            |",
    ],
    dead: "´¨`^~",
  },
};
const WITH = [null, [0xffe1, "ShiftLeft"], [0xfe03, "AltRight"]]; // keysym and key
const PAUSE = 20; // ms after each character: a system that gets them faster loses some

const keysym = (char) => {
  const point = char.codePointAt(0);
  return point < 0x100 || char === "€" ? point : 0x01000000 | point;
};

const keyOf = (char, { levels, dead }) => {
  if (char === "\n") return { keysym: 0xff0d, code: "Enter", level: 0 };
  if (char === "\t") return { keysym: 0xff09, code: "Tab", level: 0 };
  if (char === " ") return { keysym: 0x20, code: "Space", level: 0 };
  for (const [level, keys] of levels.entries()) {
    const at = [...keys].indexOf(char);
    if (at >= 0) return { keysym: keysym(char), code: CODES[at], level, dead: dead.includes(char) };
  }
  return null;
};

export const clean = (text) => text.normalize("NFC").replace(/\r\n?/g, "\n").replaceAll("\u00a0", " ");

// The characters that this layout has no key for.
export const missing = (text, layout) => [...new Set(text)].filter((c) => !keyOf(c, LAYOUTS[layout]));

// ``rfb``: of noVNC. ``progress`` gets how many characters were typed, and returns false to stop.
export const typeText = async (rfb, text, layout, progress) => {
  // Without this, the server takes characters and not keys, as for the terminal of a container.
  const keys = rfb._qemuExtKeyEventSupported;
  let done = 0;
  for (const char of text) {
    const key = keyOf(char, LAYOUTS[layout]);
    const held = keys && WITH[key.level];
    if (held) rfb.sendKey(...held, true);
    rfb.sendKey(key.keysym, key.code);
    if (held) rfb.sendKey(...held, false);
    if (keys && key.dead) rfb.sendKey(0x20, "Space");
    await new Promise((next) => setTimeout(next, PAUSE));
    done += 1;
    if (progress(done) === false) return;
  }
};
