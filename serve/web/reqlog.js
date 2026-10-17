// serve/web/reqlog.js - the LOGS tab: what the server received, what the model wrote and what happened in between.
// The data is the server's request log (serve/reqlog.py): GET /api/reqlog?after=<id> for the events, /export for a
// file, POST /clear. Nothing here is stored in the browser (the log holds people's prompts) except the chosen file
// format. Every piece of log text goes into the page with textContent / text nodes, never as HTML.
//
//   * events arrive by polling (about once a second, only while this tab is shown), are queued and drawn in small
//     batches with requestAnimationFrame; the DOM only grows at the end (a request's card grows in place);
//   * a long text is cut before it reaches the DOM ("Show all" adds the rest in slices of 100 KB per frame);
//   * Find searches the full text of every block (also the part a clipped block hides) and marks what is drawn.
"use strict";

(() => {
const g = (id) => document.getElementById(id);
const el = (tag, cls, text) => {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text != null) e.textContent = text;
  return e;
};

const POLL_MS = 1000, MAX_BACKOFF_MS = 15000, FIRST_MAX_CHARS = 4 << 20;
const CLIP_CHARS = 4000, CLIP_LINES = 60, SLICE = 100000;   // a block longer than this is clipped; "Show all" feeds SLICE per frame
const MAX_HITS = 5000;                                       // highlights (and the counter) stop here
const MAX_CHARS = 6000000;                                   // the page's own memory: oldest cards go first
const MAX_ITEMS = 4000;                                      // ... and so do too many cards / lines (each one is DOM)
const MAX_QUEUE = 20000;                                     // events waiting to be drawn: the oldest beyond this are skipped
const FRAME_MS = 8, FRAME_EVENTS = 80;                       // work per animation frame
const EVENT_COST = 96;                                       // as the server counts an event beyond its text
const MERGE = new Set(["reasoning", "content"]);

const S = {
  active: false, timer: 0, polling: false, fails: 0, gen: 0, keyWarned: false,
  after: 0, epoch: null, enabled: true, state: "live",
  paused: false, held: [], heldChars: 0, heldDropped: 0,
  queue: [], qi: 0, raf: 0,
  items: [], cards: new Map(), chars: 0, shown: 0, trimmed: 0, note: null,
  following: true, top: 0, pumped: new Set(), labels: new Set(),
  dropped: {events: 0, chars: 0}, skipped: 0, msgTimer: 0, saving: false,
  find: {q: "", re: null, id: 0, hits: [], capped: false, cur: -1, curMark: null, timer: 0, nav: 0},
};

const reduced = () => matchMedia("(prefers-reduced-motion: reduce)").matches;
const num = (n) => fmt(n);
const p2 = (n) => String(n).padStart(2, "0");
function clock(t, ms) {
  const d = new Date(t * 1000);
  return `${p2(d.getHours())}:${p2(d.getMinutes())}:${p2(d.getSeconds())}` + (ms ? `.${String(d.getMilliseconds()).padStart(3, "0")}` : "");
}
function dayClock(t) {
  const d = new Date(t * 1000);
  const day = d.toDateString() === new Date().toDateString() ? "" : `${d.getFullYear()}-${p2(d.getMonth() + 1)}-${p2(d.getDate())} `;
  return day + clock(t, false);
}
function timeEl(t, ms) {
  const e = el("time", "rl-time", ms ? clock(t, true) : dayClock(t));
  try { e.dateTime = new Date(t * 1000).toISOString(); } catch (err) { /* a bad time stays text */ }
  return e;
}
const weight = (ev) => EVENT_COST + (ev.text ? ev.text.length : 0) + (ev.data ? 64 : 0);

// ------------------------------------------------------------------ units: one text that may be clipped
// The whole text is kept in `chunks`; the page holds `fed` characters of it, in slices (block elements of at most
// about SLICE characters, so that an appended slice is the only thing laid out again).
function makeUnit(parent, cls, owner) {
  const wrap = el("div", "rl-unit");
  const box = el("div", `rl-text ${cls || ""}`.trim());
  wrap.append(box);
  parent.append(wrap);
  const u = {wrap, box, btn: null, chunks: [], len: 0, fed: 0, nl: 0, slices: [], expanded: false, ver: 0,
             hits: [], shown: [], hitsKey: "", owner};
  owner.units.push(u);
  return u;
}
function uText(u) {
  if (u.chunks.length > 1) u.chunks = [u.chunks.join("")];
  return u.chunks[0] || "";
}
function safeCut(s, n) {                                    // not between the two halves of a character
  if (n > 0 && n < s.length) {
    const c = s.charCodeAt(n - 1);
    if (c >= 0xD800 && c <= 0xDBFF) return n - 1;
  }
  return n;
}
// the longest part of s (from `from`) that fits CLIP_CHARS / CLIP_LINES in total, given what is already shown
function clipEnd(s, from, shownChars, shownLines) {
  let n = Math.min(s.length, from + Math.max(0, CLIP_CHARS - shownChars));
  let lines = shownLines;
  for (let i = from; i < n; i++) {
    if (s.charCodeAt(i) === 10 && ++lines > CLIP_LINES - 1) { n = i; break; }
  }
  return safeCut(s, n);
}
function countNl(s, a, b) {
  let n = 0;
  for (let i = a; i < b; i++) if (s.charCodeAt(i) === 10) n++;
  return n;
}
function newSlice(u, start) {
  const sl = {el: el("div", "rl-slice"), start, end: start, key: ""};
  u.box.append(sl.el);
  u.slices.push(sl);
  return sl;
}
function feed(u, text, fresh) {                             // text continues what is shown
  let sl = u.slices[u.slices.length - 1];
  if (!sl || fresh || sl.end - sl.start >= SLICE) sl = newSlice(u, u.fed);
  sl.el.append(document.createTextNode(text));
  sl.end += text.length;
  u.fed += text.length;
}
function uAppend(u, s) {
  if (!s) return;
  const complete = u.fed === u.len;                         // all of the text so far is shown
  u.chunks.push(s);
  u.len += s.length;
  u.ver++;
  if (u.expanded) { S.pumped.add(u); schedule(); }
  else if (complete) {
    const n = clipEnd(s, 0, u.fed, u.nl);
    if (n > 0) { u.nl += countNl(s, 0, n); feed(u, s.slice(0, n)); }
  }
  S.labels.add(u);
}
function pump(u, budget) {                                  // "Show all": the next piece of the text
  const full = uText(u), last = u.slices[u.slices.length - 1];
  const open = !!last && last.end - last.start < SLICE / 2;    // the clipped start of the text: carry on in the same slice
  const room = Math.min(budget, open ? SLICE - (last.end - last.start) : SLICE);
  let end = Math.min(u.len, u.fed + room);
  if (end < u.len) {                                        // a slice ends at a line end when there is one
    const nl = full.lastIndexOf("\n", end - 1);
    end = nl >= u.fed + room / 2 ? nl + 1 : safeCut(full, end);
  }
  if (end > u.fed) feed(u, full.slice(u.fed, end), !open);
}
function expand(u) {
  if (u.expanded) return;
  u.expanded = true;
  S.pumped.add(u);
  updateBtn(u);
  schedule();
}
function collapse(u) {
  u.expanded = false;
  S.pumped.delete(u);
  const full = uText(u), n = clipEnd(full, 0, 0, 0);
  u.box.textContent = "";
  u.slices = [];
  u.fed = 0;
  u.nl = countNl(full, 0, n);
  if (n > 0) feed(u, full.slice(0, n));
  updateBtn(u);
  markFind(u);
}
function updateBtn(u) {
  const need = u.expanded || u.fed < u.len;
  if (!need) { if (u.btn) u.btn.hidden = true; return; }
  if (!u.btn) {
    u.btn = el("button", "st-btn st-btn--secondary rl-more");
    u.btn.type = "button";
    u.btn.onclick = () => {
      S.following = false;                                  // the reader is looking at this block: stay here
      updateLatest();
      if (u.expanded) { collapse(u); u.btn.scrollIntoView({block: "nearest"}); } else expand(u);
      u.btn.focus({preventScroll: true});
    };
    u.wrap.append(u.btn);
  }
  u.btn.hidden = false;
  u.btn.setAttribute("aria-expanded", String(u.expanded));
  const label = !u.expanded ? t("rl.more", {n: num(u.len)})
    : u.fed < u.len ? `${t("rl.less")} (${t("rl.loading", {p: Math.floor((100 * u.fed) / u.len)})})` : t("rl.less");
  if (u.btn.textContent !== label) u.btn.textContent = label;
}

// ------------------------------------------------------------------ cards, blocks and rows
const stream = () => g("rl-stream");
function addItem(elm, card) {
  const item = {el: elm, units: [], chars: 0, events: 0, card: card || null};
  S.items.push(item);
  stream().append(elm);
  g("rl-empty").hidden = true;
  return item;
}
const levelOf = (ev) => {
  const l = String((ev.data && ev.data.level) || "info").toLowerCase();
  return l.startsWith("err") ? "error" : l.startsWith("warn") ? "warn" : "info";
};
const LEVEL_LABEL = {info: "INFO", warn: "WARN", error: "ERR"};

function gpuText(d) {
  const bits = [];
  if (d.gpu_used_mib != null) bits.push(t("rl.g.mem", {used: num(d.gpu_used_mib), total: d.gpu_total_mib != null ? num(d.gpu_total_mib) : "?"}));
  if (d.gpu_util_pct != null) bits.push(t("rl.g.util", {n: num(d.gpu_util_pct)}));
  if (d.gpu_temp_c != null) bits.push(t("rl.g.temp", {n: num(d.gpu_temp_c)}));
  if (d.gpu_power_w != null) bits.push(t("rl.g.power", {n: num(d.gpu_power_w)}));
  if (d.ram_used_gib != null) bits.push(t("rl.g.ram", {used: fmt(d.ram_used_gib, 1), total: d.ram_total_gib != null ? fmt(d.ram_total_gib, 1) : "?"}));
  if (d.in_flight != null) bits.push(t("rl.g.flight", {n: num(d.in_flight)}));
  return bits.join("  ·  ") || "GPU";
}
const valText = (v) => (v !== null && typeof v === "object" ? JSON.stringify(v) : String(v));
function lines(data, skip) {                                // key: value, one per line
  return Object.entries(data || {}).filter(([k, v]) => v != null && !(skip || []).includes(k))
    .map(([k, v]) => `${t("rl.f." + k) === "rl.f." + k ? k : t("rl.f." + k)}: ${valText(v)}`).join("\n");
}

function addRow(parent, item, ev) {                         // an engine / server / GPU line
  const level = ev.kind === "gpu" ? "info" : levelOf(ev);
  const row = el("div", "rl-row");
  row.dataset.level = level;
  row.dataset.kind = ev.kind;
  row.append(timeEl(ev.t, true),
             el("span", "rl-tag", t("rl.k." + ev.kind)),
             el("span", "rl-lvl", LEVEL_LABEL[level]));
  const u = makeUnit(row, ev.kind === "gpu" ? "" : "rl-text--row", item);
  uAppend(u, ev.kind === "gpu" ? gpuText(ev.data || {}) : ev.text || "");
  parent.append(row);
  return row;
}

function makeCard(id, ev) {
  const root = el("article", "rl-card");
  root.setAttribute("aria-label", t("rl.card", {id}));
  root.dataset.status = "running";
  const head = el("header", "rl-card__head");
  const chip = el("span", "rl-chip", t("rl.s.running"));
  const ep = el("span", "rl-ep");
  const meta = el("span", "rl-meta");
  head.append(el("h2", "rl-id", id), chip, ep, meta);
  const body = el("div", "rl-card__body");
  root.append(head, body);
  const card = {id, el: root, body, chip, ep, meta, status: "running", last: null, item: null, t0: ev.t,
                client: "", stream: null, dur: null, tps: null};
  card.item = addItem(root, card);
  S.cards.set(id, card);
  drawMeta(card);
  return card;
}
function drawMeta(card) {
  card.el.dataset.status = card.status;
  card.chip.textContent = t("rl.s." + card.status);
  const parts = [dayClock(card.t0)];
  if (card.client) parts.push(card.client);
  if (card.stream != null) parts.push(card.stream ? t("rl.streaming") : t("rl.plain"));
  if (card.dur != null) parts.push(t("rl.dur", {s: fmt(card.dur, card.dur < 10 ? 2 : 1)}));
  if (card.tps != null) parts.push(t("rl.tps", {n: fmt(card.tps, 1)}));
  card.meta.replaceChildren(...parts.map((p) => el("span", "rl-meta__i", p)));
}
function setStatus(card, status) {
  const rank = {running: 0, done: 1, error: 2, cancelled: 3};
  if (rank[status] > rank[card.status]) card.status = status;
}

function addBlock(card, kind, title, ev, specs, attempt) {
  const sec = el("section", `rl-block rl-block--${kind}`);
  const head = el("div", "rl-block__head");
  head.append(el("h3", "rl-block__title", title), timeEl(ev.t, true));
  sec.append(head);
  const units = specs.map((sp) => {
    const u = makeUnit(sec, sp.cls, card.item);
    uAppend(u, sp.text);
    return u;
  });
  card.body.append(sec);
  return {kind, attempt: attempt ?? null, unit: units[units.length - 1]};
}

function drawEvent(ev) {
  S.shown++;
  const w = weight(ev);
  S.chars += w;
  if (ev.req == null) {
    const row = el("div", "rl-loose");
    const item = addItem(row, null);
    item.events = 1;
    item.chars = w;
    addRow(row, item, ev);
    return;
  }
  let card = S.cards.get(ev.req) || makeCard(ev.req, ev);
  card.item.events++;
  card.item.chars += w;
  const d = ev.data || {};
  const at = d.attempt != null ? d.attempt : null;
  const sfx = at != null ? ` (${t("rl.attempt", {n: at})})` : "";
  switch (ev.kind) {
    case "request": {
      card.t0 = ev.t;
      card.client = d.client || "";
      card.stream = d.stream != null ? !!d.stream : null;
      card.ep.textContent = [d.method, d.endpoint].filter(Boolean).join(" ");
      const params = Object.entries(d.params || {}).map(([k, v]) => `${k}: ${valText(v)}`).join("  ·  ");
      const specs = [];
      if (params) specs.push({cls: "rl-text--params", text: params});
      specs.push({cls: "", text: ev.text || ""});
      card.last = null;
      addBlock(card, "request", t("rl.k.request"), ev, specs);
      drawMeta(card);
      break;
    }
    case "reasoning":
    case "content": {
      const last = card.last;
      if (last && last.kind === ev.kind && last.attempt === at) { uAppend(last.unit, ev.text || ""); break; }
      card.last = addBlock(card, ev.kind, t("rl.k." + ev.kind) + sfx, ev, [{cls: "rl-text--prose", text: ev.text || ""}], at);
      break;
    }
    case "attempt": {
      const why = d.error ? String(d.error) : "";
      const title = d.discarded ? t("rl.att.discarded", {n: at, why}) : d.ok ? t("rl.att.ok", {n: at})
        : t("rl.att.failed", {n: at, why});
      card.last = null;
      addBlock(card, d.discarded || !d.ok ? "attempt-bad" : "attempt", title, ev,
               [{cls: "rl-text--params", text: lines(d, ["attempt", "error", "discarded", "ok"])}]);
      break;
    }
    case "repair": {
      card.last = null;
      addBlock(card, "repair", t("rl.k.repair"), ev, [{cls: "rl-text--params", text: lines(d)}, {cls: "", text: ev.text || ""}]);
      break;
    }
    case "timing": case "finish": case "cancel": case "error": {
      card.last = null;
      addBlock(card, ev.kind, t("rl.k." + ev.kind), ev, [{cls: "rl-text--params", text: lines(d) || (ev.text || "")}]);
      if (ev.kind === "timing" && d.tokens_per_s != null) card.tps = d.tokens_per_s;
      if (ev.kind === "cancel") setStatus(card, "cancelled");
      if (ev.kind === "error") setStatus(card, "error");
      if (ev.kind === "finish") {
        if (d.duration_s != null) card.dur = d.duration_s;
        const tm = d.timings || {};
        if (card.tps == null && tm.predicted_per_second != null) card.tps = tm.predicted_per_second;
        setStatus(card, d.http_status >= 400 || d.finish_reason === "error" ? "error" : "done");
      }
      drawMeta(card);
      break;
    }
    default: {                                              // gpu, engine, server and anything newer: a compact row
      card.last = null;
      const wrap = addRow(card.body, card.item, ev.kind === "gpu" || ev.kind === "engine" || ev.kind === "server" ? ev : {...ev, kind: "server"});
      wrap.classList.add("rl-row--in");
    }
  }
}

// ------------------------------------------------------------------ batches, follow mode, memory
function schedule() {
  if (!S.raf) S.raf = requestAnimationFrame(drain);
}
function drain() {
  S.raf = 0;
  const t0 = performance.now();
  let n = 0, drew = false;
  while (S.qi < S.queue.length && n < FRAME_EVENTS && performance.now() - t0 < FRAME_MS) {
    drawEvent(S.queue[S.qi++]);
    n++;
    drew = true;
  }
  if (S.qi >= S.queue.length) { S.queue = []; S.qi = 0; }
  let budget = SLICE;                                       // "Show all": one slice of text per frame
  for (const u of [...S.pumped]) {
    if (u.fed >= u.len) { S.pumped.delete(u); updateBtn(u); markFind(u); continue; }
    if (budget <= 0) break;
    pump(u, Math.min(budget, SLICE));
    budget -= SLICE;
    S.labels.add(u);
    drew = true;
    if (u.fed >= u.len) S.pumped.delete(u);
    markFind(u);
  }
  for (const u of S.labels) updateBtn(u);
  S.labels.clear();
  if (drew) {
    trim();
    if (S.find.re) findSoon();
    if (S.following) scrollEnd();
    drawStatus();
  }
  if (S.qi < S.queue.length || S.pumped.size) S.raf = requestAnimationFrame(drain);
}
const sc = () => g("rl-scroll");
function scrollEnd() { sc().scrollTop = sc().scrollHeight; }
function nearEnd() { const s = sc(); return s.scrollHeight - s.scrollTop - s.clientHeight < 48; }
function updateLatest() { g("rl-latest").hidden = S.following || !S.items.length; }

function trim() {
  if (S.chars <= MAX_CHARS && S.items.length <= MAX_ITEMS) return;
  const target = MAX_CHARS * 0.8, items = MAX_ITEMS * 0.8;
  while ((S.chars > target || S.items.length > items) && S.items.length > 1) {
    const it = S.items.shift();
    S.chars -= it.chars;
    S.shown -= it.events;
    S.trimmed += it.events;
    if (it.card && S.cards.get(it.card.id) === it.card) S.cards.delete(it.card.id);
    for (const u of it.units) { S.pumped.delete(u); S.labels.delete(u); }
    it.el.remove();
  }
  drawNote();
  findSoon();
}
function drawNote() {
  if (!S.trimmed) return;
  if (!S.note) { S.note = el("div", "rl-note"); S.note.setAttribute("role", "note"); }
  S.note.textContent = t("rl.pagedrop", {n: num(S.trimmed)});
  if (S.note.parentNode !== stream()) stream().prepend(S.note);
}

function resetView() {
  S.gen++;
  cancelAnimationFrame(S.raf);
  S.raf = 0;
  S.queue = []; S.qi = 0;
  S.held = []; S.heldChars = 0; S.heldDropped = 0;
  S.items = []; S.cards.clear(); S.pumped.clear(); S.labels.clear();
  S.chars = 0; S.shown = 0; S.trimmed = 0; S.note = null;
  S.dropped = {events: 0, chars: 0}; S.skipped = 0;
  S.following = true;
  stream().replaceChildren();
  g("rl-empty").hidden = false;
  findRun(false);
  drawStatus();
  updateLatest();
  drawPause();
}

// ------------------------------------------------------------------ status line
function setState(state) {
  S.state = state;
  drawStatus();
}
function drawStatus() {
  const conn = g("rl-conn");
  const shown = S.paused && S.state === "live" ? "paused" : S.state;
  conn.dataset.state = shown;
  conn.textContent = t("rl.c." + shown);
  g("rl-events").textContent = S.shown === 1 ? t("rl.events.1") : t("rl.events", {n: num(S.shown)});
  const notes = [];
  if (S.dropped.events > 0) notes.push(t("rl.dropped", {n: num(S.dropped.events), chars: num(S.dropped.chars)}));
  if (S.skipped > 0) notes.push(t("rl.skipped", {n: num(S.skipped)}));
  const box = g("rl-notice");
  box.hidden = !notes.length;
  const text = notes.join(" ");
  if (box.textContent !== text) box.textContent = text;
}
function say(text) {
  const m = g("rl-msg");
  m.textContent = text;
  clearTimeout(S.msgTimer);
  S.msgTimer = setTimeout(() => { m.textContent = ""; }, 5000);
}
function setEnabled(on) {
  if (S.enabled === on) return;
  S.enabled = on;
  g("rl").dataset.off = on ? "false" : "true";
  g("rl-off").hidden = on;
  for (const id of ["rl-bar", "rl-status", "rl-notice"]) g(id).hidden = !on;
  g("rl-notice").hidden = true;
  g("rl-scroll").closest(".rl-body").hidden = !on;
  if (on) drawStatus();
}

// ------------------------------------------------------------------ polling
function pollSoon(ms) {
  clearTimeout(S.timer);
  S.timer = 0;
  if (S.active) S.timer = setTimeout(poll, ms);
}
async function poll() {
  if (!S.active || S.polling) return;
  if (document.hidden) { pollSoon(POLL_MS * 2); return; }
  S.polling = true;
  const gen = S.gen;
  let wait = POLL_MS;
  try {
    const r = await fetch(`api/reqlog?after=${S.after}${S.after === 0 ? `&max_chars=${FIRST_MAX_CHARS}` : ""}`,
                          {headers: headers(), cache: "no-store"});
    if (r.status === 401) {
      setState("key");
      if (!S.keyWarned) { S.keyWarned = true; toast("warn", t("rl.c.key"), t("rl.key.help"), 6000); }
      wait = 5000;
    } else if (!r.ok) {
      throw new Error(`HTTP ${r.status}`);
    } else {
      const view = await r.json();
      S.fails = 0;
      if (gen === S.gen && ingest(view)) wait = 50;
    }
  } catch (e) {
    S.fails++;
    setState("down");
    wait = Math.min(MAX_BACKOFF_MS, POLL_MS * 2 ** Math.min(S.fails, 4));
  }
  S.polling = false;
  pollSoon(wait);
}
function ingest(v) {
  setEnabled(v.enabled !== false);
  if (v.enabled === false) { setState("off"); return; }
  if (v.last < S.after) {                                   // the server started again: its ids begin anew
    resetView();
    S.after = 0;
    S.epoch = null;
    return true;
  }
  if (S.epoch !== null && v.epoch !== S.epoch) resetView();   // cleared from another page
  S.epoch = v.epoch;
  S.dropped = v.dropped || S.dropped;
  S.skipped += v.skipped || 0;
  S.after = Math.max(S.after, v.last || 0);
  setState("live");
  const events = v.events || [];
  if (S.paused) {
    for (const ev of events) { S.held.push(ev); S.heldChars += weight(ev); }
    while (S.heldChars > MAX_CHARS && S.held.length > 1) { S.heldChars -= weight(S.held.shift()); S.heldDropped++; }
    drawPause();
  } else if (events.length) {
    if (S.qi >= S.queue.length) { S.queue = events; S.qi = 0; } else for (const ev of events) S.queue.push(ev);
    if (S.queue.length - S.qi > MAX_QUEUE) {                 // a flood: draw the newest, say how many were skipped
      const skip = S.queue.length - S.qi - MAX_QUEUE;
      S.qi += skip;
      S.trimmed += skip;
      drawNote();
    }
    schedule();
  }
  drawStatus();
  return false;
}
function setActive(on) {
  if (S.active === on) return;
  S.active = on;
  if (on) {
    pollSoon(0);
    updateLatest();
    requestAnimationFrame(() => { if (S.following) scrollEnd(); else sc().scrollTop = S.top; });
  } else {
    clearTimeout(S.timer);
    S.timer = 0;
  }
}
window.logsTab = setActive;
document.addEventListener("visibilitychange", () => { if (S.active && !document.hidden) pollSoon(0); });

// ------------------------------------------------------------------ toolbar
function drawPause() {
  const b = g("rl-pause");
  b.dataset.paused = String(S.paused);
  g("rl-pause-text").textContent = S.paused ? t("rl.resume") : t("rl.pause");
  g("rl-pause-icon").setAttribute("href", `web/sprite.svg#i-${S.paused ? "play" : "pause"}`);
  const c = g("rl-count"), n = S.held.length;
  c.hidden = !(S.paused && n);
  c.textContent = n ? t("rl.new", {n: num(n)}) : "";
}
g("rl-pause").onclick = () => {
  S.paused = !S.paused;
  if (!S.paused) {
    S.trimmed += S.heldDropped;
    if (S.heldDropped) drawNote();
    const held = S.held;
    S.held = []; S.heldChars = 0; S.heldDropped = 0;
    if (held.length) { S.queue = S.queue.slice(S.qi).concat(held); S.qi = 0; schedule(); }
    if (S.following) scrollEnd();
  }
  drawPause();
  drawStatus();
};
g("rl-clear").onclick = async () => {
  try {
    const r = await fetch("api/reqlog/clear", {method: "POST", headers: headers(true), body: "{}"});
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    resetView();
    S.epoch = null;                                         // the next poll follows the new epoch
    say(t("rl.cleared"));
    pollSoon(0);
  } catch (e) {
    say(t("rl.clear.failed", {e: e.message || e}));
  }
};
try { const f = store.get("rl.format", "text"); if (f === "text" || f === "jsonl") g("rl-format").value = f; } catch (e) { /* default */ }
g("rl-format").onchange = () => store.set("rl.format", g("rl-format").value);
g("rl-save").onclick = async () => {
  if (S.saving) return;
  S.saving = true;
  const fmtName = g("rl-format").value === "jsonl" ? "jsonl" : "text";
  say(t("rl.saving"));
  try {
    const r = await fetch(`api/reqlog/export?format=${fmtName}`, {headers: headers()});
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    const blob = await r.blob();
    const m = /filename\*?=(?:UTF-8'')?"?([^";]+)"?/i.exec(r.headers.get("Content-Disposition") || "");
    const d = new Date();
    const name = m ? decodeURIComponent(m[1]) :
      `strata-requests-${d.getFullYear()}${p2(d.getMonth() + 1)}${p2(d.getDate())}-${p2(d.getHours())}${p2(d.getMinutes())}${p2(d.getSeconds())}.${fmtName === "jsonl" ? "jsonl" : "log"}`;
    const url = URL.createObjectURL(blob);
    const a = el("a");
    a.href = url;
    a.download = name;
    a.hidden = true;
    document.body.append(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 30000);
    say(t("rl.saved", {name}));
  } catch (e) {
    say(t("rl.save.failed", {e: e.message || e}));
  }
  S.saving = false;
};
g("rl-latest").onclick = () => {
  S.following = true;
  scrollEnd();
  updateLatest();
};
sc().addEventListener("scroll", () => {
  if (S.active) S.top = sc().scrollTop;
  const near = nearEnd();
  if (near !== S.following) { S.following = near; updateLatest(); }
}, {passive: true});

// ------------------------------------------------------------------ find
const F = S.find;
function counterText() {
  if (!F.re) return "";
  if (!F.hits.length) return t("rl.none");
  return t(F.capped ? "rl.of.more" : "rl.of", {i: num(F.cur + 1), n: num(F.hits.length)});
}
function drawFound() { g("rl-found").textContent = counterText(); }
function matcher(q) {
  const src = q.replace(/[.*+?^${}()|[\]\\\/]/g, "\\$&");
  try { return new RegExp(src, "giu"); } catch (e) { return new RegExp(src, "gi"); }
}
function unitHits(u) {
  const key = `${F.id}:${u.ver}`;
  if (u.hitsKey === key) return u.hits;
  const full = uText(u), re = F.re, out = [];
  const old = u.hitsKey.startsWith(`${F.id}:`) ? new Map(u.hits.map((h) => [h.s, h])) : null;   // same query: keep the marks
  re.lastIndex = 0;
  let m;
  while (out.length < MAX_HITS && (m = re.exec(full))) {
    const prev = old && old.get(m.index);
    out.push(prev && prev.e === m.index + m[0].length ? prev : {u, s: m.index, e: m.index + m[0].length, mark: null});
    if (m[0].length === 0) re.lastIndex++;
  }
  u.hits = out;
  u.hitsKey = key;
  return out;
}
// mark what is drawn of one unit's matches (rebuilds only the slices whose content or matches changed)
function markUnit(u) {
  const hits = F.re ? u.shown : [];
  const full = uText(u);
  let hi = 0;
  for (const sl of u.slices) {
    const key = `${F.id}:${sl.end}:${hits.length}`;
    if (sl.key === key) { while (hi < hits.length && hits[hi].s < sl.end) hi++; continue; }
    const mine = [];
    while (hi < hits.length && hits[hi].s < sl.end) { if (hits[hi].s >= sl.start) mine.push(hits[hi]); hi++; }
    if (!mine.length && !sl.marked) { sl.key = key; continue; }
    const frag = document.createDocumentFragment();
    let pos = sl.start;
    for (const h of mine) {
      if (h.s > pos) frag.append(full.slice(pos, h.s));
      const e = Math.min(h.e, sl.end), mk = el("mark", "rl-hit", full.slice(h.s, e));
      h.mark = mk;
      frag.append(mk);
      pos = e;
    }
    if (pos < sl.end) frag.append(full.slice(pos, sl.end));
    sl.el.replaceChildren(frag);
    sl.marked = mine.length > 0;
    sl.key = key;
  }
}
function showCurrent() {
  const h = F.hits[F.cur];
  const mk = h && h.mark && h.mark.isConnected ? h.mark : null;
  if (F.curMark && F.curMark !== mk) F.curMark.classList.remove("rl-cur");
  if (mk) { mk.classList.add("rl-cur"); mk.setAttribute("aria-current", "true"); }
  F.curMark = mk;
}
// a unit's text changed or more of it is drawn: its matches follow
function markFind(u) {
  if (!F.re) return;
  F.stale = true;
  findSoon();
}
function findSoon() {
  if (!F.re) return;
  clearTimeout(F.timer);
  F.timer = setTimeout(() => findRun(false), 150);
}
// (re)compute every match; `fresh`: the text typed changed (jump to the first match from where the last one was)
function findRun(fresh) {
  clearTimeout(F.timer);
  F.timer = 0;
  const q = g("rl-q").value;
  const prev = F.hits[F.cur] || null;
  if (!q) {
    if (F.re) {
      F.re = null; F.id++;
      for (const it of S.items) for (const u of it.units) { u.shown = []; markUnit(u); }
    }
    F.hits = []; F.cur = -1; F.capped = false; F.curMark = null;
    drawFound();
    return;
  }
  if (fresh || !F.re || F.q !== q) { F.q = q; F.re = matcher(q); F.id++; fresh = true; }
  const order = new Map();
  const all = [];
  let capped = false, ord = 0;
  for (const it of S.items) {
    for (const u of it.units) {
      order.set(u, ord++);
      if (capped) { u.shown = []; markUnit(u); continue; }
      const hs = unitHits(u), room = MAX_HITS - all.length;
      if (hs.length > room) { capped = true; u.shown = hs.slice(0, room); } else u.shown = hs;
      for (const h of u.shown) all.push(h);
      markUnit(u);
    }
  }
  F.hits = all;
  F.capped = capped;
  F.stale = false;
  let cur = -1;
  if (all.length) {
    if (prev) cur = all.findIndex((h) => h.u === prev.u && h.s === prev.s);
    if (cur < 0 && prev && order.has(prev.u)) {            // the first one after where the last one was
      const po = order.get(prev.u);
      cur = all.findIndex((h) => order.get(h.u) > po || (h.u === prev.u && h.s >= prev.s));
    }
    if (cur < 0) cur = 0;
  }
  F.cur = cur;
  showCurrent();
  drawFound();
  return fresh;
}
async function go(i, scroll) {
  if (!F.hits.length) return;
  const n = F.hits.length;
  F.cur = ((i % n) + n) % n;
  const mine = ++F.nav, h = F.hits[F.cur];
  drawFound();
  if (h.e > h.u.fed) {                                      // inside the clipped part of a block: show all of it first
    expand(h.u);
    await new Promise((res) => {
      const tick = () => (mine !== F.nav || h.u.fed >= h.e || !h.u.expanded || !h.u.wrap.isConnected ? res() : requestAnimationFrame(tick));
      tick();
    });
    if (mine !== F.nav) return;
    findRun(false);
  }
  showCurrent();
  const mk = F.curMark;
  if (scroll !== false && mk) {
    S.following = false;
    updateLatest();
    const far = Math.abs(mk.getBoundingClientRect().top - sc().getBoundingClientRect().top) > 2 * sc().clientHeight;
    mk.scrollIntoView({block: "center", inline: "nearest", behavior: reduced() || far ? "instant" : "smooth"});
  }
}
function typed() {
  typedTimer = 0;
  findRun(true);
  if (F.hits.length) go(F.cur, true);
}
let typedTimer = 0;
g("rl-q").addEventListener("input", () => {
  clearTimeout(typedTimer);
  typedTimer = setTimeout(typed, 150);
});
g("rl-q").addEventListener("keydown", (e) => {
  if (e.key === "Enter") {
    e.preventDefault();
    if (typedTimer) { clearTimeout(typedTimer); typed(); }    // typed a moment ago: go to the first match
    else go(F.cur + (e.shiftKey ? -1 : 1), true);
  } else if (e.key === "Escape") {
    e.preventDefault();
    clearTimeout(typedTimer);
    g("rl-q").value = "";
    findRun(true);
  }
});
g("rl-next").onclick = () => go(F.cur + 1, true);
g("rl-prev").onclick = () => go(F.cur - 1, true);

// ------------------------------------------------------------------ start
g("rl-off").hidden = true;
drawPause();
drawStatus();
if (!g("view-logs").hidden) setActive(true);                // opened by a #logs address
})();
