"use strict";

// ---------------------------------------------------------------- translations
// /api/i18n gives the active language and its texts; T() fills {placeholders}.
let STRINGS = {};
let LANG = "es";
function T(key, params) {
  let text = STRINGS[key];
  if (text === undefined) return key;
  if (params) for (const [k, v] of Object.entries(params)) text = text.split("{" + k + "}").join(String(v));
  return text;
}
const locale = () => (LANG === "en" ? "en-US" : "es-ES");

async function loadI18n() {
  try {
    const r = await fetch("/api/i18n", { cache: "no-store" });
    const d = await r.json();
    STRINGS = d.strings || {};
    LANG = d.lang || LANG;
  } catch (e) {
    console.warn("could not load the texts, keeping the Spanish ones:", e);
  }
  document.documentElement.lang = LANG;
  document.querySelectorAll(".lang button").forEach((b) => b.classList.toggle("on", b.dataset.lang === LANG));
  if (!Object.keys(STRINGS).length) return;
  for (const el of document.querySelectorAll("[data-i18n]")) el.textContent = T(el.dataset.i18n);
  for (const attr of ["placeholder", "aria-label", "title", "alt"]) {
    for (const el of document.querySelectorAll(`[data-i18n-${attr}]`)) el.setAttribute(attr, T(el.getAttribute(`data-i18n-${attr}`)));
  }
}

const $ = (id) => document.getElementById(id);
let state = null;
let formLoaded = false;
let busy = false;

async function api(path, body) {
  const opts = body === undefined ? { method: "POST" } : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  };
  try {
    const r = await fetch(path, opts);
    let data = {};
    try { data = await r.json(); } catch (e) { /* no JSON body: the status says it all */ }
    return { ...data, ok: r.ok };  // the HTTP status wins over any "ok" in the body
  } catch (e) {
    console.warn("request failed:", path, e);
    return { ok: false, message: T("ui.offline") };
  }
}

function fmtNum(n) {
  return Number(n).toLocaleString(locale());
}

function fmtDec(x, digits) {
  return x === null || x === undefined ? "—" : Number(x).toLocaleString(locale(), { minimumFractionDigits: digits, maximumFractionDigits: digits, useGrouping: false });
}

function fmtDate(iso) {
  const d = new Date(iso);
  return isNaN(d) ? "" : d.toLocaleDateString(locale(), { day: "numeric", month: "numeric" });
}

function say(id, text, kind) {
  const el = $(id);
  el.hidden = !text;
  el.className = "hint" + (kind ? " " + kind : "");
  el.textContent = text || "";
}

// ---------------------------------------------------------------- render
function render(s) {
  if (reloadForNewVersion(s)) return;
  state = s;
  const setup = !s.settings.setup_done;
  $("setup").hidden = !setup;
  $("app").hidden = setup;
  if (!formLoaded) fillForm(s.settings);
  if (setup) {
    renderSetup(s);
    return;
  }

  renderHunt(s);
  $("rate").textContent = s.rate;
  renderOdds(s);
  const phase = $("phase");
  if (s.running) {
    phase.textContent = T(STRINGS["phase." + s.phase] ? "phase." + s.phase : "phase.starting");
    phase.classList.add("on");
  } else {
    phase.textContent = T("phase.stopped");
    phase.classList.remove("on");
  }
  $("startBtn").hidden = s.running;
  $("stopBtn").hidden = !s.running;
  $("startBtn").disabled = busy;

  const pad = s.pad || { level: "checking", text: "" };
  const lvl = { ok: "ok", warn: "warn", bad: "bad" }[pad.level] || "";
  $("dotPad").className = "dot " + lvl;
  $("padDot").className = "dot " + lvl;
  $("padText").textContent = pad.text;
  $("padText").closest(".pad-status").className = "pad-status " + lvl;
  $("checkPad").disabled = s.running || pad.level === "checking";
  renderPadHelp(s, pad);
  $("dotCap").className = "dot " + (s.capture_ok ? "ok" : "bad");

  const tag = $("screenTag");
  tag.hidden = !s.running || !s.screen;
  tag.textContent = s.screen ? T("ui.screen", { screen: s.screen }) : "";

  const msg = $("videoMsg");
  if (!s.capture_ok) {
    msg.hidden = false;
    const chosen = !!s.settings.capture;
    $("videoText").textContent = !chosen ? T("setup.cap_choose") : s.capture_error ? T("ui.cap_busy") : T("ui.cap_opening");
    $("retryCap").hidden = !chosen || !s.capture_error;
  } else {
    msg.hidden = true;
    ensureStream();
  }

  renderBanner(s);
  renderUpdate(s);
  renderCatch();
  renderRows(s);
  watchNear(s);

  const padOff = s.running || padBusy;
  document.querySelectorAll("#pad .pk").forEach((b) => { b.disabled = padOff; });
  $("padNote").textContent = T(s.running ? "ui.pad_stop_first" : "ui.pad_only_stopped");

  for (const id of ["port", "capture"]) $(id).disabled = s.running;
  $("campBtn").disabled = s.running;
  $("campText").textContent = campText(s.settings.camp_slot);
  $("lanNote").hidden = !s.settings.lan;
  $("lanNote").textContent = s.lan_url ? T("ui.lan_url", { url: s.lan_url }) : T("ui.lan_note");
}

// Hunt card: design option 2. Name (menu of hunts), encounters, calibration.
function renderHunt(s) {
  const p = s.profile || {};
  $("huntName").textContent = p.name || "—";
  $("huntBtn").disabled = s.running;
  $("newHuntBtn").disabled = s.running;
  $("total").textContent = fmtNum(s.encounters);

  const bar = $("calBar");
  if (s.running && s.calibration) {
    const [done, total] = s.calibration;
    $("calLabel").textContent = T("hunt.calibrating", { done, total });
    bar.hidden = false;
    $("calLine").hidden = true;
    if (bar.children.length !== total) bar.replaceChildren(...Array.from({ length: total }, () => document.createElement("i")));
    [...bar.children].forEach((seg, i) => { seg.className = i < done ? "done" : i === done ? "now" : ""; });
  } else {
    $("calLabel").textContent = T("hunt.calibration");
    bar.hidden = true;
    $("calLine").hidden = false;
    $("calDot").className = "dot " + (p.calibrated ? "ok" : "warn");
    $("calText").textContent = p.calibrated ? T("hunt.calibrated", { date: fmtDate(p.calibrated_at) }) : T("hunt.uncalibrated");
    $("recalBtn").hidden = !p.calibrated;
    $("recalBtn").disabled = s.running;
  }
}

let bannerDismissed = null;
// Controller help: design option 1. When the ESP32 answers but the Switch doesn't see it,
// the one-line status turns into the steps that fix it; it goes away once the pad is back.
// A check takes a few seconds: the card stays up meanwhile instead of flickering away.
const PAD_HELP_KEYS = ["pad.not_seen", "pad.reset_failed"];
let padHelpShown = false;

function renderPadHelp(s, pad) {
  const checking = pad.level === "checking";
  const show = !s.running && (PAD_HELP_KEYS.includes(pad.key) || (checking && padHelpShown));
  padHelpShown = show;
  $("padHelp").hidden = !show;
  $("padText").closest(".pad-status").hidden = show;
  if (show) $("padHelpIntro").textContent = T("pad.help_intro", { port: pad.port || "" });
  $("padHelpCheck").disabled = checking;
  $("padHelpCheck").textContent = T(checking ? "ui.checking" : "pad.help_check");
}

// New version notice: design option 2. Hidden while hunting so it never distracts; the ✕
// hides it until the next version. The links come from the server, built from the tag.
// Installing from it is "Actualizar sola", option 1: the button, then the progress and
// the outcome in the same strip. The portable build only; from source it offers the zip.
const GITHUB = "https://github.com/";
const PAGE_VERSION = document.querySelector('meta[name="app-version"]').content;
const UPDATE_BUSY = ["download", "verify", "restart"];
const MB = 1024 * 1024;
let updateMessage = "";  // why the last click on the button did nothing

// The app restarted into another version while this window stayed open: load its page.
function reloadForNewVersion(s) {
  if (!s.version || s.version === PAGE_VERSION) return false;
  const key = "reloaded-for-" + s.version;
  try {
    if (sessionStorage.getItem(key)) return false;  // once per version, never a loop
    sessionStorage.setItem(key, "1");
  } catch (e) { /* no storage: reload anyway */ }
  location.reload();
  return true;
}

function updateMode(s) {
  const u = s.update;
  const job = s.update_job;
  if (job && UPDATE_BUSY.includes(job.phase)) return "busy";
  if (job && (job.phase === "failed" || job.phase === "updated")) return job.phase;
  const links = !!u && u.url.startsWith(GITHUB) && u.download.startsWith(GITHUB);
  if (links && !s.running && s.settings.update_dismissed !== u.version) return "offer";
  return null;
}

function renderUpdate(s) {
  const mode = updateMode(s);
  const bar = $("updateBar");
  bar.hidden = !mode;
  if (!mode) return;
  const u = s.update;
  const job = s.update_job;
  const links = !!u && u.url.startsWith(GITHUB) && u.download.startsWith(GITHUB);
  bar.classList.toggle("failed", mode === "failed");
  $("updateDot").className = "dot " + (mode === "failed" ? "warn" : "ok");
  const visible = {
    updateNotes: mode === "offer",
    updateInstall: mode === "offer" && s.self_update,
    updateGet: mode === "offer" && !s.self_update,
    updateCancel: mode === "busy" && job.phase === "download",
    updateRetry: mode === "failed" && links && s.self_update,
    updateManual: mode === "failed" && links,
    updateHide: mode !== "busy",
    updateProgress: mode === "busy",
  };
  for (const [id, on] of Object.entries(visible)) $(id).hidden = !on;
  if (links) {
    $("updateNotes").href = u.url;
    $("updateGet").href = u.download;
    $("updateManual").href = u.download;
  }
  let title = "";
  let text = "";
  if (mode === "offer") {
    title = T("update.title", { version: u.version });
    text = T("update.text", { current: u.current });
  } else if (mode === "busy" && job.phase === "download") {
    title = T("update.downloading", { version: job.version });
    text = job.total ? T("update.progress", {
      done: Math.round(job.done / MB), total: Math.round(job.total / MB),
    }) : "";
  } else if (mode === "busy" && job.phase === "verify") {
    title = T("update.verifying");
    text = T("update.verifying_text");
  } else if (mode === "busy") {
    title = T("update.restarting");
    text = T("update.restarting_text");
  } else if (mode === "failed") {
    title = T("update.failed");
    text = (job.error || "") + " " + T("update.kept", { current: s.version });
  } else {
    title = T("update.updated", { version: job.version });
  }
  $("updateTitle").textContent = title;
  $("updateText").textContent = text;
  const pct = mode === "busy" && job.phase === "download" && job.total
    ? Math.min(100, (100 * job.done) / job.total) : 100;
  $("updateFill").style.width = pct + "%";
  const blocked = mode === "offer" && s.self_update ? s.update_blocked : null;
  $("updateInstall").disabled = !!blocked;
  const note = blocked || (mode === "offer" ? updateMessage : "");
  $("updateBlocked").textContent = note || "";
  $("updateBlocked").hidden = !note;
}

async function installUpdate() {
  updateMessage = "";
  const r = await api("/api/update/install");
  if (!r.ok) updateMessage = r.message || T("ui.save_failed");
  poll();
}

function renderBanner(s) {
  const b = s.last_stop;
  const banner = $("banner");
  if (!b || s.running || bannerDismissed === b.time) {
    banner.hidden = true;
    return;
  }
  banner.hidden = false;
  banner.className = "banner " + b.kind;
  $("bannerTitle").textContent = `${T(STRINGS["stop_title." + b.kind] ? "stop_title." + b.kind : "stop_title.user")} · ${b.time}`;
  $("bannerText").textContent = b.reason;
  $("bannerClip").textContent = b.clip ? T("ui.clip_saved", { path: b.clip }) : "";
  $("bannerResume").hidden = b.kind !== "check";
  $("bannerCatch").hidden = !(b.kind === "shiny" || b.kind === "check");
  $("bannerRecal").hidden = !(b.kind === "check" && b.recalibrate);
}

function renderRows(s) {
  const rows = $("rows");
  rows.replaceChildren();
  if (!s.recent.length) {
    const tr = document.createElement("tr");
    const td = document.createElement("td");
    td.colSpan = 5;
    td.className = "empty";
    td.textContent = T("ui.no_encounters");
    tr.append(td);
    rows.append(tr);
  }
  for (const r of s.recent) {
    const tr = document.createElement("tr");
    const near = r.flee && !!r.clip;      // a near miss whose clip was kept
    const cells = [
      fmtNum(r.n),
      r.time,
      near ? T("ui.result_near")
        : r.flee ? T("ui.result_normal") : T("ui.result_odd", { reasons: (r.reasons || []).join("; ") }),
      fmtDec(r.sparkle, near ? 2 : 1),
      r.gap === null ? "—" : fmtDec(r.gap, 2) + " s",
    ];
    cells.forEach((text, i) => {
      const td = document.createElement("td");
      td.textContent = text;
      if (i === 2) td.className = near ? "near-result" : r.flee ? "ok" : "warn";
      if (i === 3 && near) td.className = "near-score";
      tr.append(td);
    });
    rows.append(tr);
  }
}

// ---------------------------------------------------------------- first run (design option 2)
let setupTimer = null;
function renderSetup(s) {
  const pad = s.pad || { level: "checking", text: "" };
  const capChosen = !!s.settings.capture;
  const ok = {
    stepApps: $("closedSerial").checked && $("closedObs").checked,
    stepPad: pad.level === "ok",
    stepCap: capChosen && s.capture_ok,
    stepCamp: true,
  };
  Object.entries(ok).forEach(([id, good], i) => {
    $(id).classList.toggle("done", good);
    $(id).querySelector(".step-mark").textContent = good ? "✓" : String(i + 1);
  });

  const portChosen = !!s.settings.port;
  const padText = $("setupPadText");
  padText.textContent = portChosen ? pad.text : T("setup.pad_choose");
  padText.className = "hint " + (portChosen ? ({ ok: "good", bad: "error", warn: "warn" }[pad.level] || "") : "");
  $("setupCheckPad").disabled = !portChosen || pad.level === "checking";

  const capText = $("setupCapText");
  capText.textContent = !capChosen ? T("setup.cap_choose")
    : s.capture_ok ? T("setup.cap_ok") : s.capture_error ? T("ui.cap_busy") : T("ui.cap_opening");
  capText.className = "hint " + (!capChosen ? "" : s.capture_ok ? "good" : s.capture_error ? "error" : "");
  $("setupRetryCap").hidden = !capChosen || !s.capture_error;
  if (!setupTimer) setupTimer = setInterval(refreshPreview, 1000);

  renderSlots($("setupSlots"), s.settings.camp_slot, false);
  const all = Object.values(ok).every(Boolean);
  $("setupDone").disabled = !all;
  $("setupFoot").textContent = all ? T("setup.ready") : T("setup.missing");
  $("setupFoot").className = "hint " + (all ? "good" : "");
}

function refreshPreview() {
  if ($("setup").hidden) {
    clearInterval(setupTimer);
    setupTimer = null;
    return;
  }
  if (state && state.capture_ok && state.settings.capture) $("setupLive").src = "/snapshot.jpg?t=" + Date.now();
}

// ---------------------------------------------------------------- camp slot (X menu, 2 rows of 5)
function campText(slot) {
  return T("ui.camp_value", { n: slot + 1, row: slot < 5 ? 1 : 2, pos: (slot % 5) + 1 });
}

function renderSlots(box, current, xmenu) {
  if (box.children.length !== 10) {
    box.replaceChildren(...Array.from({ length: 10 }, (_, i) => {
      const b = document.createElement("button");
      b.type = "button";
      b.setAttribute("role", "radio");
      b.dataset.slot = i;
      b.addEventListener("click", () => pickSlot(i));
      return b;
    }));
  }
  [...box.children].forEach((b, i) => {
    const on = i === current;
    b.className = "slot" + (on ? " on" : "");
    b.setAttribute("aria-checked", on ? "true" : "false");
    b.setAttribute("aria-label", campText(i));
    b.textContent = on && xmenu ? "⛺" : String(i + 1);
  });
}

async function pickSlot(i) {
  const r = await saveSetting("camp_slot", i);
  if (r.ok && state) {
    state.settings.camp_slot = i;
    renderSlots($("campSlots"), i, true);
    render(state);
  }
}

function openCampPicker(open) {
  const pop = $("campPicker");
  pop.hidden = !open;
  $("campBtn").setAttribute("aria-expanded", open ? "true" : "false");
  if (!open) return;
  renderSlots($("campSlots"), state ? state.settings.camp_slot : 9, true);
  const r = $("campBtn").getBoundingClientRect();
  const left = Math.min(r.right + 12, window.innerWidth - pop.offsetWidth - 12);
  const top = Math.max(12, Math.min(r.top - 60, window.innerHeight - pop.offsetHeight - 12));
  pop.style.left = `${Math.max(12, left)}px`;
  pop.style.top = `${top}px`;
  pop.querySelector(".slot.on")?.focus();
}
$("campBtn").addEventListener("click", (e) => { e.stopPropagation(); openCampPicker($("campPicker").hidden); });
$("campDone").addEventListener("click", () => openCampPicker(false));
$("campPicker").addEventListener("click", (e) => e.stopPropagation());

// ---------------------------------------------------------------- hunts (profiles)
async function openHuntMenu(open) {
  const menu = $("huntMenu");
  $("huntBtn").setAttribute("aria-expanded", open ? "true" : "false");
  if (!open) {
    menu.hidden = true;
    return;
  }
  let data = { profiles: [], current: "" };
  try {
    data = await (await fetch("/api/profiles", { cache: "no-store" })).json();
  } catch (e) {
    console.warn("could not load the hunts:", e);
  }
  menu.replaceChildren(...data.profiles.map((p) => {
    const b = document.createElement("button");
    b.type = "button";
    b.setAttribute("role", "menuitemradio");
    b.setAttribute("aria-checked", p.id === data.current ? "true" : "false");
    const name = document.createElement("span");
    name.textContent = p.name;
    const meta = document.createElement("span");
    meta.className = "hint";
    meta.textContent = p.calibrated ? T("hunt.menu_meta", { n: fmtNum(p.encounters) })
      : T("hunt.menu_meta_uncal", { n: fmtNum(p.encounters) });
    b.append(name, meta);
    b.addEventListener("click", async () => {
      openHuntMenu(false);
      if (p.id === data.current) return;
      const r = await api("/api/profiles/select", { id: p.id });
      say("huntMsg", r.ok ? "" : r.message, "error");
      poll();
    });
    return b;
  }));
  const add = document.createElement("button");
  add.type = "button";
  add.setAttribute("role", "menuitem");
  add.className = "menu-new";
  add.textContent = T("hunt.new");
  add.addEventListener("click", () => { openHuntMenu(false); openNewHunt(); });
  menu.append(add);
  menu.hidden = false;
  menu.querySelector("[aria-checked=true]")?.focus();
}
$("huntBtn").addEventListener("click", (e) => { e.stopPropagation(); openHuntMenu($("huntMenu").hidden); });

function openNewHunt() {
  $("newTarget").value = "";
  $("newName").value = "";
  $("newHuntMsg").textContent = "";
  $("newHunt").showModal();
}
$("newHuntBtn").addEventListener("click", openNewHunt);
$("newHuntCancel").addEventListener("click", () => $("newHunt").close());
$("newTarget").addEventListener("input", () => {
  $("newName").placeholder = $("newTarget").value.trim() ? T("hunt.name_from", { target: $("newTarget").value.trim() }) : "Terrakion – Tornadus";
});
$("newHuntForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const target = $("newTarget").value.trim();
  if (!target) return;
  const name = $("newName").value.trim() || T("hunt.name_from", { target });
  const r = await api("/api/profiles", { name, target });
  if (!r.ok) {
    $("newHuntMsg").textContent = r.message || T("ui.save_failed");
    return;
  }
  $("newHunt").close();
  say("huntMsg", T("hunt.created", { name }), "good");
  poll();
});

$("recalBtn").addEventListener("click", async () => {
  if (!confirm(T("hunt.confirm_recal"))) return;
  const r = await api("/api/profiles/recalibrate");
  say("huntMsg", r.message || (r.ok ? "" : T("ui.save_failed")), r.ok ? "good" : "error");
  poll();
});

// ---------------------------------------------------------------- stop banner actions
async function resume(recalibrate) {
  const m = $("bannerMsg");
  m.className = "hint";
  m.textContent = T("stop.resuming");
  $("bannerResume").disabled = $("bannerRecal").disabled = true;
  let r = { ok: true };
  if (recalibrate) r = await api("/api/profiles/recalibrate");
  if (r.ok) r = await api("/api/resume");
  $("bannerResume").disabled = $("bannerRecal").disabled = false;
  m.className = "hint " + (r.ok ? "" : "error");
  m.textContent = r.ok ? "" : (r.message || T("ui.start_failed"));
  poll();
}
$("bannerResume").addEventListener("click", () => resume(false));
$("bannerRecal").addEventListener("click", () => resume(true));
$("bannerHide").addEventListener("click", () => {
  bannerDismissed = state && state.last_stop ? state.last_stop.time : null;
  $("banner").hidden = true;
});

// ---------------------------------------------------------------- catching
// Design option 2: the live view, big, and the steps. The server checks the screen before
// every press; the throw also waits for the user's confirmation.
let catchBusy = false;

function renderCatch() {
  if (!$("catchDialog").open) return;
  const phase = state ? state.catch : null;
  const done = { balls: 1, thrown: 3 }[phase] || 0;   // steps finished
  for (const i of [1, 2, 3]) {
    const li = $("catchStep" + i);
    li.classList.toggle("done", i <= done);
    li.classList.toggle("current", i === done + 1);
    li.querySelector(".catch-mark").textContent = i <= done ? "✓" : String(i);
  }
  $("catchOpen").hidden = phase === "balls";  // after a throw too: a ball can break free
  $("catchPick").hidden = phase !== "balls";
  $("catchFind").hidden = phase !== "balls" || state.catch_ball === "master";
  $("catchBall").hidden = phase !== "balls" || state.catch_ball !== "master";
  $("catchDone").hidden = phase !== "thrown";
  $("catchCancel").hidden = phase !== "balls";
  for (const id of ["catchOpen", "catchFind", "catchLeft", "catchRight", "catchThrow", "catchCancel"]) {
    $(id).disabled = catchBusy || !state || state.running;
  }
}

async function catchStep(action) {
  if (catchBusy) return;
  if (action === "throw") {
    const master = state && state.catch_ball === "master";
    if (!confirm(master ? T("catch.confirm_master") : T("catch.confirm_throw"))) return;
  }
  catchBusy = true;
  renderCatch();
  const r = await api("/api/catch", { action });
  catchBusy = false;
  say("catchMsg", r.message && r.message !== "ok" ? r.message : "", r.ok ? "" : "error");
  await poll();
  renderCatch();
}

$("bannerCatch").addEventListener("click", () => {
  say("catchMsg", "");
  $("catchLive").src = "/stream.mjpg?t=" + Date.now();
  $("catchDialog").showModal();
  renderCatch();
});
$("catchOpen").addEventListener("click", () => catchStep("open"));
$("catchFind").addEventListener("click", () => catchStep("find"));
$("catchLeft").addEventListener("click", () => catchStep("left"));
$("catchRight").addEventListener("click", () => catchStep("right"));
$("catchThrow").addEventListener("click", () => catchStep("throw"));
$("catchCancel").addEventListener("click", () => catchStep("cancel"));
$("catchClose").addEventListener("click", () => $("catchDialog").close());
$("catchDialog").addEventListener("close", () => $("catchLive").removeAttribute("src"));

// ---------------------------------------------------------------- language
document.querySelectorAll(".lang button").forEach((b) => {
  b.addEventListener("click", async () => {
    const r = await saveSetting("language", b.dataset.lang);
    if (!r.ok) return;
    await loadI18n();
    oddsKey = "";
    renderNear();
    formLoaded = false;
    if (state) render(state);
    loadOptions();
  });
});

// ---------------------------------------------------------------- settings form
function fillForm(cfg) {
  formLoaded = true;
  setSelect("port", cfg.port);
  setSelect("capture", cfg.capture);
  setSelect("setupPort", cfg.port);
  setSelect("setupCapture", cfg.capture);
  $("max_encounters").value = cfg.max_encounters || "";
  for (const k of ["beep", "save_clip", "switch_capture", "lan", "near_miss_clips", "check_updates"]) $(k).checked = !!cfg[k];
  $("near_miss_at").value = cfg.near_miss_at ?? 0.8;
  $("discord_webhook").placeholder = cfg.discord_set
    ? T("ui.webhook_set", { hint: cfg.discord_hint })
    : "https://discord.com/api/webhooks/…";
}

function setSelect(id, value, options) {
  const el = $(id);
  let list = options || [...el.options].filter((o) => o.value).map((o) => ({ value: o.value, label: o.textContent }));
  if (value && !list.some((o) => o.value === value)) list.unshift({ value, label: value });
  if (!value) list = [{ value: "", label: T("ui.choose") }, ...list];
  el.replaceChildren(...list.map((o) => {
    const opt = document.createElement("option");
    opt.value = o.value;
    opt.textContent = o.label;
    return opt;
  }));
  el.value = value || "";
}

async function loadOptions() {
  try {
    const r = await fetch("/api/options");
    const o = await r.json();
    const cfg = state ? state.settings : {};
    const ports = o.ports.map((p) => ({ value: p.device, label: p.label }));
    const caps = o.captures.map((c) => ({ value: c, label: c }));
    setSelect("port", cfg.port, ports);
    setSelect("setupPort", cfg.port, ports);
    setSelect("capture", cfg.capture, caps);
    setSelect("setupCapture", cfg.capture, caps);
  } catch (e) {
    console.warn("could not load the options:", e);
  }
}

// ---------------------------------------------------------------- shiny odds
// Design option 2 ("panel con curva"). Full odds 1/4096; the Shiny Charm adds two
// rerolls, 3/4096. Each encounter is independent: P(seen by n) = 1 - (1 - p)^n.
const ODDS = [
  { key: "charm", name: () => T("odds.charm_short"), p: 3 / 4096, colour: "var(--charm)" },
  { key: "plain", name: () => T("odds.plain_short"), p: 1 / 4096, colour: "var(--plain)" },
];
const DEFAULT_PACE = 27.5;   // seconds per encounter measured on this setup
const SVG_NS = "http://www.w3.org/2000/svg";
let oddsKey = "";

const cumOdds = (p, n) => 1 - Math.pow(1 - p, n);
const needFor = (p, q) => Math.ceil(Math.log(1 - q) / Math.log(1 - p));
const fmtPct = (x) => T("odds.pct", {
  value: (x * 100).toLocaleString(locale(), { minimumFractionDigits: 1, maximumFractionDigits: 1 }),
});

function fmtLeft(target, n, pace) {
  if (n >= target) return T("odds.left_past");
  const h = (target - n) * pace / 3600;
  if (h < 1) return T("odds.left_min", { n: Math.max(1, Math.round(h * 60)) });
  if (h < 48) return T("odds.left_hours", { n: fmtNum(Math.round(h)) });
  return T("odds.left_days", { n: fmtNum(Math.round(h / 24)) });
}

function renderOdds(s) {
  const n = s.encounters || 0;
  const measured = parseFloat(String(s.rate).replace(",", "."));
  const pace = measured > 0 ? measured : DEFAULT_PACE;
  $("oddsNote").textContent = T(measured > 0 ? "odds.note" : "odds.note_estimated", { n: fmtNum(n), pace: fmtDec(pace, 1) });
  for (const o of ODDS) {
    $(o.key + "Now").textContent = fmtPct(cumOdds(o.p, n));
    for (const q of [0.5, 0.9]) {
      const k = needFor(o.p, q);
      $(o.key + q * 100).textContent = T("odds.at", { k: fmtNum(k), left: fmtLeft(k, n, pace) });
    }
  }
  const width = $("oddsChart").clientWidth;
  const key = `${n}|${width}`;
  if (key !== oddsKey && width > 0) {
    oddsKey = key;
    drawOdds(n, width);
  }
}

function svgEl(tag, attrs, parent) {
  const el = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
  if (parent) parent.append(el);
  return el;
}

function drawOdds(n, width) {
  const box = $("oddsChart");
  const H = 240, L = 48, R = width - 16, TOP = 12, B = H - 30;
  const step = 2500;
  const maxN = Math.max(10000, Math.ceil(n * 1.15 / step) * step);
  const X = (k) => L + (R - L) * k / maxN;
  const Y = (q) => B - (B - TOP) * q;
  const svg = svgEl("svg", { width, height: H, viewBox: `0 0 ${width} ${H}`, role: "img",
    "aria-label": T("odds.chart_aria") });

  // Recessive grid: baseline, 50 % and 90 % guides, top.
  for (const [q, label, dash] of [[0, "0 %", ""], [0.5, "50 %", "3 4"], [0.9, "90 %", "3 4"], [1, "100 %", ""]]) {
    svgEl("line", { x1: L, x2: R, y1: Y(q), y2: Y(q), stroke: q === 0 ? "var(--field-line)" : "var(--line)",
      "stroke-width": 1, "stroke-dasharray": dash }, svg);
    svgEl("text", { x: L - 8, y: Y(q) + 4, "text-anchor": "end" }, svg).textContent = label;
  }
  for (let k = 0; k <= maxN; k += step) {
    const t = svgEl("text", { x: X(k), y: H - 10, "text-anchor": k === 0 ? "start" : k === maxN ? "end" : "middle" }, svg);
    t.textContent = k === maxN ? T("odds.encounters", { n: fmtNum(k) }) : fmtNum(k);
  }

  // Curves (the plain one first so the charm one sits on top), then the "now" marker.
  for (const o of [...ODDS].reverse()) {
    const pts = [];
    for (let i = 0; i <= 200; i++) {
      const k = maxN * i / 200;
      pts.push(`${X(k).toFixed(1)},${Y(cumOdds(o.p, k)).toFixed(1)}`);
    }
    svgEl("path", { d: "M" + pts.join(" L"), fill: "none", stroke: o.colour, "stroke-width": 2,
      "stroke-linejoin": "round", "stroke-linecap": "round" }, svg);
  }
  svgEl("line", { x1: X(n), x2: X(n), y1: TOP, y2: B, stroke: "var(--text)", "stroke-width": 1, opacity: 0.55 }, svg);
  svgEl("text", { x: X(n) + 6, y: B - 6, style: "fill: var(--text)" }, svg).textContent = T("odds.now", { n: fmtNum(n) });

  // Direct labels where the curves are well apart, just under each curve.
  for (const [o, at] of [[ODDS[0], 0.18], [ODDS[1], 0.52]]) {
    const k = maxN * at;
    svgEl("text", { class: "series-label", x: X(k) + 10, y: Y(cumOdds(o.p, k)) + 16 }, svg).textContent = o.name();
  }
  // 50 % / 90 % crossings, ringed with the panel colour so they read over the lines.
  for (const o of ODDS) {
    for (const q of [0.5, 0.9]) {
      const k = needFor(o.p, q);
      if (k <= maxN) {
        svgEl("circle", { cx: X(k), cy: Y(q), r: 4.5, fill: o.colour, stroke: "var(--panel)", "stroke-width": 2 }, svg);
      }
    }
  }

  // Hover: crosshair + tooltip with both series at that encounter count.
  const cross = svgEl("line", { y1: TOP, y2: B, stroke: "var(--muted)", "stroke-width": 1, visibility: "hidden" }, svg);
  const dots = ODDS.map((o) => svgEl("circle", { r: 4.5, fill: o.colour, stroke: "var(--panel)",
    "stroke-width": 2, visibility: "hidden" }, svg));
  const hit = svgEl("rect", { x: L, y: TOP, width: R - L, height: B - TOP, fill: "transparent" }, svg);
  const tip = document.createElement("div");
  tip.className = "odds-tip";
  tip.hidden = true;
  const hide = () => {
    tip.hidden = true;
    cross.setAttribute("visibility", "hidden");
    dots.forEach((d) => d.setAttribute("visibility", "hidden"));
  };
  hit.addEventListener("pointermove", (e) => {
    const rect = svg.getBoundingClientRect();
    const x = Math.min(R, Math.max(L, e.clientX - rect.left));
    const k = Math.round((x - L) / (R - L) * maxN);
    cross.setAttribute("x1", X(k));
    cross.setAttribute("x2", X(k));
    cross.setAttribute("visibility", "visible");
    tip.replaceChildren();
    const head = document.createElement("div");
    head.textContent = T("odds.encounters", { n: fmtNum(k) });
    tip.append(head);
    ODDS.forEach((o, i) => {
      const q = cumOdds(o.p, k);
      dots[i].setAttribute("cx", X(k));
      dots[i].setAttribute("cy", Y(q));
      dots[i].setAttribute("visibility", "visible");
      const row = document.createElement("div");
      const sw = document.createElement("i");
      sw.style.background = o.colour;
      row.append(sw, `${o.name()}: ${fmtPct(q)}`);
      tip.append(row);
    });
    tip.hidden = false;
    const left = X(k) + 12 + tip.offsetWidth > width ? X(k) - 12 - tip.offsetWidth : X(k) + 12;
    tip.style.left = `${left}px`;
    tip.style.top = `${TOP + 4}px`;
  });
  hit.addEventListener("pointerleave", hide);
  box.replaceChildren(svg, tip);
}
window.addEventListener("resize", () => { if (state) renderOdds(state); });

// ---------------------------------------------------------------- live view
let streamOk = false;
function ensureStream() {
  if (streamOk) return;
  streamOk = true;
  $("live").src = "/stream.mjpg?t=" + Date.now();
}
$("live").addEventListener("error", () => {
  streamOk = false;
  setTimeout(() => { if (state && state.capture_ok && !$("app").hidden) ensureStream(); }, 1500);
});
document.addEventListener("visibilitychange", () => {
  if (document.hidden) {
    $("live").removeAttribute("src");
    streamOk = false;
  } else if (state && state.capture_ok && !$("app").hidden) {
    ensureStream();
  }
});

// ---------------------------------------------------------------- actions
$("startBtn").addEventListener("click", async () => {
  busy = true;
  $("startBtn").disabled = true;
  $("controlMsg").className = "hint";
  $("controlMsg").textContent = T("ui.connecting");
  const r = await api("/api/start");
  busy = false;
  if (!r.ok) {
    $("controlMsg").className = "hint error";
    $("controlMsg").textContent = r.message || T("ui.start_failed");
  } else {
    $("controlMsg").className = "hint";
    $("controlMsg").textContent = T("ui.stop_hint");
  }
  poll();
});

$("stopBtn").addEventListener("click", async () => {
  await api("/api/stop");
  poll();
});

for (const id of ["retryCap", "setupRetryCap"]) {
  $(id).addEventListener("click", async () => {
    $("videoText").textContent = T("ui.cap_opening");
    await api("/api/retry-capture");
    poll();
  });
}

for (const id of ["checkPad", "setupCheckPad", "padHelpCheck"]) {
  $(id).addEventListener("click", async () => {
    $(id).disabled = true;
    $(id === "setupCheckPad" ? "setupPadText" : "padText").textContent = T("ui.checking");
    await api("/api/check-pad");
    setTimeout(poll, 300);
  });
}

// ---------------------------------------------------------------- manual pad
let padBusy = false;
document.querySelectorAll("#pad .pk").forEach((btn) => {
  btn.addEventListener("click", async () => {
    const key = btn.dataset.key;
    const last = state && state.last_stop;
    if (key === "FLEE" && last && last.kind === "shiny" &&
        !confirm(T("ui.confirm_flee"))) return;
    padBusy = true;
    document.querySelectorAll("#pad .pk").forEach((b) => { b.disabled = true; });
    const m = $("padMsg");
    m.className = "hint";
    m.textContent = T(key === "FLEE" ? "ui.to_run" : "ui.sending");
    const r = await api("/api/press", { key });
    padBusy = false;
    m.className = "hint " + (r.ok ? "good" : "error");
    m.textContent = r.message || T(r.ok ? "ui.sent" : "ui.send_failed");
    if (r.ok) {
      btn.classList.add("sent");
      setTimeout(() => btn.classList.remove("sent"), 400);
    }
    poll();
  });
});

$("testDiscord").addEventListener("click", async () => {
  const m = $("discordMsg");
  m.className = "hint";
  m.textContent = T("ui.sending");
  const r = await api("/api/test-discord");
  m.className = "hint " + (r.ok ? "good" : "error");
  m.textContent = r.ok ? T("ui.discord_ok") : T("ui.discord_fail", { message: r.message || T("ui.no_answer") });
});

// Where the error of a failed save is shown; settings without a place of their own use controlMsg.
const SETTING_MSG = {
  discord_webhook: "discordMsg", near_miss_at: "nearMsg",
  discord_problems: "alertsMsg", discord_near: "alertsMsg", discord_summary: "alertsMsg",
  discord_summary_hours: "alertsMsg",
};

async function saveSetting(name, value) {
  const r = await api("/api/settings", { [name]: value });
  if (!r.ok) say(SETTING_MSG[name] || "controlMsg", r.message || T("ui.save_failed"), "error");
  return r;
}

// The sidebar and the first-run page have their own port and capture pickers.
for (const [id, name] of [["port", "port"], ["capture", "capture"], ["setupPort", "port"], ["setupCapture", "capture"]]) {
  $(id).addEventListener("change", async (e) => {
    const r = await saveSetting(name, e.target.value);
    if (r.ok && state) {
      state.settings[name] = e.target.value;
      formLoaded = false;
    }
    poll();
  });
  $(id).addEventListener("focus", loadOptions);
}
for (const id of ["beep", "save_clip", "switch_capture", "lan", "check_updates"]) {
  $(id).addEventListener("change", (e) => saveSetting(id, e.target.checked));
}
$("updateInstall").addEventListener("click", installUpdate);
$("updateRetry").addEventListener("click", installUpdate);
$("updateCancel").addEventListener("click", () => api("/api/update/cancel").then(poll));
$("updateHide").addEventListener("click", async () => {
  $("updateBar").hidden = true;
  if (state && state.update_job) {  // a finished or failed update: forget it
    await api("/api/update/dismiss");
    poll();
    return;
  }
  const u = state && state.update;
  if (!u) return;
  const r = await saveSetting("update_dismissed", u.version);
  if (r.ok) state.settings.update_dismissed = u.version;
});
$("max_encounters").addEventListener("change", (e) => saveSetting("max_encounters", e.target.value));
$("discord_webhook").addEventListener("change", async (e) => {
  const v = e.target.value.trim();
  if (!v) return;
  const r = await saveSetting("discord_webhook", v);
  if (r.ok) {
    e.target.value = "";
    formLoaded = false;
    $("discordMsg").className = "hint good";
    $("discordMsg").textContent = T("ui.webhook_saved");
  }
});

// ---------------------------------------------------------------- Discord alerts
// Design option 2 ("Elegir avisos"): every message as Discord shows it, with its switch.
// The previews use the same texts the app sends, filled with this hunt's numbers.
function renderAlerts() {
  if (!state) return;
  const cfg = state.settings;
  const n = state.encounters || 0;
  const hours = cfg.discord_summary_hours || 3;
  const near = cfg.near_miss_at ?? 0.8;
  const first = Math.max(n - 386, 0);  // an example period of about 3 hours
  const previews = {
    shiny: [T("discord.shiny_title"), T("discord.shiny_text", { reason: T("stop.head_shiny"), total: fmtNum(n) })],
    discord_problems: [T("discord.asleep_title"), T("discord.asleep_text", { total: fmtNum(n) })],
    discord_near: [T("discord.near_title", { n: fmtNum(n) }),
      T("discord.near_text", { sparkle: fmtDec(Math.min(near + 0.1, 0.99), 2), at: fmtDec(near, 2) })],
    discord_summary: [T("discord.summary_title", { hours }), T("discord.summary_text", {
      count: fmtNum(n - first), first: fmtNum(first), last: fmtNum(n),
      rate: state.rate, near: 2,
      charm: fmtDec(100 * cumOdds(3 / 4096, n), 0), plain: fmtDec(100 * cumOdds(1 / 4096, n), 0),
    })],
  };
  for (const card of document.querySelectorAll("#alertsDialog .alert-card")) {
    const key = card.dataset.alert;
    const on = key === "shiny" || !!cfg[key];
    card.classList.toggle("off", !on);
    card.querySelector(".switch").setAttribute("aria-checked", String(on));
    card.querySelector(".embed-title").textContent = previews[key][0];
    card.querySelector(".embed-body").textContent = previews[key][1];
  }
  $("discord_summary_hours").value = String(hours);
  $("discord_summary_hours").disabled = !cfg.discord_summary;
}

$("chooseAlerts").addEventListener("click", () => {
  say("alertsMsg", "");
  renderAlerts();
  $("alertsDialog").showModal();
});
$("alertsClose").addEventListener("click", () => $("alertsDialog").close());
for (const btn of document.querySelectorAll("#alertsDialog .switch:not([disabled])")) {
  btn.addEventListener("click", async () => {
    const key = btn.dataset.setting;
    const value = btn.getAttribute("aria-checked") !== "true";
    const r = await saveSetting(key, value);
    if (r.ok && state) state.settings[key] = value;
    renderAlerts();
  });
}
$("discord_summary_hours").addEventListener("change", async (e) => {
  const hours = Number(e.target.value);
  const r = await saveSetting("discord_summary_hours", hours);
  if (r.ok && state) state.settings.discord_summary_hours = hours;
  renderAlerts();
});

// ---------------------------------------------------------------- first run actions
for (const id of ["closedSerial", "closedObs"]) {
  $(id).addEventListener("change", () => { if (state) renderSetup(state); });
}
$("setupDone").addEventListener("click", async () => {
  const r = await saveSetting("setup_done", true);
  if (!r.ok) return;
  await poll();
  // A fresh install only has the placeholder hunt: name the first real one right away.
  const p = state && state.profile;
  if (p && !p.calibrated && !p.encounters) openNewHunt();
});

// ---------------------------------------------------------------- near misses
// Design option 2 ("panel con sus vídeos"): the kept clips in their own panel, played in a dialog.
let nearClips = [];
let nearKeep = 30;
let nearKey = "";
let nearSeen = undefined;    // newest clip named in the encounter history
let nearIdx = 0;

async function loadNear() {
  try {
    const r = await fetch("/api/near-misses", { cache: "no-store" });
    const d = await r.json();
    nearClips = d.clips || [];
    nearKeep = d.keep || nearKeep;
  } catch (e) {
    console.warn("could not load the near-miss clips:", e);
    return;
  }
  renderNear();
}

// A new clip is announced with its encounter and written a few seconds later.
function watchNear(s) {
  const newest = (s.recent || []).find((r) => r.clip);
  const name = newest ? newest.clip : null;
  if (nearSeen === undefined) { nearSeen = name; return; }
  if (name && name !== nearSeen) {
    nearSeen = name;
    setTimeout(loadNear, 5000);
    setTimeout(loadNear, 15000);
  }
}

function nearWhen(c) {
  const d = new Date(c.time);
  if (isNaN(d)) return "";
  const time = d.toLocaleTimeString(locale(), { hour: "2-digit", minute: "2-digit" });
  const today = new Date().toDateString() === d.toDateString();
  return today ? T("near.today", { time }) : fmtDate(c.time) + " " + time;
}

function renderNear(force) {
  const key = LANG + "|" + nearClips.map((c) => c.name).join(",");
  if (key === nearKey && !force) return;
  nearKey = key;
  $("nearCount").textContent = T("near.count", { n: nearClips.length, keep: nearKeep });
  const list = $("nearList");
  list.replaceChildren();
  if (!nearClips.length) {
    const li = document.createElement("li");
    li.className = "empty";
    li.textContent = T("near.empty");
    list.append(li);
    return;
  }
  nearClips.forEach((c, i) => {
    const li = document.createElement("li");
    const info = document.createElement("span");
    info.className = "near-item";
    const title = document.createElement("strong");
    const score = document.createElement("span");
    score.textContent = fmtDec(c.score, 2);
    title.append(T("near.item", { n: fmtNum(c.n) }) + " ", score);
    const when = document.createElement("span");
    when.className = "hint";
    when.textContent = nearWhen(c);
    info.append(title, when);
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "btn play";
    btn.innerHTML = '<svg width="12" height="12" viewBox="0 0 12 12" aria-hidden="true"><path d="M3 2 L10 6 L3 10 Z" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"/></svg>';
    btn.append(T("near.view"));
    btn.addEventListener("click", () => openNear(i));
    li.append(info, btn);
    list.append(li);
  });
}

function openNear(i) {
  if (!nearClips.length) return;
  nearIdx = Math.max(0, Math.min(nearClips.length - 1, i));
  const c = nearClips[nearIdx];
  $("nearTitle").textContent = T("near.player_title", { n: fmtNum(c.n), score: fmtDec(c.score, 2) });
  $("nearNote").textContent = T("near.player_note", { when: nearWhen(c) }) + " · data\\clips\\" + c.name;
  $("nearVideo").src = "/clips/" + encodeURIComponent(c.name);
  $("nearPrev").disabled = nearIdx === 0;
  $("nearNext").disabled = nearIdx === nearClips.length - 1;
  if (!$("nearPlayer").open) $("nearPlayer").showModal();
}

$("nearPrev").addEventListener("click", () => openNear(nearIdx - 1));
$("nearNext").addEventListener("click", () => openNear(nearIdx + 1));
$("nearClose").addEventListener("click", () => $("nearPlayer").close());
$("nearPlayer").addEventListener("close", () => {
  $("nearVideo").pause();
  $("nearVideo").removeAttribute("src");
  $("nearVideo").load();
});
$("near_miss_clips").addEventListener("change", (e) => saveSetting("near_miss_clips", e.target.checked));
$("near_miss_at").addEventListener("change", async (e) => {
  const r = await saveSetting("near_miss_at", e.target.value);
  say("nearMsg", r.ok ? "" : r.message || T("ui.save_failed"), "error");
  if (!r.ok) formLoaded = false;       // put the saved value back
});

// Popovers close on an outside click or Escape.
document.addEventListener("click", () => {
  if (!$("campPicker").hidden) openCampPicker(false);
  if (!$("huntMenu").hidden) openHuntMenu(false);
});
$("huntMenu").addEventListener("click", (e) => e.stopPropagation());
document.addEventListener("keydown", (e) => {
  if (e.key !== "Escape") return;
  if (!$("campPicker").hidden) { openCampPicker(false); $("campBtn").focus(); }
  if (!$("huntMenu").hidden) { openHuntMenu(false); $("huntBtn").focus(); }
});

// ---------------------------------------------------------------- loop
const POLL_MS = 1000;

async function pollOnce() {
  try {
    const r = await fetch("/api/state", { cache: "no-store" });
    render(await r.json());
  } catch (e) {
    console.warn("could not read the state:", e);
    $("phase").textContent = T("ui.offline");
  }
}

// One request at a time: a poll asked for while one is in flight runs right after it.
let pollPromise = null;
let pollAgain = false;
function poll() {
  if (pollPromise) {
    pollAgain = true;
    return pollPromise;
  }
  pollPromise = (async () => {
    do {
      pollAgain = false;
      await pollOnce();
    } while (pollAgain);
  })().finally(() => { pollPromise = null; });
  return pollPromise;
}

async function pollLoop() {
  try {
    await poll();
  } finally {
    setTimeout(pollLoop, POLL_MS);
  }
}

// Closing the window lets the app finish (it stops a running hunt safely).
window.addEventListener("pagehide", () => navigator.sendBeacon("/api/bye"));

// The poll loop starts on its own, so a slow or failed start-up step never stops it.
loadI18n().then(poll).then(loadOptions).then(loadNear);
setTimeout(pollLoop, POLL_MS);
