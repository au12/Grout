// Grout web app. Plain ES modules, no build step.

const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const esc = (v) =>
  String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
const nf = new Intl.NumberFormat();
const num = (n) => nf.format(Math.round(n || 0));

function bytes(n) {
  if (n == null) return "";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let i = 0;
  while (n >= 1000 && i < units.length - 1) {
    n /= 1000;
    i++;
  }
  return `${i < 2 ? Math.round(n) : n.toFixed(n < 10 ? 2 : 1)} ${units[i]}`;
}

function duration(s) {
  if (s == null || !isFinite(s)) return "";
  s = Math.max(0, Math.round(s));
  if (s < 60) return `${s} s`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m} min ${s % 60 ? `${s % 60} s` : ""}`.trim();
  return `${Math.floor(m / 60)} h ${m % 60} min`;
}

function date(v) {
  if (!v) return "";
  const d = new Date(String(v).replace(" ", "T"));
  return isNaN(d) ? String(v) : d.toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" });
}

const pixels = (w, h) => {
  const mp = (w * h) / 1e6;
  return mp >= 1000 ? `${(mp / 1000).toFixed(2)} gigapixels` : `${mp >= 10 ? Math.round(mp) : mp.toFixed(1)} megapixels`;
};

const ICONS = {
  download: '<path d="M12 4v11m0 0-4.5-4.5M12 15l4.5-4.5"/><path d="M5 19h14"/>',
  pause: '<rect x="7" y="5" width="3.5" height="14" rx="1"/><rect x="13.5" y="5" width="3.5" height="14" rx="1"/>',
  play: '<path d="M8 5.5v13l10-6.5z"/>',
  retry: '<path d="M4 12a8 8 0 1 0 2.4-5.7"/><path d="M4 4v4h4"/>',
  view: '<rect x="3" y="3" width="8" height="8" rx="1.5"/><rect x="13" y="3" width="8" height="8" rx="1.5"/><rect x="3" y="13" width="8" height="8" rx="1.5"/><path d="m14 14 6 6m0-4v4h-4"/>',
  crop: '<path d="M6 2v14a2 2 0 0 0 2 2h14"/><path d="M2 6h14a2 2 0 0 1 2 2v14"/>',
  target: '<rect x="4" y="4" width="16" height="16" rx="2"/><circle cx="12" cy="12" r="3"/>',
  back: '<path d="M15 5l-7 7 7 7"/>',
  close: '<path d="M6 6l12 12M18 6 6 18"/>',
  full: '<path d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5"/>',
  one: '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="M10 9.5l2-1.5v8"/>',
  trash: '<path d="M4 7h16M10 11v6M14 11v6M6 7l1 13h10l1-13M9 7V4h6v3"/>',
  ext: '<path d="M14 4h6v6M20 4l-9 9"/><path d="M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5"/>',
};
const icon = (n) =>
  `<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICONS[n]}</svg>`;

// ---- api ------------------------------------------------------------------------------------------
async function api(path, opts = {}) {
  const init = { ...opts, headers: { "Content-Type": "application/json", ...(opts.headers || {}) } };
  if (init.body && typeof init.body !== "string") init.body = JSON.stringify(init.body);
  const res = await fetch(path, init);
  if (res.status === 401 && !path.endsWith("/login")) {
    if (location.pathname !== "/login") navigate("/login", true);
    throw new Error("Sign in to use Grout.");
  }
  if (!res.ok) {
    let msg = `Something went wrong (${res.status}).`;
    try {
      msg = (await res.json()).detail || msg;
    } catch {}
    throw new Error(msg);
  }
  return res.json();
}

const state = { config: null, items: new Map(), resolved: [], paste: "", onItem: null, onRemoved: null };

function toast(msg) {
  const t = $("#toast");
  t.textContent = msg;
  t.classList.add("show");
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => t.classList.remove("show"), 2600);
}

// ---- router -----------------------------------------------------------------------------------------
const routes = [
  [/^\/$/, viewHome],
  [/^\/library\/?$/, viewLibrary],
  [/^\/item\/(\d+)\/?$/, viewItem],
  [/^\/view\/(\d+)\/?$/, viewViewer],
  [/^\/login\/?$/, viewLogin],
];
let cleanups = [];

function navigate(path, replace = false) {
  history[replace ? "replaceState" : "pushState"]({}, "", path);
  render();
}

document.addEventListener("click", (e) => {
  const a = e.target.closest("a[data-link]");
  if (!a || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || a.target === "_blank") return;
  e.preventDefault();
  navigate(a.getAttribute("href"));
});
window.addEventListener("popstate", render);

function render() {
  cleanups.forEach((f) => f());
  cleanups = [];
  state.onItem = state.onRemoved = null;
  const path = location.pathname;
  for (const [re, fn] of routes) {
    const m = path.match(re);
    if (m) {
      renderBar(path);
      fn(...m.slice(1));
      return;
    }
  }
  navigate("/", true);
}

function activeCount() {
  let n = 0;
  for (const it of state.items.values()) if (it.state === "running" || it.state === "queued") n++;
  return n;
}

function renderBar(path = location.pathname) {
  const bar = $("#bar");
  if (path.startsWith("/view/")) {
    bar.hidden = true;
    return;
  }
  bar.hidden = false;
  const n = activeCount();
  const cur = (p) => (p === "/" ? path === "/" : path.startsWith(p) || (p === "/library" && path.startsWith("/item")));
  bar.innerHTML = `<div class="wrap">
    <a class="wordmark" href="/" data-link aria-label="Grout home">${[..."Grout"].map((c) => `<span>${c}</span>`).join("")}</a>
    <nav class="nav" aria-label="Main">
      <a href="/" data-link ${cur("/") ? 'aria-current="page"' : ""}>Download</a>
      <a href="/library" data-link ${cur("/library") ? 'aria-current="page"' : ""}>Library${n ? `<span class="count" aria-label="${n} active">${n}</span>` : ""}</a>
    </nav>
    <span class="spacer"></span>
    <span class="meta">${state.config ? `v${esc(state.config.version)}` : ""}</span>
  </div>`;
}

// ---- split planning (mirrors grout/outputs.py so the preview matches the files) ---------------------
function planParts(W, H, mode, maxMp = 330, overlapPx = 1280, maxSide = 1 << 30, T = 256) {
  mode = String(mode || "auto").toLowerCase();
  if (["off", "none", "0", ""].includes(mode)) return [];
  const nx = Math.ceil(W / T), ny = Math.ceil(H / T), ov = Math.max(0, Math.ceil(overlapPx / T));
  const strip = (n, c) => (c <= 1 ? n : Math.min(n, Math.ceil((n + (c - 1) * ov) / c)));
  const dims = (r, c) => {
    const w = strip(nx, c), h = strip(ny, r);
    return [w, h, Math.min(w * T, W), Math.min(h * T, H)];
  };
  let rows = 1, cols = 1;
  const grid = mode.match(/^(\d+)\s*[x×]\s*(\d+)$/);
  if (grid) {
    rows = Math.max(1, Math.min(ny, +grid[1]));
    cols = Math.max(1, Math.min(nx, +grid[2]));
  } else if (/^\d+$/.test(mode)) {
    if (W >= H) cols = Math.max(1, Math.min(nx, +mode));
    else rows = Math.max(1, Math.min(ny, +mode));
  } else {
    let best = null;
    for (let r = 1; r <= ny; r++) {
      for (let c = 1; c <= nx; c++) {
        const [, , pw, ph] = dims(r, c);
        if ((pw * ph) / 1e6 <= maxMp && pw <= maxSide && ph <= maxSide) {
          const key = [r * c, Math.abs(Math.log(pw / ph))];
          if (!best || key[0] < best[0][0] || (key[0] === best[0][0] && key[1] < best[0][1])) best = [key, r, c];
          break;
        }
      }
      if (best && r > best[0][0]) break;
    }
    if (best) [, rows, cols] = best;
    else [rows, cols] = [ny, nx];
    if (rows === 1 && cols === 1) return [];
  }
  const [w, h] = dims(rows, cols);
  const pos = (n, size, count) => (count <= 1 ? [0] : [...Array(count)].map((_, i) => Math.round((i * (n - size)) / (count - 1))));
  const parts = [];
  pos(ny, h, rows).forEach((ty) =>
    pos(nx, w, cols).forEach((tx) => {
      const x = tx * T, y = ty * T;
      parts.push({ index: parts.length + 1, x, y, width: Math.min(w * T, W - x), height: Math.min(h * T, H - y) });
    }),
  );
  return parts;
}

// ---- shared bits ------------------------------------------------------------------------------------------
function stripOverlay({ width, height }, parts = [], snaps = []) {
  const pct = (v, total) => `${((v / total) * 100).toFixed(3)}%`;
  return `<div class="overlay">
    ${parts.map((p) => `<div class="part" data-part="${p.index}" style="left:${pct(p.x, width)};width:${pct(p.width, width)};top:${pct(p.y, height)};height:${pct(p.height, height)};bottom:auto"><em>${p.index}</em></div>`).join("")}
    ${snaps
      .map((s) => {
        const side = (s.x0 + s.x1) / 2 > width * 0.6 ? " r" : "";
        const below = s.y0 < height * 0.14 ? " b" : "";
        return `<div class="snap${side}${below}" data-name="${esc(s.name || "Snapshot")}" style="left:${pct(s.x0, width)};top:${pct(s.y0, height)};width:${pct(s.x1 - s.x0, width)};height:${pct(s.y1 - s.y0, height)}"></div>`;
      })
      .join("")}
  </div>`;
}

const PREVIEW_WIDTHS = [480, 960, 1400, 2000];

function previewImg(id, cap, lazy = true) {
  // cap: the widest the strip gets, in CSS pixels
  const set = PREVIEW_WIDTHS.map((w) => `/api/preview/${id}.jpg?w=${w} ${w}w`).join(", ");
  const size = Math.round(Math.min(1180, cap));
  return `<img src="/api/preview/${id}.jpg?w=960" srcset="${set}" sizes="min(calc(100vw - 32px), ${size}px)" alt=""${lazy ? ' loading="lazy"' : ""}>`;
}

function stripStyle(w, h, max = 460) {
  // exact aspect (the overlays are positioned in image percentages); tall images get narrower, not cropped
  return `aspect-ratio:${w} / ${h};width:min(100%, ${Math.round((max * w) / h)}px)`;
}

const stateLabel = (it) =>
  ({ queued: "Waiting", running: it.progress?.message || "Downloading", paused: "Paused", done: "Saved", error: "Failed" })[
    it.state
  ] || it.state;

function optionsForm(o, { width = 0, height = 0, snapshots = 0, prefix = "o" }) {
  // width 0: several GigaPans of different sizes (a gallery), so no part count to show
  const parts = width ? planParts(width, height, "auto", o.split_max_mp, o.split_overlap) : null;
  const auto = !parts ? "Auto" : parts.length ? `Auto (${parts.length})` : "Auto (none)";
  const modes = [["auto", auto], ["off", "Off"], ["2", "2"], ["3", "3"], ["4", "4"]];
  const split = String(o.split || "auto");
  return `<div class="tiles options" data-options="${prefix}">
    <div class="option">
      <label class="switch">Zoom levels <input type="checkbox" name="pyramid" ${o.pyramid ? "checked" : ""}></label>
      <p>Keeps GigaPan's smaller versions inside the TIFF so the viewer opens instantly. Adds about a third to the download.</p>
    </div>
    <div class="option">
      <span class="switch" style="cursor:default">Parts for Preview</span>
      <div class="segmented" role="group" aria-label="Parts" data-name="split">
        ${modes.map(([v, l]) => `<button type="button" data-value="${v}" aria-pressed="${split === v}">${l}</button>`).join("")}
      </div>
      <div class="segmented" role="group" aria-label="Part format" data-name="parts_format">
        <button type="button" data-value="tiff" aria-pressed="${o.parts_format !== "jpeg"}">Lossless TIFF</button>
        <button type="button" data-value="jpeg" aria-pressed="${o.parts_format === "jpeg"}">JPEG</button>
      </div>
      <p>macOS Preview stops drawing past roughly half a gigapixel, so big panoramas also come as overlapping parts it can open.</p>
    </div>
    <div class="option">
      <label class="switch">Overview JPEG <input type="checkbox" name="overview" ${o.overview ? "checked" : ""}></label>
      <p>A ${num(o.overview_px)} px picture of the whole panorama that opens anywhere.</p>
    </div>
    ${
      snapshots
        ? `<div class="option">
      <label class="switch">Snapshot crops <input type="checkbox" name="snapshots" ${o.snapshots ? "checked" : ""}></label>
      <p>Saves the ${snapshots === 1 ? "snapshot" : snapshots > 1 ? `${num(snapshots)} snapshots` : "snapshots"} people tagged as full-resolution JPEGs.</p>
    </div>`
        : ""
    }
  </div>`;
}

function readOptions(root) {
  const o = {};
  $$("input[type=checkbox][name]", root).forEach((i) => (o[i.name] = i.checked));
  $$(".segmented[data-name]", root).forEach((g) => {
    const on = $("button[aria-pressed=true]", g);
    if (on) o[g.dataset.name] = on.dataset.value;
  });
  return o;
}

function bindSegmented(root, onChange) {
  root.addEventListener("click", (e) => {
    const b = e.target.closest(".segmented button");
    if (!b) return;
    $$("button", b.parentElement).forEach((x) => x.setAttribute("aria-pressed", String(x === b)));
    onChange?.(b.parentElement.dataset.name, b.dataset.value);
  });
}

// ---- mosaic: the panorama assembles itself tile by tile -----------------------------------------------
class Mosaic {
  constructor(canvas, item) {
    this.c = canvas;
    this.ctx = canvas.getContext("2d");
    this.w = item.width;
    this.h = item.height;
    this.cols = Math.ceil(item.width / 256);
    this.rows = Math.ceil(item.height / 256);
    this.bits = null;
    this.img = null;
    this.grout = getComputedStyle(document.documentElement).getPropertyValue("--grout").trim() || "#3a4a51";
    this.base = getComputedStyle(document.documentElement).getPropertyValue("--tile").trim() || "#1f2a2f";
    const want = canvas.getBoundingClientRect().width * Math.min(2, window.devicePixelRatio || 1);
    const w = PREVIEW_WIDTHS.find((x) => x >= want) || PREVIEW_WIDTHS.at(-1);
    const src = item.id ? `/api/preview/${item.id}.jpg?w=${w}` : item.preview || item.thumb;
    if (src) {
      const im = new Image();
      im.decoding = "async";
      im.onload = () => {
        this.img = im;
        this.redraw();
      };
      im.src = src;
    }
    this.ro = new ResizeObserver(() => this.resize());
    this.ro.observe(canvas);
  }
  destroy() {
    this.ro.disconnect();
  }
  resize() {
    const r = this.c.getBoundingClientRect();
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    const W = Math.max(1, Math.round(r.width * dpr)), H = Math.max(1, Math.round(r.height * dpr));
    if (W !== this.c.width || H !== this.c.height) {
      this.c.width = W;
      this.c.height = H;
      this.redraw();
    }
  }
  setBits(cols, rows, b64) {
    const raw = atob(b64);
    const bits = new Uint8Array(raw.length);
    for (let i = 0; i < raw.length; i++) bits[i] = raw.charCodeAt(i);
    const prev = this.bits;
    this.cols = cols;
    this.rows = rows;
    this.bits = bits;
    if (!prev || prev.length !== bits.length) return this.redraw();
    for (let i = 0; i < bits.length; i++) {
      const fresh = bits[i] & ~prev[i];
      if (!fresh) continue;
      for (let k = 0; k < 8; k++) if (fresh & (1 << k)) this.tile(i * 8 + k);
    }
  }
  fillAll() {
    this.bits = null;
    this.complete = true;
    this.redraw();
  }
  fit() {
    // like object-fit: cover, so it lines up with the <img> strips
    const s = Math.max(this.c.width / this.w, this.c.height / this.h);
    return { s, ox: (this.c.width - this.w * s) / 2, oy: (this.c.height - this.h * s) / 2 };
  }
  cell() {
    return 256 * this.fit().s;
  }
  rect(i) {
    const x = i % this.cols, y = Math.floor(i / this.cols);
    const { s, ox, oy } = this.fit();
    const x0 = x * 256, y0 = y * 256;
    const x1 = Math.min(this.w, x0 + 256), y1 = Math.min(this.h, y0 + 256);
    return { x0, y0, x1, y1, dx: ox + x0 * s, dy: oy + y0 * s, dw: (x1 - x0) * s, dh: (y1 - y0) * s };
  }
  tile(i) {
    if (!this.img || i >= this.cols * this.rows) return;
    const r = this.rect(i);
    const k = this.img.naturalWidth / this.w;
    this.ctx.globalAlpha = 1;
    this.ctx.drawImage(this.img, r.x0 * k, r.y0 * k, (r.x1 - r.x0) * k, (r.y1 - r.y0) * k, r.dx, r.dy, r.dw, r.dh);
    if (this.cell() >= 7) {
      this.ctx.strokeStyle = this.grout;
      this.ctx.lineWidth = 1;
      this.ctx.strokeRect(Math.round(r.dx) + 0.5, Math.round(r.dy) + 0.5, Math.round(r.dw), Math.round(r.dh));
    }
  }
  redraw() {
    const { ctx, c } = this;
    ctx.globalAlpha = 1;
    ctx.fillStyle = this.base;
    ctx.fillRect(0, 0, c.width, c.height);
    if (!this.img) return;
    const { s, ox, oy } = this.fit();
    const W = this.w * s, H = this.h * s;
    if (this.complete) {
      ctx.drawImage(this.img, ox, oy, W, H);
      return;
    }
    ctx.globalAlpha = 0.16;
    ctx.drawImage(this.img, ox, oy, W, H);
    ctx.globalAlpha = 1;
    if (this.cell() >= 7) {
      ctx.strokeStyle = this.grout;
      ctx.lineWidth = 1;
      ctx.beginPath();
      for (let x = 1; x < this.cols; x++) {
        const px = Math.round(ox + x * 256 * s) + 0.5;
        ctx.moveTo(px, 0);
        ctx.lineTo(px, c.height);
      }
      for (let y = 1; y < this.rows; y++) {
        const py = Math.round(oy + y * 256 * s) + 0.5;
        ctx.moveTo(0, py);
        ctx.lineTo(c.width, py);
      }
      ctx.stroke();
    }
    if (this.bits) for (let i = 0; i < this.bits.length; i++) if (this.bits[i]) for (let k = 0; k < 8; k++) if (this.bits[i] & (1 << k)) this.tile(i * 8 + k);
  }
}

function watchMosaic(canvas, item) {
  const m = new Mosaic(canvas, item);
  let stop = false;
  const tick = async () => {
    if (stop) return;
    try {
      const t = await api(`/api/items/${item.id}/tilemap`);
      if (t.active) m.setBits(t.cols, t.rows, t.bits);
    } catch {}
    if (!stop) setTimeout(tick, 500);
  };
  tick();
  const off = () => {
    stop = true;
    m.destroy();
  };
  cleanups.push(off);
  return { mosaic: m, stop: off };
}

function liveFacts(it) {
  const p = it.progress || {};
  const total = p.tiles_total || 0, done = p.tiles_done || 0;
  const pct = total ? (100 * done) / total : 0;
  if (it.state === "running" && p.phase === "downloading") {
    return `<div class="fact"><b>${pct.toFixed(1)}%</b><span>${num(done)} of ${num(total)} tiles</span></div>
      <div class="fact"><b>${num(p.rate_tiles)}</b><span>tiles a second</span></div>
      <div class="fact"><b>${bytes(p.rate_bytes)}/s</b><span>${bytes(p.bytes)} so far</span></div>
      <div class="fact"><b>${p.eta ? duration(p.eta) : "…"}</b><span>left</span></div>
      <div class="fact"><b>${num(p.concurrency)}</b><span>parallel requests</span></div>
      <div class="fact"><b>${num(p.retries)}</b><span>retries${p.reconstructed ? `, ${num(p.reconstructed)} rebuilt` : ""}</span></div>`;
  }
  const msg = it.state === "queued" ? "Waiting for the current download" : it.state === "paused" ? "Paused" : p.message || stateLabel(it);
  const step = p.steps ? `Step ${p.step} of ${p.steps}` : p.phase === "done" ? "" : "Working";
  return `<div class="fact" style="grid-column:1/-1"><b>${esc(msg)}</b><span>${esc(step)}${total ? `, ${num(done)} of ${num(total)} tiles saved` : ""}</span></div>`;
}

// ---- home: paste, look up, download ----------------------------------------------------------------------
function viewHome() {
  document.title = "Grout";
  const view = $("#view");
  view.innerHTML = `<section class="wrap">
    <h1 class="title" style="font-stretch:118%;font-size:clamp(2rem,1.2rem + 3.4vw,3.6rem);max-width:16ch">Paste a GigaPan link</h1>
    <p class="lede" style="margin:14px 0 30px">Grout downloads every tile and hands you the full-resolution image as one lossless TIFF, plus parts that macOS Preview can open.</p>
    <form class="paste" id="paste-form" autocomplete="off">
      <label class="sr-only" for="paste">GigaPan link, ID, gallery or profile</label>
      <textarea id="paste" rows="1" spellcheck="false" placeholder="https://www.gigapan.com/gigapans/146504">${esc(state.paste)}</textarea>
      <button class="btn primary" type="submit" id="lookup">Look it up</button>
    </form>
    <p class="hint">Links, IDs, embeds, galleries and profiles all work. Paste several to queue them together.</p>
    <div id="resolve-msg"></div>
    <div id="results"></div>
  </section>`;
  const form = $("#paste-form");
  const ta = $("#paste");
  ta.addEventListener("input", () => (state.paste = ta.value));
  ta.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      form.requestSubmit();
    }
  });
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const text = ta.value.trim();
    if (!text) return ta.focus();
    const btn = $("#lookup");
    btn.disabled = true;
    btn.textContent = "Looking up…";
    $("#resolve-msg").innerHTML = "";
    try {
      const { results } = await api("/api/resolve", { method: "POST", body: { text } });
      state.resolved = results;
      renderResults();
    } catch (err) {
      $("#resolve-msg").innerHTML = `<p class="error-line">${esc(err.message)}</p>`;
    } finally {
      btn.disabled = false;
      btn.textContent = "Look it up";
    }
  });
  if (state.resolved.length) renderResults();
  else if (!state.paste) ta.focus();
}

function renderResults() {
  const box = $("#results");
  if (!box) return;
  box.innerHTML = state.resolved
    .map((r, i) =>
      r.kind === "gigapan" ? gigapanSheet(r, i) : r.kind === "collection" ? collectionSheet(r, i) : `<p class="error-line">${esc(r.input)}: ${esc(r.error)}</p>`,
    )
    .join("");
  state.resolved.forEach((r, i) => {
    const el = $(`[data-sheet="${i}"]`);
    if (!el) return;
    if (r.kind === "gigapan") bindGigapanSheet(el, r);
    if (r.kind === "collection") bindCollectionSheet(el, r);
  });
  state.onItem = (it) => {
    state.resolved.forEach((r, i) => {
      if (r.kind === "gigapan" && r.id === it.id) {
        const el = $(`[data-sheet="${i}"]`);
        if (el) updateSheetLive(el, r, it);
      }
    });
  };
}

function gigapanSheet(r, i) {
  const o = { ...state.config.defaults };
  const parts = planParts(r.width, r.height, o.split, o.split_max_mp, o.split_overlap);
  const inLib = state.items.get(r.id);
  return `<article class="sheet" data-sheet="${i}">
    <div class="strip show-snaps ${parts.length ? "show-parts" : ""} ${r.snapshots.length > 8 ? "many" : ""}" style="${stripStyle(r.width, r.height)}">
      ${previewImg(r.id, (460 * r.width) / r.height)}
      ${stripOverlay(r, parts, r.snapshots)}
    </div>
    <div class="sheet-head">
      <div>
        <h2 class="title">${esc(r.name)}</h2>
        <p class="byline">${r.owner ? `by ${esc(r.owner)}. ` : ""}<a href="${esc(r.url)}" target="_blank" rel="noopener">See it on GigaPan</a></p>
      </div>
      <div class="toggles">
        ${parts.length ? `<button class="chip" data-toggle="parts" aria-pressed="true">Parts</button>` : ""}
        ${r.snapshots.length ? `<button class="chip" data-toggle="snaps" aria-pressed="true">Snapshots</button>` : ""}
      </div>
    </div>
    <div class="tiles facts" data-facts>
      <div class="fact"><b>${num(r.width)} × ${num(r.height)}</b><span>pixels</span></div>
      <div class="fact"><b>${r.megapixels >= 1000 ? (r.megapixels / 1000).toFixed(2) : num(r.megapixels)}</b><span>${r.megapixels >= 1000 ? "gigapixels" : "megapixels"}</span></div>
      <div class="fact"><b>${num(r.tiles_full)}</b><span>tiles at full size</span></div>
      <div class="fact"><b>${num(r.levels_count)}</b><span>zoom levels</span></div>
      <div class="fact"><b>${num(r.snapshots.length)}</b><span>${r.snapshots.length === 1 ? "snapshot" : "snapshots"}</span></div>
      <div class="fact"><b>${esc(date(r.taken || r.uploaded) || "Unknown")}</b><span>${r.taken ? "taken" : "uploaded"}</span></div>
    </div>
    ${optionsForm(o, { width: r.width, height: r.height, snapshots: r.snapshots.length, prefix: `s${i}` })}
    <div class="actions" data-actions>${sheetActions(r, inLib)}</div>
  </article>`;
}

function sheetActions(r, it) {
  if (!it) return `<button class="btn primary big" data-act="download">${icon("download")} Download full resolution</button>`;
  if (it.state === "done")
    return `<a class="btn primary big" href="/item/${r.id}" data-link>Open in library</a>
      <button class="btn big" data-act="download">Make the extras again</button>
      <span class="muted small">Already saved. Running it again keeps the TIFF and remakes parts, overview and crops.</span>`;
  return `<a class="btn big" href="/item/${r.id}" data-link>${esc(stateLabel(it))}: open</a>`;
}

function bindGigapanSheet(el, r) {
  const strip = $(".strip", el);
  el.addEventListener("click", async (e) => {
    const t = e.target.closest("[data-toggle]");
    if (t) {
      const on = t.getAttribute("aria-pressed") !== "true";
      t.setAttribute("aria-pressed", String(on));
      strip.classList.toggle(t.dataset.toggle === "parts" ? "show-parts" : "show-snaps", on);
    }
    const act = e.target.closest("[data-act=download]");
    if (act) {
      act.disabled = true;
      try {
        const opts = readOptions($(".options", el));
        const { items } = await api("/api/items", { method: "POST", body: { ids: [r.id], options: opts } });
        items.forEach((it) => state.items.set(it.id, it));
        toast(`Added “${r.name}” to the queue`);
        renderBar();
        updateSheetLive(el, r, items[0]);
      } catch (err) {
        toast(err.message);
        act.disabled = false;
      }
    }
  });
  bindSegmented(el, (name, value) => {
    if (name !== "split") return;
    const o = { ...state.config.defaults };
    const parts = planParts(r.width, r.height, value, o.split_max_mp, o.split_overlap);
    $(".overlay", strip).outerHTML = stripOverlay(r, parts, r.snapshots);
    strip.classList.toggle("show-parts", parts.length > 0);
  });
}

function updateSheetLive(el, r, it) {
  const strip = $(".strip", el);
  const facts = $("[data-facts]", el);
  const actions = $("[data-actions]", el);
  const active = it.state === "running" || it.state === "queued" || it.state === "paused";
  if (active && !el.mosaic) {
    const canvas = document.createElement("canvas");
    $("img", strip)?.replaceWith(canvas);
    el.mosaic = watchMosaic(canvas, { ...it, preview: r.thumb });
    $$(".options", el).forEach((x) => (x.hidden = true));
    // the tiles landing are the thing to watch now; the overlays come back with their toggles
    strip.classList.remove("show-parts", "show-snaps");
    $$("[data-toggle]", el).forEach((t) => t.setAttribute("aria-pressed", "false"));
  }
  if (active) {
    facts.classList.add("live");
    facts.innerHTML = liveFacts(it);
    actions.innerHTML = `<a class="btn big" href="/item/${it.id}" data-link>Details</a>
      ${it.state === "paused" ? `<button class="btn big" data-item-act="resume">${icon("play")} Resume</button>` : `<button class="btn big" data-item-act="pause">${icon("pause")} Pause</button>`}`;
    bindItemActs(actions, it.id);
  } else if (it.state === "done" && el.mosaic) {
    el.mosaic.mosaic.fillAll();
    el.mosaic.stop();
    el.mosaic = null;
    facts.innerHTML = `<div class="fact" style="grid-column:1/-1"><b>Saved</b><span>${bytes(it.size)} TIFF${it.parts ? ` and ${it.parts} parts` : ""}</span></div>`;
    actions.innerHTML = `<a class="btn primary big" href="/item/${it.id}" data-link>Open</a>
      ${it.zoom ? `<a class="btn big" href="/view/${it.id}" data-link>${icon("view")} Explore</a>` : ""}`;
  } else if (it.state === "error") {
    facts.innerHTML = `<div class="fact" style="grid-column:1/-1"><b style="color:var(--bad)">Download failed</b><span>${esc(it.error)}</span></div>`;
    actions.innerHTML = `<button class="btn primary big" data-item-act="resume">${icon("retry")} Try again</button>`;
    bindItemActs(actions, it.id);
  }
}

function bindItemActs(root, id) {
  $$("[data-item-act]", root).forEach((b) =>
    b.addEventListener("click", async () => {
      b.disabled = true;
      try {
        const it = await api(`/api/items/${id}/${b.dataset.itemAct}`, { method: "POST" });
        state.items.set(id, it);
        state.onItem?.(it);
        toast(b.dataset.itemAct === "pause" ? "Paused. Resume picks up where it stopped." : "Back in the queue");
      } catch (err) {
        toast(err.message);
      }
      b.disabled = false;
    }),
  );
}

function collectionSheet(r, i) {
  const o = { ...state.config.defaults };
  const fresh = r.items.filter((x) => !x.state).length;
  return `<article class="sheet" data-sheet="${i}">
    <div class="sheet-head">
      <div>
        <h2 class="title">${esc(r.title)}</h2>
        <p class="byline">${r.type === "gallery" ? "Gallery" : "Profile"} with ${num(r.items.length)} GigaPans. <a href="${esc(r.url)}" target="_blank" rel="noopener">See it on GigaPan</a></p>
      </div>
      <div class="row">
        <button class="btn quiet" data-pick="all">Select all</button>
        <button class="btn quiet" data-pick="none">Select none</button>
      </div>
    </div>
    <div class="picker">
      ${r.items
        .map(
          (x) => `<label class="pick">
        <input type="checkbox" value="${x.id}" ${x.state ? "" : "checked"}>
        <img src="${esc(x.thumb)}" alt="" loading="lazy">
        <strong>${esc(x.name)}</strong>
        <span class="small">${x.state ? `In your library: ${esc(stateLabel({ state: x.state }))}` : esc(x.owner || `GigaPan ${x.id}`)}</span>
      </label>`,
        )
        .join("")}
    </div>
    ${optionsForm(o, { snapshots: -1, prefix: `c${i}` })}
    <div class="actions"><button class="btn primary big" data-act="queue">${icon("download")}<span data-count>${queueLabel(fresh)}</span></button></div>
  </article>`;
}

const queueLabel = (n) => (n === 1 ? "Download 1 GigaPan" : `Download ${num(n)} GigaPans`);

function bindCollectionSheet(el, r) {
  const count = () => $$(".pick input:checked", el).length;
  const refresh = () => ($("[data-count]", el).textContent = queueLabel(count()));
  el.addEventListener("change", refresh);
  bindSegmented(el);
  el.addEventListener("click", async (e) => {
    const p = e.target.closest("[data-pick]");
    if (p) {
      $$(".pick input", el).forEach((i) => (i.checked = p.dataset.pick === "all"));
      refresh();
    }
    const q = e.target.closest("[data-act=queue]");
    if (q) {
      const ids = $$(".pick input:checked", el).map((i) => +i.value);
      if (!ids.length) return toast("Pick at least one GigaPan");
      q.disabled = true;
      try {
        const { items } = await api("/api/items", { method: "POST", body: { ids, options: readOptions($(".options", el)) } });
        items.forEach((it) => state.items.set(it.id, it));
        renderBar();
        toast(ids.length === 1 ? "Queued 1 GigaPan" : `Queued ${num(ids.length)} GigaPans`);
        navigate("/library");
      } catch (err) {
        toast(err.message);
        q.disabled = false;
      }
    }
  });
}

// ---- library ----------------------------------------------------------------------------------------------
function viewLibrary() {
  document.title = "Library · Grout";
  const view = $("#view");
  let filter = "all";
  const draw = () => {
    const items = [...state.items.values()].sort((a, b) => {
      const rank = (x) => ({ running: 0, queued: 1, paused: 2, error: 3, done: 4 })[x.state] ?? 5;
      return rank(a) - rank(b) || (b.finished || b.created) - (a.finished || a.created);
    });
    const shown = items.filter((x) =>
      filter === "all" ? true : filter === "active" ? ["running", "queued", "paused"].includes(x.state) : filter === "done" ? x.state === "done" : x.state === "error",
    );
    const total = items.reduce((s, x) => s + (x.size || 0), 0);
    view.innerHTML = `<section class="wrap">
      <div class="shelf-head">
        <div><h1 class="title">Library</h1>
          <p class="byline">${items.length ? `${num(items.length)} ${items.length === 1 ? "GigaPan" : "GigaPans"}, ${bytes(total)} of TIFFs` : "Nothing saved yet"}</p></div>
        ${
          items.length
            ? `<div class="segmented" role="group" aria-label="Show" data-name="filter">
          ${[["all", "All"], ["active", "Downloading"], ["done", "Saved"], ["error", "Failed"]].map(([v, l]) => `<button type="button" data-value="${v}" aria-pressed="${filter === v}">${l}</button>`).join("")}
        </div>`
            : ""
        }
      </div>
      ${
        items.length
          ? `<div class="shelf">${shown.map(panoRow).join("") || `<p class="muted">Nothing here right now.</p>`}</div>`
          : `<div class="empty"><p class="lede">Downloads land here with their files, snapshots and a zoomable viewer.</p><a class="btn primary" href="/" data-link>Paste a GigaPan link</a></div>`
      }
    </section>`;
    bindSegmented(view, (n, v) => {
      filter = v;
      draw();
    });
    $$("canvas[data-mosaic]", view).forEach((c) => watchMosaic(c, state.items.get(+c.dataset.mosaic)));
  };
  draw();
  let pending = false;
  state.onItem = (it) => {
    const row = $(`.pano[data-id="${it.id}"]`);
    if (row && row.dataset.state === it.state) {
      $(".state", row).textContent = stateLabel(it);
      const bar = $(".bar-progress i", row);
      if (bar) bar.style.setProperty("--p", `${pct(it)}%`);
      return;
    }
    if (!pending) {
      pending = true;
      requestAnimationFrame(() => {
        pending = false;
        cleanups.forEach((f) => f());
        cleanups = [];
        draw();
      });
    }
  };
  state.onRemoved = () => draw();
}

const pct = (it) => (it.progress?.tiles_total ? (100 * (it.progress.tiles_done || 0)) / it.progress.tiles_total : 0);

function panoRow(it) {
  const active = ["running", "queued", "paused"].includes(it.state);
  const media = active ? `<canvas data-mosaic="${it.id}"></canvas>` : it.width ? previewImg(it.id, 1180) : it.thumb ? `<img src="${esc(it.thumb)}" alt="" loading="lazy">` : "";
  const ratio = it.width && it.height ? `aspect-ratio:${it.width} / ${it.height}` : "aspect-ratio:4 / 1";
  return `<a class="pano" href="/item/${it.id}" data-link data-id="${it.id}" data-state="${it.state}">
    <div class="strip" style="${ratio}">${media}</div>
    <div class="pano-meta"><h2>${esc(it.name)}</h2><span class="state ${it.state}">${esc(stateLabel(it))}</span></div>
    <div class="pano-facts">
      ${it.owner ? `<span>${esc(it.owner)}</span>` : ""}
      ${it.width ? `<span>${num(it.width)} × ${num(it.height)} px</span><span>${pixels(it.width, it.height)}</span>` : ""}
      ${it.size ? `<span>${bytes(it.size)}</span>` : ""}
      ${it.parts ? `<span>${it.parts} parts</span>` : ""}
      ${it.snapshots ? `<span>${it.snapshots} ${it.snapshots === 1 ? "snapshot" : "snapshots"}</span>` : ""}
    </div>
    ${active ? `<div class="bar-progress"><i style="--p:${pct(it)}%"></i></div>` : ""}
    ${it.state === "error" ? `<p class="small" style="margin:0;color:var(--bad)">${esc(it.error)}</p>` : ""}
  </a>`;
}

// ---- item -------------------------------------------------------------------------------------------------
async function viewItem(idStr) {
  const id = +idStr;
  const view = $("#view");
  let it;
  try {
    it = await api(`/api/items/${id}`);
  } catch (err) {
    view.innerHTML = `<section class="wrap"><a class="back" href="/library" data-link>${icon("back")} Library</a><p class="error-line">${esc(err.message)}</p></section>`;
    return;
  }
  document.title = `${it.name} · Grout`;
  const busy = (x) => ["running", "queued", "paused"].includes(x.state);
  // overlays stay off while the mosaic fills in, and come on once it's saved
  let showParts = !busy(it), showSnaps = !busy(it), mosaic = null;
  const draw = () => {
    mosaic?.stop();
    mosaic = null;
    const info = it.info || {};
    const snaps = info.snapshots || [];
    const parts = it.outputs.filter((o) => o.kind === "part");
    const active = ["running", "queued", "paused"].includes(it.state);
    const master = it.outputs.find((o) => o.kind === "master");
    view.innerHTML = `<section class="wrap item">
      <div><a class="back" href="/library" data-link>${icon("back")} Library</a>
      <div class="strip hero-strip ${showParts ? "show-parts" : ""} ${showSnaps ? "show-snaps" : ""} ${snaps.length > 8 ? "many" : ""}" style="${stripStyle(it.width || 4, it.height || 1, 520)}">
        ${active ? `<canvas></canvas>` : it.width ? previewImg(id, (520 * it.width) / it.height, false) : `<img src="${esc(it.thumb || it.preview || "")}" alt="">`}
        ${it.width ? stripOverlay(it, parts, snaps) : ""}
      </div></div>
      <div class="sheet-head">
        <div><h1 class="title">${esc(it.name)}</h1>
          <p class="byline">${it.owner ? `by ${esc(it.owner)}. ` : ""}${info.url ? `<a href="${esc(info.url)}" target="_blank" rel="noopener">See it on GigaPan</a>` : ""}</p></div>
        <div class="toggles">
          ${parts.length ? `<button class="chip" data-toggle="parts" aria-pressed="${showParts}">Parts</button>` : ""}
          ${snaps.length ? `<button class="chip" data-toggle="snaps" aria-pressed="${showSnaps}">Snapshots</button>` : ""}
        </div>
      </div>
      <div class="actions" data-actions>
        ${it.zoom ? `<a class="btn primary big" href="/view/${id}" data-link>${icon("view")} Explore</a>` : ""}
        ${master ? `<a class="btn big" href="${esc(master.url)}" download>${icon("download")} TIFF, ${bytes(master.size)}</a>` : ""}
        ${it.state === "running" || it.state === "queued" ? `<button class="btn big" data-item-act="pause">${icon("pause")} Pause</button>` : ""}
        ${it.state === "paused" ? `<button class="btn big primary" data-item-act="resume">${icon("play")} Resume</button>` : ""}
        ${it.state === "error" ? `<button class="btn big primary" data-item-act="resume">${icon("retry")} Try again</button>` : ""}
      </div>
      ${it.state === "error" ? `<p class="error-line" style="margin:0">${esc(it.error)}</p>` : ""}
      ${active ? `<div class="tiles facts live" data-live>${liveFacts(it)}</div>` : ""}
      <div class="split-2">
        <div style="display:grid;gap:28px">
          ${it.outputs.length ? `<div style="display:grid;gap:12px"><h2 class="heading">Files</h2><div class="tiles files">${it.outputs.filter((o) => o.kind !== "snapshot").map((o) => fileRow(o, it)).join("")}${snapRow(it)}</div>
            ${it.dir ? `<p class="small muted" style="margin:0">Saved in the folder <span class="path">${esc(it.dir)}</span></p>` : ""}</div>` : ""}
          ${snapGallery(it, snaps)}
        </div>
        <div class="details" style="display:grid;gap:28px">
          <div style="display:grid;gap:12px"><h2 class="heading">Details</h2>
            <dl>
              ${it.width ? `<dt>Size</dt><dd>${num(it.width)} × ${num(it.height)} px, ${pixels(it.width, it.height)}</dd>` : ""}
              ${info.uploaded ? `<dt>Uploaded</dt><dd>${esc(date(info.uploaded))}</dd>` : ""}
              ${info.taken ? `<dt>Taken</dt><dd>${esc(date(info.taken))}</dd>` : ""}
              ${info.views ? `<dt>Views</dt><dd>${num(info.views)}</dd>` : ""}
              ${info.tags?.length ? `<dt>Tags</dt><dd>${info.tags.map(esc).join(", ")}</dd>` : ""}
              ${info.description ? `<dt>About</dt><dd><div class="about">${esc(info.description)}</div>${info.description.length > 380 ? `<button class="linklike small" data-act="more">Show all</button>` : ""}</dd>` : ""}
              ${it.progress?.elapsed && it.state === "done" ? `<dt>Downloaded in</dt><dd>${duration(it.progress.elapsed)}${it.progress.reconstructed ? `, ${num(it.progress.reconstructed)} tiles rebuilt from the level above` : ""}</dd>` : ""}
            </dl></div>
          ${
            it.state === "done" && it.width
              ? `<div style="display:grid;gap:12px"><h2 class="heading">Make the extras again</h2>
            ${optionsForm({ ...state.config.defaults, ...it.options }, { width: it.width, height: it.height, snapshots: snaps.length, prefix: "re" })}
            <div><button class="btn" data-act="extras">Make them</button></div></div>`
              : ""
          }
          <details><summary>Activity</summary><pre class="log" style="margin-top:10px">${esc((it.log || []).join("\n")) || "No activity yet."}</pre></details>
          <div class="row" data-remove>
            <button class="btn quiet danger" data-act="ask-remove">${icon("trash")} Remove from library</button>
          </div>
        </div>
      </div>
    </section>`;
    if (active) {
      mosaic = watchMosaic($(".hero-strip canvas", view), it);
    }
    $$(".options", view).forEach((x) => (x.querySelector('[name="pyramid"]')?.closest(".option")?.remove()));
    bindSegmented(view, (name, value) => {
      if (name !== "split" || !it.width) return;
      const o = { ...state.config.defaults, ...it.options };
      const preview = planParts(it.width, it.height, value, o.split_max_mp, o.split_overlap);
      $(".hero-strip .overlay", view).outerHTML = stripOverlay(it, preview, snaps);
    });
    bindItemActs($("[data-actions]", view), id);
  };
  draw();
  view.addEventListener("click", async (e) => {
    const t = e.target.closest("[data-toggle]");
    if (t) {
      const on = t.getAttribute("aria-pressed") !== "true";
      t.setAttribute("aria-pressed", String(on));
      if (t.dataset.toggle === "parts") showParts = on;
      else showSnaps = on;
      $(".hero-strip", view).classList.toggle(t.dataset.toggle === "parts" ? "show-parts" : "show-snaps", on);
    }
    const a = e.target.closest("[data-act]");
    if (!a) return;
    if (a.dataset.act === "more") {
      const about = $(".about", view);
      about.classList.toggle("open");
      a.textContent = about.classList.contains("open") ? "Show less" : "Show all";
      return;
    }
    if (a.dataset.act === "extras") {
      a.disabled = true;
      try {
        it = await api(`/api/items/${id}/extras`, { method: "POST", body: { options: readOptions($(".options", view)) } });
        toast("Making the extras again");
        draw();
      } catch (err) {
        toast(err.message);
        a.disabled = false;
      }
    } else if (a.dataset.act === "ask-remove") {
      $("[data-remove]", view).innerHTML = `<span class="small muted">Remove “${esc(it.name)}”?</span>
        <button class="btn" data-act="remove-keep">Keep the files</button>
        <button class="btn danger" data-act="remove-files">${icon("trash")} Delete the files too</button>
        <button class="btn quiet" data-act="remove-cancel">Cancel</button>`;
    } else if (a.dataset.act === "remove-cancel") {
      draw();
    } else if (a.dataset.act === "remove-keep" || a.dataset.act === "remove-files") {
      try {
        await api(`/api/items/${id}?files=${a.dataset.act === "remove-files"}`, { method: "DELETE" });
        state.items.delete(id);
        toast(a.dataset.act === "remove-files" ? "Removed and deleted the files" : "Removed from the library");
        navigate("/library");
      } catch (err) {
        toast(err.message);
      }
    }
  });
  state.onItem = async (s) => {
    if (s.id !== id) return;
    const wasActive = busy(it);
    const isActive = busy(s);
    if (wasActive && !isActive) showParts = showSnaps = true;
    if (isActive && wasActive && s.state === it.state) {
      Object.assign(it, s);
      const live = $("[data-live]", view);
      if (live) live.innerHTML = liveFacts(it);
      return;
    }
    try {
      it = await api(`/api/items/${id}`);
      draw();
    } catch {}
  };
  state.onRemoved = (rid) => rid === id && navigate("/library");
}

function fileRow(o, it) {
  const label = {
    master: [`Full resolution, ${o.levels > 1 ? `with ${o.levels - 1} zoom levels` : "single level"}`, `${num(o.width)} × ${num(o.height)} px, lossless`],
    part: [`Part ${o.index} of ${o.of}`, `x ${num(o.x)} to ${num(o.x + o.width)}${o.y ? `, y ${num(o.y)} to ${num(o.y + o.height)}` : ""}, ${num(o.width)} × ${num(o.height)} px`],
    overview: ["Overview", `${num(o.width)} × ${num(o.height)} px JPEG`],
    snapshot: [`Snapshot: ${o.name || "untitled"}`, `${num(o.width)} × ${num(o.height)} px JPEG`],
    info: ["Metadata", "Everything GigaPan said about it, as JSON"],
  }[o.kind] || [o.kind, ""];
  return `<div class="file" ${o.kind === "part" ? `data-part-row="${o.index}"` : ""}>
    <div class="name"><strong title="${esc(o.file)}">${esc(label[0])}</strong><span>${esc(label[1])}</span></div>
    <span class="size">${bytes(o.size)}</span>
    <a class="btn quiet" href="${esc(o.url)}" download aria-label="Download ${esc(o.file)}">${icon("download")}</a>
  </div>`;
}

function snapRow(it) {
  const crops = it.outputs.filter((o) => o.kind === "snapshot");
  if (!crops.length) return "";
  const total = crops.reduce((s, o) => s + (o.size || 0), 0);
  return `<div class="file">
    <div class="name"><strong>Snapshot crops</strong><span>${num(crops.length)} full-resolution ${crops.length === 1 ? "JPEG" : "JPEGs"}, in the Snapshots folder</span></div>
    <span class="size">${bytes(total)}</span>
    <a class="btn quiet" href="/api/items/${it.id}/snapshots.zip" download aria-label="Download all snapshot crops">${icon("download")}</a>
  </div>`;
}

function snapGallery(it, snaps) {
  if (!snaps.length) return "";
  const crops = Object.fromEntries(it.outputs.filter((o) => o.kind === "snapshot").map((o) => [o.snapshot, o]));
  return `<div style="display:grid;gap:12px"><h2 class="heading">Snapshots</h2>
    <p class="small muted" style="margin:0">Places people marked on the panorama on GigaPan.</p>
    <div class="snaps">${snaps
      .map((s) => {
        const c = crops[s.id];
        const href = it.zoom ? `/view/${it.id}#snap-${s.id}` : c ? c.url : "#";
        return `<a href="${esc(href)}" ${it.zoom ? "data-link" : c ? "download" : ""}>
          ${c ? `<img src="${esc(c.url)}" alt="" loading="lazy">` : ""}
          <strong>${esc(s.name || "Untitled snapshot")}</strong>
          <span class="small muted">${s.owner ? `by ${esc(s.owner)}, ` : ""}${num(s.x1 - s.x0)} × ${num(s.y1 - s.y0)} px</span>
        </a>`;
      })
      .join("")}</div></div>`;
}

// ---- viewer -----------------------------------------------------------------------------------------------
function loadOSD() {
  if (window.OpenSeadragon) return Promise.resolve();
  return new Promise((ok, fail) => {
    const s = document.createElement("script");
    s.src = `/static/vendor/openseadragon/openseadragon.min.js?v=${document.querySelector('meta[name="grout-version"]').content}`;
    s.onload = ok;
    s.onerror = () => fail(new Error("Couldn't load the viewer."));
    document.head.append(s);
  });
}

async function viewViewer(idStr) {
  const id = +idStr;
  const view = $("#view");
  view.innerHTML = `<div class="viewer-page"><div id="osd" aria-label="Zoomable panorama"></div>
    <div class="viewer-bar">
      <a class="vbtn" href="/item/${id}" data-link aria-label="Back">${icon("back")}</a>
      <span class="title-pill" id="vtitle">Loading…</span><span class="grow"></span>
      <button class="vbtn" id="vsnaps" aria-pressed="true" hidden>${icon("target")}<span class="label">Snapshots</span></button>
      <button class="vbtn" id="vcrop" aria-pressed="false">${icon("crop")}<span class="label">Crop</span></button>
      <button class="vbtn" id="vone" title="Actual pixels">${icon("one")}<span class="label">100%</span></button>
      <button class="vbtn" id="vfull" aria-label="Full screen">${icon("full")}</button>
    </div></div>`;
  let info;
  try {
    [info] = await Promise.all([api(`/api/items/${id}/viewer`), loadOSD()]);
  } catch (err) {
    $("#vtitle").textContent = err.message;
    return;
  }
  document.title = `${info.name} · Grout`;
  $("#vtitle").textContent = info.name;
  const osd = OpenSeadragon({
    element: $("#osd"),
    showNavigationControl: false,
    showNavigator: true,
    navigatorPosition: "BOTTOM_RIGHT",
    navigatorSizeRatio: 0.18,
    animationTime: 0.7,
    springStiffness: 8,
    maxZoomPixelRatio: 3,
    visibilityRatio: 0.85,
    constrainDuringPan: true,
    minZoomImageRatio: 0.8,
    imageLoaderLimit: 10,
    gestureSettingsMouse: { clickToZoom: false, dblClickToZoom: true },
    tileSources: {
      width: info.width,
      height: info.height,
      tileSize: info.tileSize,
      tileOverlap: 0,
      minLevel: info.minLevel,
      maxLevel: info.maxLevel,
      getTileUrl: (l, x, y) => `/api/items/${id}/tiles/${l - info.offset}/${x}_${y}.jpg`,
    },
  });
  cleanups.push(() => osd.destroy());
  const page = $(".viewer-page");

  // snapshots
  const snaps = info.snapshots || [];
  const snapEls = [];
  const flyTo = (s) => {
    const pad = Math.max(s.x1 - s.x0, s.y1 - s.y0) * 0.35;
    osd.viewport.fitBounds(osd.viewport.imageToViewportRectangle(s.x0 - pad, s.y0 - pad, s.x1 - s.x0 + 2 * pad, s.y1 - s.y0 + 2 * pad));
  };
  osd.addHandler("open", () => {
    snaps.forEach((s) => {
      const el = document.createElement("div");
      el.className = "vsnap";
      el.innerHTML = `<span>${esc(s.name || "Snapshot")}</span>`;
      el.title = `${s.name || "Snapshot"}${s.owner ? ` by ${s.owner}` : ""}`;
      new OpenSeadragon.MouseTracker({ element: el, clickHandler: () => flyTo(s) });
      osd.addOverlay({ element: el, location: osd.viewport.imageToViewportRectangle(s.x0, s.y0, s.x1 - s.x0, s.y1 - s.y0) });
      snapEls.push(el);
    });
    const m = location.hash.match(/^#snap-(\d+)$/);
    const target = m && snaps.find((s) => s.id === +m[1]);
    if (target) setTimeout(() => flyTo(target), 300);
  });
  if (snaps.length) {
    const b = $("#vsnaps");
    b.hidden = false;
    b.addEventListener("click", () => {
      const on = b.getAttribute("aria-pressed") !== "true";
      b.setAttribute("aria-pressed", String(on));
      snapEls.forEach((el) => (el.style.display = on ? "" : "none"));
      let list = $(".snap-list", page);
      if (on && snaps.length > 1 && !list) {
        list = document.createElement("div");
        list.className = "snap-list";
        list.innerHTML = snaps.map((s, i) => `<button data-i="${i}">${esc(s.name || "Snapshot")}<small>${s.owner ? esc(s.owner) : ""}</small></button>`).join("");
        list.addEventListener("click", (e) => {
          const x = e.target.closest("button");
          if (x) flyTo(snaps[+x.dataset.i]);
        });
        page.append(list);
      } else if (!on && list) list.remove();
    });
  }

  $("#vone").addEventListener("click", () => osd.viewport.zoomTo(osd.viewport.imageToViewportZoom(1)));
  $("#vfull").addEventListener("click", () => (document.fullscreenElement ? document.exitFullscreen() : page.requestFullscreen?.()));

  // crop
  const cropBtn = $("#vcrop");
  let crop = null, box = null, panel = null, dragging = null;
  const toImage = (ev) => {
    const r = osd.element.getBoundingClientRect();
    return osd.viewport.viewerElementToImageCoordinates(new OpenSeadragon.Point(ev.clientX - r.left, ev.clientY - r.top));
  };
  const drawBox = () => {
    if (!crop) return;
    const a = osd.viewport.imageToViewerElementCoordinates(new OpenSeadragon.Point(crop.x, crop.y));
    const b = osd.viewport.imageToViewerElementCoordinates(new OpenSeadragon.Point(crop.x + crop.w, crop.y + crop.h));
    if (!box) {
      box = document.createElement("div");
      box.className = "crop-box";
      page.append(box);
    }
    Object.assign(box.style, { left: `${a.x}px`, top: `${a.y}px`, width: `${b.x - a.x}px`, height: `${b.y - a.y}px` });
  };
  const showPanel = () => {
    if (!panel) {
      panel = document.createElement("div");
      panel.className = "crop-panel";
      page.append(panel);
    }
    panel.innerHTML = crop
      ? `<span class="dims">${num(crop.w)} × ${num(crop.h)} px</span>
        <a class="vbtn" style="background:#8cc7ae;color:#0f241b" href="/api/items/${id}/crop.jpg?x=${crop.x}&y=${crop.y}&w=${crop.w}&h=${crop.h}&download=1" download>${icon("download")} Save JPEG</a>
        <button class="vbtn" data-c="clear">Clear</button><button class="vbtn" data-c="done">Done</button>`
      : `<span class="dims">Drag across the part you want</span><button class="vbtn" data-c="done">Done</button>`;
  };
  const setCrop = (on) => {
    cropBtn.setAttribute("aria-pressed", String(on));
    osd.setMouseNavEnabled(!on);
    osd.element.style.cursor = on ? "crosshair" : "";
    if (on) showPanel();
    else {
      crop = null;
      box?.remove();
      panel?.remove();
      box = panel = null;
    }
  };
  cropBtn.addEventListener("click", () => setCrop(cropBtn.getAttribute("aria-pressed") !== "true"));
  page.addEventListener("click", (e) => {
    const c = e.target.closest("[data-c]");
    if (!c) return;
    if (c.dataset.c === "done") setCrop(false);
    if (c.dataset.c === "clear") {
      crop = null;
      box?.remove();
      box = null;
      showPanel();
    }
  });
  osd.element.addEventListener("pointerdown", (e) => {
    if (cropBtn.getAttribute("aria-pressed") !== "true") return;
    dragging = toImage(e);
    osd.element.setPointerCapture(e.pointerId);
  });
  osd.element.addEventListener("pointermove", (e) => {
    if (!dragging) return;
    const p = toImage(e);
    const x0 = Math.max(0, Math.min(dragging.x, p.x)), y0 = Math.max(0, Math.min(dragging.y, p.y));
    const x1 = Math.min(info.width, Math.max(dragging.x, p.x)), y1 = Math.min(info.height, Math.max(dragging.y, p.y));
    crop = { x: Math.round(x0), y: Math.round(y0), w: Math.max(1, Math.round(x1 - x0)), h: Math.max(1, Math.round(y1 - y0)) };
    drawBox();
  });
  osd.element.addEventListener("pointerup", () => {
    if (!dragging) return;
    dragging = null;
    if (crop && (crop.w < 4 || crop.h < 4)) {
      crop = null;
      box?.remove();
      box = null;
    }
    showPanel();
  });
  osd.addHandler("animation", drawBox);
  osd.addHandler("resize", drawBox);
  const onKey = (e) => {
    if (e.target.closest("input,textarea")) return;
    if (e.key === "Escape" && cropBtn.getAttribute("aria-pressed") === "true") setCrop(false);
    if (e.key === "c") setCrop(cropBtn.getAttribute("aria-pressed") !== "true");
    if (e.key === "s" && snaps.length) $("#vsnaps").click();
  };
  document.addEventListener("keydown", onKey);
  cleanups.push(() => document.removeEventListener("keydown", onKey));
}

// ---- login ------------------------------------------------------------------------------------------------
function viewLogin() {
  $("#bar").hidden = true;
  $("#view").innerHTML = `<section class="wrap"><form class="login" id="login">
    <a class="wordmark" href="/" aria-label="Grout">${[..."Grout"].map((c) => `<span>${c}</span>`).join("")}</a>
    <h1 class="title">Sign in</h1>
    <label class="sr-only" for="pw">Password</label>
    <input id="pw" type="password" autocomplete="current-password" placeholder="Password" required>
    <button class="btn primary big" type="submit">Sign in</button>
    <p class="error-line" id="login-err" hidden></p>
  </form></section>`;
  $("#pw").focus();
  $("#login").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await api("/api/login", { method: "POST", body: { password: $("#pw").value } });
      await boot(true);
      navigate("/", true);
    } catch (err) {
      const el = $("#login-err");
      el.hidden = false;
      el.textContent = err.message;
    }
  });
}

// ---- live updates & boot -------------------------------------------------------------------------------
let events = null;
function connect() {
  events?.close();
  events = new EventSource("/api/events");
  events.onmessage = (e) => {
    const ev = JSON.parse(e.data);
    if (ev.type === "item") {
      const prev = state.items.get(ev.item.id);
      state.items.set(ev.item.id, ev.item);
      if (!prev || prev.state !== ev.item.state) renderBar();
      state.onItem?.(ev.item);
    } else if (ev.type === "removed") {
      state.items.delete(ev.id);
      renderBar();
      state.onRemoved?.(ev.id);
    }
  };
}

async function boot(again = false) {
  state.config = await api("/api/config");
  try {
    const { items } = await api("/api/items");
    state.items = new Map(items.map((i) => [i.id, i]));
    connect();
  } catch {
    if (!again) return render();
  }
  if (!again) render();
}

boot().catch((err) => {
  $("#view").innerHTML = `<section class="wrap"><p class="error-line">${esc(err.message)}</p></section>`;
});
