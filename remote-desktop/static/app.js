const $ = (id) => document.getElementById(id);
const stage = $("stage"), canvas = $("screen"), ctx = canvas.getContext("2d");
const cursorEl = $("cursor"), statusEl = $("status"), kb = $("kb");
const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
const clientIsApple = /Mac|iPhone|iPad/.test(navigator.platform);
const hasMouse = matchMedia("(hover: hover) and (pointer: fine)").matches;

const store = {
  get(key, fallback) { try { return localStorage.getItem(key) ?? fallback; } catch { return fallback; } },
  set(key, value) { try { localStorage.setItem(key, value); } catch { /* private mode */ } },
};

// --- Connection ------------------------------------------------------------

let ws = null, retry = 0, retryTimer = 0, host = { os: "", viewOnly: false };
let preset = store.get("preset", "balanced"), screenIndex = 0;
let drawing = Promise.resolve();

const send = (message) => {
  if (ws?.readyState === WebSocket.OPEN) ws.send(JSON.stringify(message));
};
const sendView = () => send({ t: "view", preset, screen: screenIndex });

function connect() {
  clearTimeout(retryTimer);
  if (ws || document.hidden) return;
  statusEl.textContent = "Connecting…";
  const socket = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`);
  ws = socket;
  socket.binaryType = "arraybuffer";
  socket.onopen = () => { retry = 0; sendView(); };
  socket.onmessage = ({ data }) => {
    if (typeof data === "string") return onMessage(JSON.parse(data));
    // One after the other: each frame only holds what changed since the last.
    drawing = drawing.then(() => draw(data)).catch(console.error).then(() => {
      if (ws === socket) send({ t: "ack" });
    });
  };
  socket.onclose = async () => {
    if (ws !== socket) return;
    ws = null;
    if (document.hidden) return;
    statusEl.textContent = "Connection lost. Reconnecting…";
    try {
      const { ok } = await (await fetch("/api/session")).json();
      if (!ok) return showLogin();
    } catch { /* unreachable: keep trying */ }
    retryTimer = setTimeout(connect, Math.min(8000, 500 * 2 ** retry++));
  };
}

function disconnect() {
  const old = ws;
  ws = null;
  old?.close();
}

function onMessage(m) {
  if (m.t === "cursor") {
    // While we move the mouse ourselves, our own position is the newer one.
    if (performance.now() - lastMove > 400) { cursor = m.p; paint(); }
  } else if (m.t === "error") {
    statusEl.textContent = m.message;
  } else if (m.t === "hello") {
    host = m;
    $("host").textContent = m.name + (m.viewOnly ? " (view only)" : "");
    document.title = m.name;
    document.querySelector('[data-mod="meta"]').textContent = m.os === "mac" ? "⌘ Cmd" : "Win";
    document.querySelector('[data-mod="alt"]').textContent = m.os === "mac" ? "⌥ Opt" : "Alt";
    screenIndex = Math.min(screenIndex, m.screens.length - 1);
    $("screen-row").hidden = m.screens.length < 2;
    $("screen-pick").replaceChildren(...m.screens.map(([w, h], i) => new Option(`${i + 1}: ${w} × ${h}`, i)));
    $("screen-pick").value = screenIndex;
  }
}

async function draw(buffer) {
  const [w, h, x, y] = [0, 2, 4, 6].map((offset) => new DataView(buffer).getUint16(offset));
  const bitmap = await createImageBitmap(new Blob([new Uint8Array(buffer, 12)], { type: "image/jpeg" }));
  if (canvas.width !== w || canvas.height !== h) {
    canvas.width = w;
    canvas.height = h;
    paint();
  }
  ctx.drawImage(bitmap, x, y);
  bitmap.close();
  if (statusEl.textContent) statusEl.textContent = "";
}

// --- What part of the screen is visible ------------------------------------

let zoom = 1, panX = 0, panY = 0;     // pan is the picture's top left corner
let cursor = null, lastMove = -1e9;   // cursor position as 0..1 of the screen
let mouseInUse = false;

const fitScale = () => Math.min(stage.clientWidth / canvas.width, stage.clientHeight / canvas.height);
const scale = () => fitScale() * zoom;

function paint() {
  const s = scale(), w = canvas.width * s, h = canvas.height * s;
  const W = stage.clientWidth, H = stage.clientHeight;
  panX = w <= W ? (W - w) / 2 : clamp(panX, W - w, 0);
  panY = h <= H ? (H - h) / 2 : clamp(panY, H - h, 0);
  canvas.style.transform = `translate(${panX}px, ${panY}px) scale(${s})`;
  cursorEl.toggleAttribute("hidden", !cursor || mouseInUse || canvas.width === 1);
  if (cursor) cursorEl.style.transform = `translate(${panX + cursor[0] * w}px, ${panY + cursor[1] * h}px)`;
}

function zoomAt(x, y, factor) {
  const before = scale();
  zoom = clamp(zoom * factor, 1, 10);
  const change = scale() / before;
  panX = x - (x - panX) * change;
  panY = y - (y - panY) * change;
}

function keepCursorVisible() {
  const s = scale(), margin = 60;
  const x = panX + cursor[0] * canvas.width * s, y = panY + cursor[1] * canvas.height * s;
  panX += Math.max(0, margin - x) - Math.max(0, x - (stage.clientWidth - margin));
  panY += Math.max(0, margin - y) - Math.max(0, y - (stage.clientHeight - margin));
}

function toScreen(clientX, clientY) {
  const r = stage.getBoundingClientRect(), s = scale();
  return [
    clamp((clientX - r.left - panX) / (canvas.width * s), 0, 1),
    clamp((clientY - r.top - panY) / (canvas.height * s), 0, 1),
  ];
}

// --- Mouse actions ---------------------------------------------------------

let movePending = false;
const flushMove = () => {
  if (movePending) send({ t: "move", x: cursor[0], y: cursor[1] });
  movePending = false;
};
function moveTo(position) {
  cursor = position;
  lastMove = performance.now();
  // At most one message per picture the display shows
  if (!movePending) { movePending = true; requestAnimationFrame(flushMove); }
  paint();
}
function button(type, b, n = 1, mods = []) {
  cursor ??= [0.5, 0.5];
  flushMove();
  send({ t: type, b, n, x: cursor[0], y: cursor[1], m: mods });
}
let lastClick = { time: -1e9, x: 0, y: 0, n: 0 };
function click(b = "left") {
  cursor ??= [0.5, 0.5];
  const now = performance.now();
  const again = b === "left" && now - lastClick.time < 400 &&
    Math.hypot(cursor[0] - lastClick.x, cursor[1] - lastClick.y) * canvas.width * scale() < 24;
  if (again) cursor = [lastClick.x, lastClick.y];  // fingers never hit the same spot twice
  const n = again ? Math.min(3, lastClick.n + 1) : 1;
  lastClick = { time: now, x: cursor[0], y: cursor[1], n: b === "left" ? n : 0 };
  button("down", b, n, takeStickyMods());
  button("up", b);
}
// Collects small movements, so scrolling sends no flood of messages
let scrollX = 0, scrollY = 0;
function scroll(dx, dy) {
  if (!scrollX && !scrollY) requestAnimationFrame(() => {
    flushMove();
    send({ t: "scroll", dx: scrollX, dy: scrollY });
    scrollX = scrollY = 0;
  });
  scrollX += dx;
  scrollY += dy;
}

// --- Touch -----------------------------------------------------------------
// Trackpad: the finger pushes the pointer around, like on a laptop.
// Touch:    you tap directly on things, and dragging scrolls.
// In both, holding still and then moving drags; holding and letting go right-clicks.

let mode = store.get("mode", "trackpad");
let g = null;
const HOLD_MS = 420, SLOP = 9, SCROLL_PX = 32;

const middle = (t) => [(t[0].clientX + t[1].clientX) / 2, (t[0].clientY + t[1].clientY) / 2];
const distance = (t) => Math.hypot(t[0].clientX - t[1].clientX, t[0].clientY - t[1].clientY);

function endHold() {
  clearTimeout(g?.timer);
  cursorEl.classList.remove("held");
}

function onTouchStart(e) {
  e.preventDefault();
  closeMenu();
  mouseInUse = false;
  const t = e.touches;
  if (t.length === 1) {
    const { clientX: x, clientY: y } = t[0];
    g = { fingers: 1, x, y, startX: x, startY: y, time: performance.now(), stamp: e.timeStamp, moved: false, held: false, dragging: false };
    g.timer = setTimeout(() => {
      g.held = true;
      if (mode === "touch") moveTo(toScreen(x, y));
      cursorEl.classList.add("held");
      navigator.vibrate?.(15);
    }, HOLD_MS);
  } else if (g) {
    endHold();
    if (g.dragging) { button("up", "left"); g.dragging = false; g.moved = true; }
    g.fingers = Math.max(g.fingers, t.length);
    if (t.length === 2) Object.assign(g, { mid: middle(t), gap: distance(t), startMid: middle(t), startGap: distance(t), two: null });
  }
}

function onTouchMove(e) {
  e.preventDefault();
  if (!g) return;
  const t = e.touches;
  if (t.length === 1 && g.fingers === 1) {
    const { clientX: x, clientY: y } = t[0];
    if (!g.moved) {
      if (Math.hypot(x - g.startX, y - g.startY) < SLOP) return;
      g.moved = true;
      clearTimeout(g.timer);
      if (g.held) { button("down", "left", 1, takeStickyMods()); g.dragging = true; }
      else if (mode === "touch") moveTo(toScreen(g.startX, g.startY));
      g.x = x; g.y = y; g.stamp = e.timeStamp;
      return;
    }
    const dx = x - g.x, dy = y - g.y;
    if (mode === "trackpad") {
      const speed = Math.hypot(dx, dy) / Math.max(1, e.timeStamp - g.stamp);
      const gain = (1.1 + Math.min(1.8, speed)) / scale();
      const [cx, cy] = cursor ?? [0.5, 0.5];
      moveTo([clamp(cx + dx * gain / canvas.width, 0, 1), clamp(cy + dy * gain / canvas.height, 0, 1)]);
      keepCursorVisible();
      paint();
    } else if (g.dragging) {
      moveTo(toScreen(x, y));
    } else {
      scroll(-dx / SCROLL_PX, -dy / SCROLL_PX);
    }
    g.x = x; g.y = y; g.stamp = e.timeStamp;
  } else if (t.length === 2) {
    const mid = middle(t), gap = distance(t);
    if (!g.two) {
      const slid = Math.hypot(mid[0] - g.startMid[0], mid[1] - g.startMid[1]);
      if (Math.abs(gap - g.startGap) > 22) g.two = "zoom";
      else if (slid > SLOP) g.two = mode === "trackpad" ? "scroll" : "zoom";
      else return;
      g.moved = true;
    } else if (g.two === "scroll") {
      scroll(-(mid[0] - g.mid[0]) / SCROLL_PX, -(mid[1] - g.mid[1]) / SCROLL_PX);
    } else {
      const r = stage.getBoundingClientRect();
      panX += mid[0] - g.mid[0];
      panY += mid[1] - g.mid[1];
      zoomAt(mid[0] - r.left, mid[1] - r.top, gap / g.gap);
      paint();
    }
    g.mid = mid; g.gap = gap;
  }
}

function onTouchEnd(e) {
  e.preventDefault();
  if (!g || e.touches.length) return;
  const done = g, quick = performance.now() - g.time < HOLD_MS;
  endHold();
  g = null;
  if (done.dragging) return button("up", "left");
  if (done.moved || e.type === "touchcancel") return;
  if (done.fingers === 1) {
    if (mode === "touch") moveTo(toScreen(done.startX, done.startY));
    click(done.held ? "right" : "left");
  } else if (done.fingers === 2 && quick) {
    if (mode === "touch") moveTo(toScreen(...done.startMid));
    click("right");
  }
}
stage.addEventListener("touchstart", onTouchStart, { passive: false });
stage.addEventListener("touchmove", onTouchMove, { passive: false });
stage.addEventListener("touchend", onTouchEnd, { passive: false });
stage.addEventListener("touchcancel", onTouchEnd, { passive: false });

// --- Real mouse ------------------------------------------------------------

const BUTTONS = ["left", "middle", "right"];
const mouseHeld = new Set();
stage.addEventListener("mousedown", (e) => {
  e.preventDefault();
  closeMenu();
  kb.focus({ preventScroll: true });
  const b = BUTTONS[e.button];
  if (!b) return;
  mouseInUse = true;
  moveTo(toScreen(e.clientX, e.clientY));
  mouseHeld.add(b);
  button("down", b, clamp(e.detail, 1, 3), [...new Set([...eventMods(e), ...takeStickyMods()])]);
});
addEventListener("mouseup", (e) => {
  const b = BUTTONS[e.button];
  if (!mouseHeld.delete(b)) return;
  moveTo(toScreen(e.clientX, e.clientY));
  button("up", b);
});
addEventListener("mousemove", (e) => {
  if (!mouseHeld.size && !stage.contains(e.target)) return;
  mouseInUse = true;
  moveTo(toScreen(e.clientX, e.clientY));
});
stage.addEventListener("contextmenu", (e) => e.preventDefault());
stage.addEventListener("wheel", (e) => {
  e.preventDefault();
  if (e.ctrlKey) {  // how browsers report pinching on a trackpad
    const r = stage.getBoundingClientRect();
    zoomAt(e.clientX - r.left, e.clientY - r.top, Math.exp(-e.deltaY / 120));
    return paint();
  }
  const perNotch = e.deltaMode === 1 ? 3 : 100;
  scroll(e.deltaX / perNotch, e.deltaY / perNotch);
}, { passive: false });

// --- Keyboard --------------------------------------------------------------

const sticky = new Set();
function takeStickyMods() {
  const mods = [...sticky];
  sticky.clear();
  showSticky();
  return mods;
}
const showSticky = () => document.querySelectorAll("[data-mod]").forEach((el) =>
  el.setAttribute("aria-pressed", sticky.has(el.dataset.mod)));

// Shortcuts keep their usual place between systems: Cmd+C on a Mac keyboard
// is Ctrl+C on a Windows PC, and the other way round.
function eventMods(e) {
  const mods = new Set();
  const toPc = clientIsApple && host.os !== "mac", toMac = !clientIsApple && host.os === "mac";
  if (e.ctrlKey) mods.add(toMac ? "meta" : "ctrl");
  if (e.metaKey) mods.add(toPc || toMac ? "ctrl" : "meta");
  if (e.altKey) mods.add("alt");
  if (e.shiftKey) mods.add("shift");
  return [...mods];
}

const sendKey = (k, mods = []) => send({ t: "key", k, m: [...new Set([...mods, ...takeStickyMods()])] });
function sendText(s) {
  // A lone letter after tapping "Ctrl" is a shortcut, not text
  if (sticky.size && [...s].length === 1) sendKey(s.toLowerCase());
  else if (s) send({ t: "text", s });
}

const MODIFIER_KEYS = ["Control", "Shift", "Alt", "Meta", "AltGraph", "CapsLock"];
kb.addEventListener("keydown", (e) => {
  // Accents (´ then e), Android keyboards etc. arrive as text in "input" below
  if (e.isComposing || e.keyCode === 229 || ["Dead", "Process", "Unidentified"].includes(e.key)) return;
  if (MODIFIER_KEYS.includes(e.key)) return;
  e.preventDefault();
  const printable = [...e.key].length === 1;
  const altIsText = e.getModifierState("AltGraph") || (clientIsApple && e.altKey && !e.ctrlKey && !e.metaKey);
  if (printable && (altIsText || !(e.ctrlKey || e.altKey || e.metaKey))) return sendText(e.key);
  // With Option held, a Mac reports "ç" for C: use the key's own name
  const letter = e.altKey && /^Key[A-Z]$/.test(e.code) ? e.code[3] : e.key;
  sendKey(printable ? letter.toLowerCase() : e.key, eventMods(e));
});

// Phone keyboards rewrite whole words (swiping, autocorrect), so compare the
// field before and after. The filler gives Backspace something to delete.
const FILLER = "\u00a0".repeat(8);
let before = FILLER;
function resetKeyboard() {
  kb.value = before = FILLER;
  kb.setSelectionRange(FILLER.length, FILLER.length);
}
kb.addEventListener("input", (e) => {
  const a = [...before], b = [...kb.value];
  let same = 0;
  while (same < a.length && same < b.length && a[same] === b[same]) same++;
  // Deleting into the filler counts once, even if the phone removes it all
  const typed = Math.max(same, FILLER.length);
  const deletions = Math.max(0, a.length - typed) + (same < FILLER.length ? 1 : 0);
  for (let i = 0; i < deletions; i++) sendKey("Backspace");
  sendText(b.slice(same).join(""));
  before = kb.value;
  if (!e.isComposing && (same < FILLER.length || b.length > 80)) resetKeyboard();
});
kb.addEventListener("compositionend", () => setTimeout(resetKeyboard));
const showKeyboardState = () => $("kb-toggle").setAttribute("aria-pressed", document.activeElement === kb);
kb.addEventListener("focus", () => { resetKeyboard(); showKeyboardState(); });
kb.addEventListener("blur", () => setTimeout(showKeyboardState));

// --- Bar and menu ----------------------------------------------------------

// Buttons must not take the focus, or the phone's keyboard would close
$("bar").addEventListener("mousedown", (e) => e.preventDefault());
$("bar").addEventListener("click", (e) => {
  const { mod, key } = e.target.closest("button")?.dataset ?? {};
  if (key) sendKey(key);
  if (mod) {
    if (!sticky.delete(mod)) sticky.add(mod);
    showSticky();
  }
});
$("kb-toggle").onclick = () => (document.activeElement === kb ? kb.blur() : kb.focus({ preventScroll: true }));

const HELP = {
  trackpad: [["Move", "slide one finger"], ["Click", "tap"], ["Right-click", "two-finger tap"], ["Drag", "hold, then move"], ["Scroll", "two fingers"], ["Zoom", "pinch"]],
  touch: [["Click", "tap it"], ["Right-click", "hold, let go"], ["Drag", "hold, then move"], ["Scroll", "slide one finger"], ["Zoom, pan", "two fingers"]],
};
function showMode() {
  $("mode").textContent = mode === "trackpad" ? "Trackpad" : "Touch";
  $("mode").setAttribute("aria-label", `Finger mode: ${mode}. Tap to switch.`);
  const list = document.createElement("dl");
  for (const [term, how] of HELP[mode]) {
    const dt = document.createElement("dt"), dd = document.createElement("dd");
    dt.textContent = term;
    dd.textContent = how;
    list.append(dt, dd);
  }
  $("help").replaceChildren(list);
  $("help").hidden = hasMouse;
}
$("mode").onclick = () => {
  mode = mode === "trackpad" ? "touch" : "trackpad";
  store.set("mode", mode);
  showMode();
};

function closeMenu() {
  $("menu").hidden = true;
  $("menu-toggle").setAttribute("aria-expanded", "false");
}
$("menu-toggle").onclick = () => {
  const open = $("menu").hidden;
  $("menu").hidden = !open;
  $("menu-toggle").setAttribute("aria-expanded", open);
};
$("preset").value = preset;
$("preset").onchange = (e) => { preset = e.target.value; store.set("preset", preset); sendView(); };
$("screen-pick").onchange = (e) => { screenIndex = Number(e.target.value); zoom = 1; sendView(); };
$("fit").onclick = () => { zoom = 1; paint(); closeMenu(); };
$("send-text").onclick = () => {
  const text = $("long-text").value;
  // Stay below the server's limit for a single message
  for (let i = 0; i < text.length; i += 10000) send({ t: "text", s: text.slice(i, i + 10000) });
  $("long-text").value = "";
  closeMenu();
};
$("logout").onclick = async () => {
  disconnect();
  await fetch("/api/logout", { method: "POST" }).catch(() => {});
  showLogin();
};

// --- Layout, login, start --------------------------------------------------

function layout() {
  const v = window.visualViewport;
  if (v) {
    const style = $("app").style;
    style.setProperty("--top", `${v.offsetTop}px`);
    style.setProperty("--height", `${v.height}px`);
    // No room needed for the home bar while the keyboard covers it
    if (innerHeight - v.height > 120) style.setProperty("--safe-bottom", "0px");
    else style.removeProperty("--safe-bottom");
  }
  if (cursor && zoom > 1 && !mouseInUse) keepCursorVisible();
  paint();
}
new ResizeObserver(layout).observe(stage);
window.visualViewport?.addEventListener("resize", layout);
window.visualViewport?.addEventListener("scroll", layout);

document.addEventListener("visibilitychange", () => {
  if ($("app").hidden) return;
  if (document.hidden) disconnect();
  else connect();
});

function showLogin(message = "") {
  closeMenu();
  $("app").hidden = true;
  $("login").hidden = false;
  $("login-error").textContent = message;
  $("password").focus();
}
function showApp() {
  $("login").hidden = true;
  $("app").hidden = false;
  if (hasMouse) kb.focus({ preventScroll: true });
  layout();
  connect();
}
async function login(password) {
  try {
    const response = await fetch("/api/login", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ password }),
    });
    if (response.ok) { $("password").value = ""; return showApp(); }
    const { error } = await response.json().catch(() => ({}));
    showLogin(error ?? "That didn't work. Try again.");
  } catch {
    showLogin("Can't reach the computer. Is the program still running?");
  }
}
$("login").onsubmit = (e) => { e.preventDefault(); login($("password").value); };

showMode();
const fromQr = location.hash.slice(1);
if (fromQr) {
  history.replaceState(null, "", "/");  // keep the password out of the history
  login(decodeURIComponent(fromQr));
} else {
  const ok = await fetch("/api/session").then((r) => r.json()).then((r) => r.ok, () => false);
  if (ok) showApp(); else showLogin();
}
