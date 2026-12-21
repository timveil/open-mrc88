"use strict";

// The token arrives in the URL's fragment once; keep it so a home-screen shortcut still works.
const TOKEN_KEY = "mrc88-remote-token";
const token = location.hash.slice(1) || localStorage.getItem(TOKEN_KEY) || "";
if (token) localStorage.setItem(TOKEN_KEY, token);

const zonesEl = document.getElementById("zones");
const errorEl = document.getElementById("error");
const cards = new Map(); // zone number -> {root, controls}
let pollSeconds = 2;
let pollTimer = null;
let busy = 0; // requests in flight: a poll then would show a state the unit hasn't reached yet
let allOffPending = false;

async function api(method, path, body) {
  const options = { method, headers: { "X-MRC88-Token": token } };
  if (body !== undefined) {
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  const response = await fetch(path, options);
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
  return data;
}

function showError(message) {
  errorEl.textContent = message;
  errorEl.hidden = !message;
}

async function send(path, body) {
  busy += 1;
  try {
    render(await api("POST", path, body));
    showError("");
    return true;
  } catch (error) {
    showError(error.message);
    return false;
  } finally {
    busy -= 1;
  }
}

// Show a change at once and send it. Changes made while a request is in flight are merged and
// sent together after it, so quick taps on + cost one message, not one each.
async function change(c, changes) {
  Object.assign(c.wanted, changes);
  Object.assign(c.state, changes);
  show(c);
  if (c.sending) return;
  while (Object.keys(c.wanted).length) {
    c.sending = c.wanted;
    c.wanted = {};
    show(c);
    if (!await send(c.path, c.sending)) c.wanted = {};
  }
  c.sending = null;
  if (c.confirmed) c.state = { ...c.confirmed };
  show(c);
}

// A keypad icon, drawn as rects so it stays sharp at any size and takes the button's colour.
function iconSvg(rows) {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("viewBox", `0 0 ${rows[0].length} ${rows.length}`);
  svg.setAttribute("aria-hidden", "true");
  svg.setAttribute("shape-rendering", "crispEdges");
  rows.forEach((row, y) => {
    for (const run of row.matchAll(/#+/g)) {
      const rect = document.createElementNS(ns, "rect");
      for (const [key, value] of Object.entries({ x: run.index, y, width: run[0].length, height: 1 })) {
        rect.setAttribute(key, value);
      }
      svg.append(rect);
    }
  });
  return svg;
}

function addSource(c, source, name, icon) {
  const button = document.createElement("button");
  button.type = "button";
  button.title = name;
  button.setAttribute("aria-label", name);
  button.append(icon ? iconSvg(icon) : name);
  button.addEventListener("click", () => { if (source !== c.state.source) change(c, { source }); });
  c.source.append(button);
  c.sources.set(source, button);
  return button;
}

// Treble and bass in dB (2 dB a step, flat in the middle); balance as how far off centre, and which way.
function toneText(value, flat) {
  const db = (value - flat) * 2;
  return db > 0 ? `+${db} dB` : `${db} dB`;
}

function balanceText(value, centre) {
  // Both centre - 1 and centre mean no offset (the unit keeps which side it was nudged from).
  if (value === centre || value === centre - 1) return "Centre";
  return value < centre ? `L ${centre - 1 - value}` : `R ${value - centre}`;
}

function makeLevel(c, row, setting, max, text) {
  const level = {
    slider: row.querySelector(".level-slider"),
    value: row.querySelector(".tone-value"),
    dragging: false,
    text,
  };
  level.slider.max = max;
  const step = (delta) => {
    const value = Math.min(max, Math.max(0, c.state[setting] + delta));
    if (value !== c.state[setting]) change(c, { [setting]: value });
  };
  row.querySelector(".down").addEventListener("click", () => step(-1));
  row.querySelector(".up").addEventListener("click", () => step(1));
  level.slider.addEventListener("input", () => {
    level.dragging = true;
    level.value.value = text(Number(level.slider.value));
  });
  level.slider.addEventListener("change", () => {
    level.dragging = false;
    change(c, { [setting]: Number(level.slider.value) });
  });
  c.levels.set(setting, level);
}

function makeCard(zone, sources, limits) {
  const root = document.getElementById("zone-card").content.firstElementChild.cloneNode(true);
  const c = {
    name: root.querySelector(".name"),
    power: root.querySelector(".power"),
    controls: root.querySelector(".controls"),
    source: root.querySelector(".source"),
    volume: root.querySelector(".volume"),
    level: root.querySelector(".level"),
    mute: root.querySelector(".mute"),
    unavailable: root.querySelector(".unavailable"),
    sources: new Map(), // source number -> its button
    levels: new Map(), // treble, bass, balance -> their slider and readout
    flat: root.querySelector(".flat"),
    dragging: false,
    path: `/api/zones/${zone}`,
    state: null, // what the card shows, including changes the unit hasn't confirmed
    confirmed: null, // what the unit last reported
    wanted: {}, // changes to send next
    sending: null, // changes in flight
  };
  for (const { source, name, icon } of sources) addSource(c, source, name, icon);
  const { volumeMax, toneMax, toneFlat, balanceMax, balanceCentre } = limits;
  c.volume.max = volumeMax;
  c.power.addEventListener("click", () => change(c, { power: !c.state.power }));
  c.mute.addEventListener("click", () => change(c, { mute: !c.state.mute }));
  const step = (delta) => {
    const volume = Math.min(volumeMax, Math.max(0, c.state.volume + delta));
    if (volume !== c.state.volume) change(c, { volume });
  };
  root.querySelector(".volume-row .down").addEventListener("click", () => step(-1));
  root.querySelector(".volume-row .up").addEventListener("click", () => step(1));
  for (const row of root.querySelectorAll(".tone-row")) {
    const setting = row.dataset.setting;
    if (setting === "balance") makeLevel(c, row, setting, balanceMax, (v) => balanceText(v, balanceCentre));
    else makeLevel(c, row, setting, toneMax, (v) => toneText(v, toneFlat));
  }
  c.flatValues = { treble: toneFlat, bass: toneFlat, balance: balanceCentre };
  c.flat.addEventListener("click", () => change(c, c.flatValues));
  // Send the volume when the slider is let go, not on every step of the drag.
  c.volume.addEventListener("input", () => { c.dragging = true; c.level.value = c.volume.value; });
  c.volume.addEventListener("change", () => {
    c.dragging = false;
    change(c, { volume: Number(c.volume.value) });
  });
  zonesEl.append(root);
  return c;
}

function render(state) {
  pollSeconds = state.poll;
  for (const zone of state.zones) {
    let c = cards.get(zone.zone);
    if (!c) {
      c = makeCard(zone.zone, state.sources, state);
      cards.set(zone.zone, c);
    }
    c.confirmed = zone;
    c.state = { ...zone, ...c.sending, ...c.wanted };
    show(c);
  }
}

function show(c) {
  const zone = c.state;
  const pending = { ...c.sending, ...c.wanted };
  c.name.textContent = zone.name;
  c.unavailable.hidden = zone.available;
  c.power.disabled = !zone.available || "power" in pending || allOffPending;
  if (!zone.available) {
    c.controls.hidden = true;
    return;
  }
  c.power.textContent = "power" in pending ? (zone.power ? "Turning on" : "Turning off") : (zone.power ? "On" : "Off");
  c.power.setAttribute("aria-pressed", String(zone.power));
  c.controls.hidden = !zone.power;
  if (!c.sources.has(zone.source)) {
    // One this remote doesn't offer, picked at a keypad: show it, but the server refuses to select it.
    addSource(c, zone.source, `Source ${zone.source}`, null).disabled = true;
  }
  for (const [source, button] of c.sources) {
    const current = source === zone.source;
    button.setAttribute("aria-pressed", String(current));
    button.setAttribute("aria-busy", String(current && "source" in pending));
    button.hidden = button.disabled && !current;
  }
  if (!c.dragging) {
    c.volume.value = zone.volume;
    c.level.value = zone.volume;
  }
  c.mute.textContent = zone.mute ? "Muted" : "Mute";
  c.mute.setAttribute("aria-pressed", String(zone.mute));
  for (const name of ["power", "mute"]) c[name].setAttribute("aria-busy", String(name in pending));
  c.level.setAttribute("aria-busy", String("volume" in pending));
  for (const [setting, level] of c.levels) {
    if (!level.dragging) {
      level.slider.value = zone[setting];
      level.value.value = level.text(zone[setting]);
    }
    level.value.setAttribute("aria-busy", String(setting in pending));
  }
  const flat = Object.entries(c.flatValues).every(([setting, value]) =>
    zone[setting] === value || (setting === "balance" && zone[setting] === value - 1));
  c.flat.disabled = flat;
}

async function poll() {
  clearTimeout(pollTimer);
  if (document.visibilityState === "visible" && busy === 0) {
    try {
      render(await api("GET", "/api/state"));
      showError("");
    } catch (error) {
      showError(error.message);
    }
  }
  pollTimer = setTimeout(poll, pollSeconds * 1000);
}

const allOffEl = document.getElementById("all-off");

function setAllOffPending(pending) {
  allOffPending = pending;
  allOffEl.disabled = pending;
  allOffEl.textContent = pending ? "Turning off" : "All off";
  allOffEl.setAttribute("aria-busy", String(pending));
  for (const c of cards.values()) show(c);
}

allOffEl.addEventListener("click", async () => {
  if (!confirm("Turn every zone off?")) return;
  for (const c of cards.values()) c.wanted = {}; // or a change still queued would follow it
  setAllOffPending(true);
  await send("/api/all-off", {});
  setAllOffPending(false);
});
document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible") poll(); });

if (!token) {
  showError("Open the link mrc88 remote printed, with its #token, once on this device.");
} else {
  poll();
}
