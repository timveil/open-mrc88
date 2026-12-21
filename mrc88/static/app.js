"use strict";
// The project.toml editor. Everything from the project is inserted with textContent or as an
// attribute or input value, never as HTML: names come from .ddp files, which are untrusted.

const SVG_NS = "http://www.w3.org/2000/svg";
const TOKEN = location.hash.slice(1);
const EDITED = ["links", "zones", "commands", "buttons"]; // what Save sends; the server checks all of it

// Key shapes on the keypad face, by GTLView key: the layout of docs/images/keypad-front.svg
// (tools/panels.py). [x, y, width, height] around the centre; POWER is round.
const KEY_SHAPES = {
  1: [340, 230, 52, 20], 2: [340, 268, 52, 20],
  11: [100, 230, 52, 20], 12: [100, 268, 52, 20],
  14: [120, 318, 52, 20], 15: [320, 318, 52, 20],
  16: [220, 222, 70, 20], 17: [220, 314, 70, 20],
  19: [160, 268, 34, 40], 18: [280, 268, 34, 40], 20: [220, 268, 62, 30],
};
for (let i = 0; i < 4; i++) {
  KEY_SHAPES[3 + i] = [140 + i * 54, 55, 44, 14];
  KEY_SHAPES[7 + i] = [140 + i * 54, 175, 44, 14];
}
const POWER = 13;

// painting: while dragging on the icon grid, the value the drag paints (true lights pixels).
const state = { data: null, saved: null, zone: null, page: null, button: null, icon: null, painting: null, dragging: null, reviewed: null };

// Undo and redo since the last load or save, as snapshots of edits(). Changes closer together
// than UNDO_GAP_MS (typing a name, dragging across icon pixels) undo as one step.
const UNDO_GAP_MS = 700;
const REPEAT_MAX = 30; // the checks of projectfile._edit_command
const PORT_MAX = 255;
const undoState = { past: [], future: [], current: null, at: 0, restoring: false };

function el(tag, attributes = {}, text = "") {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
  if (text) node.textContent = text;
  return node;
}

function svg(tag, attributes = {}) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, String(value));
  return node;
}

function button(label, onclick, title = "") {
  const node = el("button", title ? { type: "button", title } : { type: "button" }, label);
  node.onclick = onclick;
  return node;
}

// --- loading and saving ------------------------------------------------------------------

function edits() {
  const icons = Object.fromEntries(Object.entries(state.data.icons)
    .filter(([, icon]) => icon.pixels).map(([id, icon]) => [id, { pixels: icon.pixels }]));
  return { ...Object.fromEntries(EDITED.map((key) => [key, state.data[key]])), icons };
}

function savedCommand(name) {
  return JSON.parse(state.saved).commands[name];
}

function changed() {
  const now = state.data === null ? null : JSON.stringify(edits());
  if (now !== null && !undoState.restoring && now !== undoState.current) {
    if (Date.now() - undoState.at > UNDO_GAP_MS || !undoState.past.length) undoState.past.push(undoState.current);
    undoState.future = [];
    undoState.current = now;
    undoState.at = Date.now();
  }
  const dirty = now !== null && now !== state.saved;
  const marked = document.querySelectorAll("[aria-invalid=true]").length;
  const found = state.data === null ? [] : problems();
  document.getElementById("save").disabled = !dirty || marked > 0 || found.length > 0;
  showUploadButton(dirty);
  document.getElementById("undo").disabled = !undoState.past.length;
  document.getElementById("redo").disabled = !undoState.future.length;
  setStatus(found.length ? found[0] : marked ? "Fix the marked fields to save" : dirty ? "Unsaved changes" : "");
  for (const render of [showKeypad, showCommandUses]) render();
}

// What the server would refuse that no single field shows; Save stays off while any remain.
function problems() {
  const found = [];
  for (const [id, pressed] of Object.entries(state.data.buttons)) {
    if (holdWithoutPress(pressed)) found.push(`${state.data.keys[pressed.key]} (button ${id}): a hold needs a press`);
  }
  state.data.links.forEach((link) => { const message = linkProblem(link); if (message) found.push(message); });
  return found;
}

function holdWithoutPress(pressed) {
  return pressed.hold.length > 0 && pressed.press.length === 0;
}

function linkProblem(link) {
  const [first, second] = link.zones;
  if (first === second) return `Zone ${first} can't be linked to itself`;
  const pair = (zones) => [...zones].sort((a, b) => a - b).join(" ");
  if (state.data.links.some((other) => other !== link && pair(other.zones) === pair(link.zones))) {
    return `Zones ${first} and ${second} are linked twice`;
  }
  return "";
}

// Marks a field as wrong with the reason under it, or clears the mark when message is empty.
function markField(input, message) {
  input.classList.toggle("invalid", Boolean(message));
  input.setAttribute("aria-invalid", String(Boolean(message)));
  let note = input.nextElementSibling?.classList.contains("field-error") ? input.nextElementSibling : null;
  if (!message) {
    note?.remove();
    input.removeAttribute("aria-describedby");
    return;
  }
  if (!note) {
    note = el("span", { class: "field-error", id: `field-error-${++markField.count}` });
    input.after(note);
  }
  input.setAttribute("aria-describedby", note.id);
  note.textContent = message;
}
markField.count = 0;

function resetHistory() {
  Object.assign(undoState, { past: [], future: [], current: state.saved, at: 0 });
}

function undo() {
  step(undoState.past, undoState.future);
}

function redo() {
  step(undoState.future, undoState.past);
}

function step(from, to) {
  if (!from.length) return;
  to.push(undoState.current);
  undoState.current = from.pop();
  undoState.at = 0; // the next edit starts a new step
  const snapshot = JSON.parse(undoState.current);
  for (const key of EDITED) state.data[key] = snapshot[key];
  for (const [id, icon] of Object.entries(snapshot.icons)) {
    state.data.icons[id].pixels = icon.pixels;
    state.data.icons[id].image = iconImage(icon.pixels);
  }
  undoState.restoring = true;
  try {
    showCommands();
    showZones();
    showIcons();
    changed();
  } finally {
    undoState.restoring = false;
  }
}

function setStatus(text) {
  const status = document.getElementById("status");
  status.textContent = text;
  status.title = text; // the header may cut a long message short
}

function showError(message) {
  const error = document.getElementById("error");
  error.textContent = message ?? "";
  error.hidden = !message;
}

async function request(method, body, path = "/api/project") {
  const headers = { "X-MRC88-Token": TOKEN };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const response = await fetch(path, { method, headers, body: body && JSON.stringify(body) });
  return { ok: response.ok, body: await response.json() };
}

function show(data) {
  state.data = data;
  for (const icon of Object.values(data.icons)) if (icon.pixels) icon.image = iconImage(icon.pixels);
  state.saved = JSON.stringify(edits());
  resetHistory();
  document.getElementById("project-name").textContent = data.name;
  document.title = `${data.name} · MRC88 editor`;
  // Absolute paths are long; show the file names and keep the paths for the tooltip.
  const fileName = (path) => path.split(/[\\/]/).pop();
  const files = document.getElementById("files");
  files.textContent = `${fileName(data.project)} · base ${fileName(data.base)}`;
  files.title = `${data.project}\nbase ${data.base}`;
  showChanges(data.changes);
  showZoneChoices();
  showCommands();
  showZones();
  showIcons();
  changed();
}

async function load() {
  showError(null);
  const { ok, body } = await request("GET");
  if (!ok) {
    showError(body.error);
    return;
  }
  show(body);
}

// Saves `sent`: by default the edits as they are now; the review dialog passes the ones it showed.
async function save(sent = { version: state.data.version, ...edits() }) {
  showError(null);
  setStatus("Saving...");
  const { ok, body } = await request("POST", sent);
  if (!ok) {
    showError(body.error);
    setStatus("Not saved");
    return;
  }
  show(body);
  setStatus("Saved");
}

// Save asks the server what it would write and shows it; the dialog's Save writes it.
async function review() {
  if (document.getElementById("save").disabled) return;
  showError(null);
  setStatus("Checking...");
  // A copy: edits() holds the live objects, which later edits would change under it.
  const sent = JSON.parse(JSON.stringify({ version: state.data.version, ...edits() }));
  const { ok, body } = await request("POST", sent, "/api/project/preview");
  // An edit or revert while the preview was on its way makes it stale; don't show or save it.
  if (JSON.stringify({ version: state.data.version, ...edits() }) !== JSON.stringify(sent)) {
    setStatus("Changed while checking; press Save again");
    return;
  }
  if (!ok) {
    showError(body.error);
    setStatus("Not saved");
    return;
  }
  if (!body.diff && !body.icons.length) {
    save(sent);
    return;
  }
  state.reviewed = sent; // the modal dialog blocks edits until it closes
  const lines = body.diff.split("\n").filter((line, i, all) => line || i < all.length - 1).map((line) => {
    const kind = line.startsWith("@@") ? "hunk" : line.startsWith("+") && !line.startsWith("+++") ? "add"
      : line.startsWith("-") && !line.startsWith("---") ? "del" : "";
    return el("span", kind ? { class: kind } : {}, line);
  });
  document.getElementById("review-diff").replaceChildren(...lines);
  document.getElementById("review-diff").hidden = !body.diff;
  document.getElementById("review-icons").textContent = body.icons.length
    ? `Redraws ${body.icons.join(", ")}.` : "";
  setStatus("Unsaved changes");
  document.getElementById("review").showModal();
  document.getElementById("review-save").focus();
}

// --- upload --------------------------------------------------------------------------------

const UPLOAD_POLL_MS = 500;

// Upload sends project.toml as saved, so it waits for unsaved edits to be saved or reverted.
function showUploadButton(dirty) {
  const upload = document.getElementById("upload");
  const target = state.data?.upload;
  upload.disabled = !target || dirty;
  upload.title = !target ? "Start mrc88 ui with --port DEVICE (or --dry-run) to upload from here"
    : dirty ? "Save first: Upload sends project.toml as saved" : `Send the saved project to ${target}`;
}

function openUpload() {
  if (document.getElementById("upload").disabled) return;
  const dialog = document.getElementById("upload-dialog");
  document.getElementById("upload-what").textContent =
    `Replace the project in the MRC88 on ${state.data.upload} with ${state.data.name}, as saved in project.toml.`;
  showUploadStep("confirm");
  dialog.showModal();
  document.getElementById("upload-cancel").focus();
}

// confirm: asking; running: sending, the dialog can't be closed; done: the result, and Close.
function showUploadStep(step, result = null) {
  const confirm = document.getElementById("upload-confirm");
  const cancel = document.getElementById("upload-cancel");
  const message = document.getElementById("upload-result");
  confirm.hidden = step !== "confirm";
  confirm.disabled = false;
  cancel.disabled = step === "running";
  cancel.textContent = step === "done" ? "Close" : "Cancel";
  document.getElementById("upload-note").hidden = step !== "confirm";
  const log = document.getElementById("upload-log");
  if (step === "confirm") log.textContent = "";
  log.hidden = !log.textContent;
  message.className = result?.ok === true ? "ok" : result?.ok === false ? "error" : "";
  message.textContent = result?.text ?? (step === "running" ? "Sending..." : "");
}

const UPLOAD_RESULTS = {
  verified: { ok: true, text: "Uploaded. The unit's checksums match the compiled project." },
  mismatch: { ok: false, text: "Sent, but the unit's checksums don't match the project. Upload again, or check the log." },
  failed: { ok: false, text: "The upload stopped. The unit's project may be incomplete: upload again." },
};

async function startUpload() {
  document.getElementById("upload-confirm").disabled = true;
  const { ok, body } = await request("POST", { version: state.data.version }, "/api/project/upload");
  if (!ok) {
    showUploadStep("done", { ok: false, text: `Not sent: ${body.error.replace(/^not sent: /, "")}` });
    return;
  }
  showUploadStep("running");
  for (let status = body; ; ) {
    const log = document.getElementById("upload-log");
    log.textContent = status.log.join("\n");
    log.hidden = !log.textContent;
    log.scrollTop = log.scrollHeight;
    if (status.state !== "running") {
      const result = UPLOAD_RESULTS[status.state];
      showUploadStep("done", status.error ? { ok: false, text: `${result.text} (${status.error})` } : result);
      return;
    }
    await new Promise((resolve) => setTimeout(resolve, UPLOAD_POLL_MS));
    try {
      status = (await request("GET", undefined, "/api/project/upload")).body;
    } catch (error) {
      if (!(error instanceof TypeError)) throw error; // fetch's network failure
      showUploadStep("done", { ok: false, text: "Lost contact with mrc88 ui; its terminal shows how the upload ended." });
      return;
    }
  }
}

function revert() {
  if (state.data && JSON.stringify(edits()) !== state.saved && !confirm("Discard your unsaved edits?")) return;
  load();
}

function showChanges(changes) {
  const box = document.getElementById("changes");
  box.hidden = changes.length === 0;
  box.querySelector("summary").textContent =
    `${changes.length} change${changes.length === 1 ? "" : "s"} from the base project (as saved)`;
  box.querySelector("ul").replaceChildren(...changes.map((change) => el("li", {}, change)));
}

// --- keypad -------------------------------------------------------------------------------

function showZoneChoices() {
  const select = document.getElementById("zone");
  const zones = [...new Set(state.data.pages.map((page) => page.zone))];
  select.replaceChildren(...zones.map((zone) =>
    el("option", { value: String(zone) }, zone === null ? "Other pages" : `Zone ${zone}`)));
  if (!zones.includes(state.zone)) state.zone = zones[0];
  select.value = String(state.zone);
  select.onchange = () => {
    state.zone = select.value === "null" ? null : Number(select.value);
    state.page = null;
    state.button = null;
    showPages();
  };
  showPages();
}

function showPages() {
  const pages = state.data.pages.filter((page) => page.zone === state.zone);
  if (!pages.some((page) => page.id === state.page)) state.page = pages[0]?.id ?? null;
  const list = document.getElementById("page-list");
  list.replaceChildren(...pages.map((page) => {
    const item = el("li", page.id === state.page ? { class: "current" } : {}, pageLabel(page));
    item.onclick = () => { state.page = page.id; state.button = null; showPages(); };
    return item;
  }));
  showKeypad();
}

function pageLabel(page) {
  return page.zone === null ? `Page ${page.id}` : page.title.replace(`zone ${page.zone}`, "").replace(/^, /, "")
    .replace(/^./, (c) => c.toUpperCase());
}

function pageButtons(page) {
  // The page's own buttons, plus those of the home page it includes, by key.
  const byKey = {};
  const home = state.data.pages.find((p) => p.id === page.home);
  for (const source of [home, page]) {
    for (const id of source?.buttons ?? []) byKey[state.data.buttons[id].key] = id;
  }
  return byKey;
}

function showKeypad() {
  if (!state.data) return;
  const face = document.getElementById("keypad-face");
  const page = state.data.pages.find((p) => p.id === state.page);
  document.getElementById("page-title").textContent = page ? `Page ${page.id}: ${page.title}` : "";
  face.replaceChildren(svg("rect", { x: 40, y: 20, width: 360, height: 340, rx: 10, class: "keypad-body" }));
  if (page) {
    const byKey = pageButtons(page);
    face.append(svg("rect", { x: 108, y: 68, width: 224, height: 94, rx: 3, class: "lcd" }));
    drawIcons(face);
    for (const key of [...Object.keys(KEY_SHAPES).map(Number), POWER]) drawKey(face, key, byKey[key]);
  }
  showButton();
}

function drawKey(face, key, id) {
  const pressed = id && state.data.buttons[id];
  const kind = !pressed ? "missing" : pressed.press.length || pressed.hold.length ? "programmed" : "empty";
  const classes = `key ${kind}${pressed && holdWithoutPress(pressed) ? " problem" : ""}${id && id === state.button ? " selected" : ""}`;
  let shape;
  let label;
  if (key === POWER) {
    shape = svg("circle", { cx: 75, cy: 115, r: 14, class: classes });
    // The power symbol, not the word: "POWER" doesn't fit inside the round key.
    label = svg("path", { d: "M78.86 110.4 A6 6 0 1 1 71.14 110.4 M75 107.5 V114", class: "power-icon" });
  } else {
    const [x, y, w, h] = KEY_SHAPES[key];
    shape = svg("rect", { x: x - w / 2, y: y - h / 2, width: w, height: h, rx: Math.min(h / 2, 10), class: classes });
    label = svg("text", { x, y: y + 2.5 });
  }
  if (key !== POWER) label.textContent = key >= 3 && key <= 10 ? "" : state.data.keys[key];
  const title = svg("title");
  title.textContent = `${state.data.keys[key]}${id ? ` (button ${id})` : ": no button on this page"}`;
  shape.append(title);
  if (id) shape.onclick = () => { state.button = id; showKeypad(); };
  face.append(shape, label);
}

function drawIcons(face) {
  // Each source key's icon, where the LCD shows it: above SOURCE 1-4, below SOURCE 5-8.
  for (const [id, icon] of Object.entries(state.data.icons)) {
    for (const key of icon.keys) {
      if (key < 3 || key > 10) continue;
      const [x, y] = KEY_SHAPES[key];
      face.append(svg("image", {
        href: icon.image, class: "lcd-icon", width: 46.5, height: 13.5,
        x: x - 23.25, y: key <= 6 ? y + 22 : y - 36, "data-icon": id,
      }));
    }
  }
}

function showButton() {
  const detail = document.getElementById("button-detail");
  const current = state.button && state.data.buttons[state.button];
  if (!current) {
    detail.replaceChildren(el("p", { class: "hint" }, "Select a key to see and edit what it does."));
    return;
  }
  const parts = [el("h2", {}, `${state.data.keys[current.key]} (button ${state.button})`)];
  for (const kind of ["press", "hold"]) {
    parts.push(el("h3", {}, kind === "press" ? "Press" : "Hold (needs a press)"));
    if (kind === "hold" && holdWithoutPress(current)) {
      parts.push(el("p", { class: "field-error" }, "A hold needs a press: add a press command, or remove these."));
    }
    const names = current[kind];
    const list = el("ol", { class: "steps" });
    names.forEach((name, i) => {
      const item = el("li", { draggable: "true", title: "Drag to reorder, or to move between press and hold" });
      item.append(el("span", { class: "grip", "aria-hidden": "true" }, "⠿"), el("code", {}, name),
        el("span", { class: "describe" }, describe(state.data.commands[name])),
        button("↑", () => move(names, i, -1), "Run earlier"),
        button("↓", () => move(names, i, 1), "Run later"),
        button("✕", () => { names.splice(i, 1); changed(); }, "Remove"));
      item.ondragstart = (event) => {
        state.dragging = { kind, from: i };
        event.dataTransfer.effectAllowed = "move";
        event.dataTransfer.setData("text/plain", name);
        item.classList.add("dragging");
      };
      item.ondragend = () => { state.dragging = null; item.classList.remove("dragging"); };
      dropTarget(item, current, kind, () => i);
      list.append(item);
    });
    if (!names.length) {
      const empty = el("li", { class: "hint empty" }, "Nothing.");
      dropTarget(empty, current, kind, () => 0);
      list.append(empty);
    }
    dropTarget(list, current, kind, () => names.length); // below the last step: to the end
    parts.push(list, addCommand(names));
  }
  parts.push(copyButtonTo(state.button));
  detail.replaceChildren(...parts);
}

// Lets a dragged step be dropped before this item: in the same list to reorder it, or in the
// other list to move it between press and hold.
function dropTarget(item, pressed, kind, index) {
  item.ondragover = (event) => {
    if (!state.dragging) return;
    event.preventDefault();
    event.stopPropagation(); // a step's own target wins over its list's
    item.classList.add("drop-before");
  };
  item.ondragleave = () => item.classList.remove("drop-before");
  item.ondrop = (event) => {
    if (!state.dragging) return;
    event.preventDefault();
    event.stopPropagation();
    item.classList.remove("drop-before");
    const { kind: fromKind, from } = state.dragging;
    state.dragging = null;
    let to = index();
    const [name] = pressed[fromKind].splice(from, 1);
    if (fromKind === kind && from < to) to -= 1; // removing it shifted the later items up
    pressed[kind].splice(to, 0, name);
    changed();
  };
}

// Copies this button's press and hold steps onto another button, replacing what that one does.
function copyButtonTo(id) {
  const row = el("div", { class: "add copy-to" });
  const select = el("select", { "aria-label": "Button to copy to" });
  for (const page of state.data.pages) {
    const group = el("optgroup", { label: page.zone === null ? pageLabel(page) : `Zone ${page.zone}: ${pageLabel(page)}` });
    for (const other of page.buttons.map(String)) {
      if (other === String(id)) continue;
      group.append(el("option", { value: other }, `${state.data.keys[state.data.buttons[other].key]} (button ${other})`));
    }
    if (group.children.length) select.append(group);
  }
  const copy = () => {
    const source = state.data.buttons[id];
    const target = state.data.buttons[select.value];
    if (!target) return;
    target.press = [...source.press];
    target.hold = [...source.hold];
    changed();
    document.getElementById("copy-note").textContent =
      `Copied to ${state.data.keys[target.key]} (button ${select.value}). Undo brings back what it did.`;
  };
  const action = button("Copy", copy, "Replace the other button's press and hold steps with these");
  if (!select.options.length) { // a project with one button has nowhere to copy to
    select.append(el("option", { value: "" }, "No other buttons"));
    select.disabled = action.disabled = true;
  }
  row.append(el("label", {}, "Copy these steps to"), select, action);
  const section = el("div");
  section.append(el("h3", {}, "Copy"), row, el("p", { class: "hint", id: "copy-note", "aria-live": "polite" }));
  return section;
}

function move(names, i, step) {
  const j = i + step;
  if (j < 0 || j >= names.length) return;
  [names[i], names[j]] = [names[j], names[i]];
  changed();
}

function addCommand(names) {
  const row = el("div", { class: "add" });
  const input = el("input", { list: "command-names", placeholder: "Add a command by name", "aria-label": "Command name" });
  const add = () => {
    if (!(input.value in state.data.commands)) {
      input.classList.add("invalid");
      return;
    }
    names.push(input.value);
    changed();
  };
  input.onkeydown = (event) => { if (event.key === "Enter") add(); };
  input.oninput = () => input.classList.remove("invalid");
  row.append(input, button("Add", add));
  return row;
}

function describe(command) {
  if (!command) return "(unknown command)";
  return [command.name, command.device ? `on ${command.device}` : "", details(command)].filter(Boolean).join(", ");
}

// What the Type column says for each project.toml `kind`.
const KIND_NAMES = { amp: "Xantech", ir: "IR", "ir library": "IR (library)", rs232: "Serial", delay: "Delay" };

// One command field in words; the fields the editor shows as inputs never reach here.
function fieldText(key, value) {
  const text = Array.isArray(value) ? value.join(" ") : value;
  switch (key) {
    case "amp": return `command ${text}`;
    case "codes": return `${text} IR code${value === 1 ? "" : "s"}`;
    case "page": return `goes to page ${text}`;
    case "conditions": return `${text} routing condition${value === 1 ? "" : "s"}`;
    case "delay_ms": return `delay ${text} ms`;
    default: return `${key} ${text}`;
  }
}

function details(command, skip = ["kind", "name", "device", "like"]) {
  return Object.entries(command).filter(([key]) => !skip.includes(key))
    .map(([key, value]) => fieldText(key, value)).join("; ");
}

// --- commands ----------------------------------------------------------------------------

function uses() {
  const counts = {};
  for (const pressed of Object.values(state.data.buttons)) {
    for (const name of [...pressed.press, ...pressed.hold]) counts[name] = (counts[name] ?? 0) + 1;
  }
  return counts;
}

function showCommands() {
  const list = document.getElementById("command-names");
  list.replaceChildren(...Object.entries(state.data.commands).map(([name, command]) =>
    el("option", { value: name, label: describe(command) })));
  const rows = Object.entries(state.data.commands).map(([name, command]) => commandRow(name, command));
  document.querySelector("#commands tbody").replaceChildren(...rows);
  showCommandUses();
}

// Hides the rows that don't match the filter box: any word of it, in the command's name, Dragon
// name, type, device or route.
function filterCommands() {
  const words = document.getElementById("command-filter").value.toLowerCase().split(/\s+/).filter(Boolean);
  const rows = [...document.querySelectorAll("#commands tbody tr")];
  let shown = 0;
  for (const row of rows) {
    const command = state.data.commands[row.dataset.command];
    const text = [row.dataset.command, command.name, KIND_NAMES[command.kind] ?? command.kind, command.device,
      command.route].filter(Boolean).join(" ").toLowerCase();
    row.hidden = !words.every((word) => text.includes(word));
    if (!row.hidden) shown++;
  }
  document.getElementById("command-count").textContent =
    words.length ? `${shown} of ${rows.length} commands` : `${rows.length} commands`;
}

// The buttons that run a command, with the page each is first shown on.
function usedBy(name) {
  return Object.entries(state.data.buttons).flatMap(([id, pressed]) => {
    const kinds = ["press", "hold"].filter((kind) => pressed[kind].includes(name));
    if (!kinds.length) return [];
    const page = state.data.pages.find((p) => p.buttons.some((b) => String(b) === id));
    return [{ id, pressed, kinds, page }];
  });
}

function showOnKeypad(page, id) {
  document.querySelector("nav [data-tab=keypad]").click();
  state.zone = page.zone;
  state.page = page.id;
  state.button = page.buttons.find((b) => String(b) === id);
  showZoneChoices();
}

function commandRow(name, command) {
  const row = el("tr", { "data-command": name });
  // Each cell carries its column's name, shown above it when a narrow window lays rows out as cards.
  const labels = [...document.querySelectorAll("#commands thead th")].map((th) => th.textContent);
  const cells = Array.from({ length: 10 }, (_, i) => el("td", labels[i] ? { "data-label": labels[i] } : {}));
  cells[0].append(el("code", {}, name));
  if (command.like) cells[0].append(el("div", { class: "hint" }, `copy of ${command.like}`));
  cells[1].textContent = KIND_NAMES[command.kind] ?? command.kind;
  cells[2].append(textField(command, "name"));
  if ("route" in command) {
    const select = el("select", { "aria-label": "Route" });
    select.append(...state.data.routes.map((route) => el("option", { value: route }, route)));
    select.value = command.route;
    select.onchange = () => { command.route = select.value; changed(); };
    cells[3].append(select);
    cells[4].append(numbersField(command, "outputs", name));
  }
  if ("params" in command) cells[5].append(numbersField(command, "params", name));
  cells[6].append(numberField(command, "repeat", name, REPEAT_MAX));
  if ("delay_ms" in command) cells[7].append("delay ", numberField(command, "delay_ms", name), " ms ");
  if ("port" in command) cells[7].append("port ", numberField(command, "port", name, PORT_MAX), " ");
  const fixed = [command.device, details(command, ["kind", "name", "device", "like", "route", "outputs", "params", "repeat", "delay_ms", "port"])];
  cells[7].append(el("span", { class: "fixed", title: "From the base project; can't be changed here" },
    fixed.filter(Boolean).join("; ")));
  cells[9].append(button("Copy", () => copyCommand(name), "Make a copy to change for some buttons only"));
  if (command.like) {
    cells[9].append(button("Delete", () => deleteCommand(name), "Delete this copy (only when no button uses it)"));
  }
  row.append(...cells);
  return row;
}

function showCommandUses() {
  if (!state.data) return;
  for (const row of document.querySelectorAll("#commands tbody tr")) {
    const name = row.dataset.command;
    const cell = row.cells[8];
    const open = cell.querySelector("details")?.open ?? false;
    const buttons = usedBy(name); // one entry per button, however often it runs the command
    if (!buttons.length) {
      cell.textContent = "0";
      continue;
    }
    const list = el("ul", { class: "used-by" });
    for (const { id, pressed, kinds, page } of buttons) {
      const label = `${state.data.keys[pressed.key]} · ${kinds.join(" and ")}`;
      const item = el("li");
      if (page) {
        item.append(button(label, () => showOnKeypad(page, id), `Button ${id}: show it on ${page.title}`));
      } else {
        item.textContent = `${label}, on no page`;
      }
      list.append(item);
    }
    const details = el("details", { class: "uses" });
    details.open = open;
    details.ontoggle = () => {
      if (!details.open) return;
      for (const other of document.querySelectorAll("details.uses[open]")) if (other !== details) other.open = false;
    };
    details.append(el("summary", { title: "The buttons that run it" }, String(buttons.length)), list);
    cell.replaceChildren(details);
  }
  filterCommands(); // an edit can change whether a row matches
}

function textField(target, key) {
  const input = el("input", { type: "text", "aria-label": key });
  input.value = target[key];
  input.oninput = () => { target[key] = input.value; changed(); };
  return input;
}

function numbersField(command, key, name) {
  const input = el("input", { type: "text", "aria-label": key });
  input.value = (command[key] ?? []).join(" ");
  // A command's parameter count is fixed by its kind; only the values can change.
  const count = key === "params" ? (command.params ?? []).length : null;
  input.oninput = () => {
    const parts = input.value.trim().split(/[\s,]+/).filter(Boolean);
    const message = !parts.every((part) => /^\d+$/.test(part)) ? "Whole numbers, separated by spaces or commas"
      : count !== null && parts.length !== count ? `Needs exactly ${count} number${count === 1 ? "" : "s"}` : "";
    markField(input, message);
    if (message) {
      changed();
      return;
    }
    // An empty list clears the field only when the saved command has it; otherwise leave it unset.
    if (parts.length || key in (savedCommand(name) ?? {})) command[key] = parts.map(Number);
    else delete command[key];
    changed();
  };
  return input;
}

function numberField(command, key, name, max = null) {
  const input = el("input", { type: "number", min: "0", step: "1", "aria-label": key });
  if (max !== null) input.max = String(max);
  input.value = String(command[key] ?? 0);
  input.oninput = () => {
    const message = !/^\d+$/.test(input.value) ? "A whole number"
      : max !== null && Number(input.value) > max ? `0 to ${max}` : "";
    markField(input, message);
    if (message) {
      changed();
      return;
    }
    const value = Number(input.value);
    // Leave a 0 unset when the saved command has none, so saving it changes nothing.
    if (value === 0 && !(key in (savedCommand(name) ?? {}))) delete command[key];
    else command[key] = value;
    changed();
  };
  return input;
}

function copyCommand(name) {
  const copy = prompt(`Name for the copy of ${name}:`, `${name}-copy`);
  if (copy === null) return;
  if (!copy.trim() || copy in state.data.commands) {
    showError(`A command needs a new, unused name; "${copy}" is taken or empty.`);
    return;
  }
  const source = state.data.commands[name];
  // A copy starts from the base project's command (like) with this one's fields, so it
  // matches what is shown here.
  state.data.commands[copy.trim()] = { ...structuredClone(source), like: source.like ?? name };
  showCommands();
  changed();
}

function deleteCommand(name) {
  if (uses()[name]) {
    showError(`${name} is still used by a button; remove it from those buttons first.`);
    return;
  }
  delete state.data.commands[name];
  showCommands();
  changed();
}

// --- zones and links ---------------------------------------------------------------------

function showZones() {
  const rows = Object.entries(state.data.zones).map(([key, zone]) => {
    const row = el("tr");
    const preamp = el("select", { "aria-label": "Preamp" });
    preamp.append(...state.data.preamps.map((name) => el("option", { value: name }, name)));
    preamp.value = zone.preamp;
    preamp.onchange = () => { zone.preamp = preamp.value; changed(); };
    const loopback = el("input", { type: "checkbox", "aria-label": "IR loopback" });
    loopback.checked = zone.ir_loopback;
    loopback.onchange = () => { zone.ir_loopback = loopback.checked; changed(); };
    const cells = [el("td", {}, key), el("td"), el("td"), el("td")];
    cells[1].append(textField(zone, "name"));
    cells[2].append(preamp);
    cells[3].append(loopback);
    row.append(...cells);
    return row;
  });
  document.querySelector("#zone-table tbody").replaceChildren(...rows);
  showLinks();
}

function showLinks() {
  const zones = Object.keys(state.data.zones).map(Number);
  const items = state.data.links.map((link, i) => {
    const item = el("li");
    const pick = (index) => {
      const select = el("select", { "aria-label": `Zone ${index + 1}` });
      select.append(...zones.map((zone) => el("option", { value: String(zone) }, `Zone ${zone}`)));
      select.value = String(link.zones[index]);
      select.onchange = () => { link.zones[index] = Number(select.value); showLinks(); changed(); };
      return select;
    };
    const type = el("select", { "aria-label": "Link type" });
    type.append(...["dynamic", "static"].map((name) => el("option", { value: name }, name)));
    type.value = link.type;
    type.onchange = () => { link.type = type.value; changed(); };
    const zonePicks = [pick(0), pick(1)];
    item.append(zonePicks[0], " and ", zonePicks[1], " ", type, " ",
      button("✕", () => { state.data.links.splice(i, 1); showLinks(); changed(); }, "Unlink"));
    const message = linkProblem(link);
    if (message) {
      const note = el("span", { class: "field-error", id: `link-error-${i}` }, message);
      for (const select of zonePicks) {
        select.classList.add("invalid");
        select.setAttribute("aria-invalid", "true");
        select.setAttribute("aria-describedby", note.id);
      }
      item.append(note);
    }
    return item;
  });
  document.getElementById("link-list").replaceChildren(...(items.length ? items : [el("li", { class: "hint none" }, "No zones are linked.")]));
}

function addLink() {
  const zones = Object.keys(state.data.zones).map(Number);
  state.data.links.push({ zones: [zones[0], zones[1] ?? zones[0]], type: "dynamic" });
  showLinks();
  changed();
}

// --- icons -------------------------------------------------------------------------------

function iconImage(pixels) {
  // A PNG data URL of the pixels, for the keypad drawing and the list: black where lit,
  // transparent elsewhere so the LCD colour shows through.
  const canvas = Object.assign(document.createElement("canvas"), { width: pixels[0].length, height: pixels.length });
  const context = canvas.getContext("2d");
  context.fillStyle = "#000";
  pixels.forEach((row, y) => [...row].forEach((c, x) => { if (c === "#") context.fillRect(x, y, 1, 1); }));
  return canvas.toDataURL("image/png");
}

function iconLabel(icon) {
  return icon.keys.map((key) => state.data.keys[key] ?? `key ${key}`).join(", ") || "no source button";
}

function showIcons() {
  const ids = Object.keys(state.data.icons)
    .sort((a, b) => Math.min(...state.data.icons[a].keys) - Math.min(...state.data.icons[b].keys));
  if (!ids.includes(state.icon)) state.icon = ids.find((id) => state.data.icons[id].pixels) ?? null;
  document.getElementById("icon-list").replaceChildren(...ids.map((id) => {
    const icon = state.data.icons[id];
    const item = el("li", id === state.icon ? { class: "current" } : {});
    item.append(el("img", { src: icon.image, alt: "" }), el("span", {}, `Icon ${id}: ${iconLabel(icon)}`));
    if (icon.pixels) item.onclick = () => { state.icon = id; showIcons(); };
    else item.title = "Not a 31 x 9 PNG this editor can draw; edit the file instead.";
    return item;
  }));
  showIconGrid();
}

function showIconGrid() {
  const icon = state.icon && state.data.icons[state.icon];
  const grid = document.getElementById("icon-grid");
  document.getElementById("icon-title").textContent = icon ? `Icon ${state.icon}: ${iconLabel(icon)}` : "No icons";
  for (const id of ["icon-clear", "icon-invert", "icon-restore"]) document.getElementById(id).disabled = !icon;
  if (!icon) {
    grid.replaceChildren();
    return;
  }
  const cells = [];
  icon.pixels.forEach((row, y) => [...row].forEach((c, x) => {
    const cell = el("div", c === "#" ? { class: "lit" } : {});
    const paint = () => setPixel(icon, x, y, state.painting, cell);
    cell.onpointerdown = (event) => {
      event.preventDefault();
      cell.releasePointerCapture(event.pointerId); // touch captures the pointer; drags must reach other cells
      state.painting = icon.pixels[y][x] !== "#";
      paint();
    };
    cell.onpointerenter = () => { if (state.painting !== null) paint(); };
    cells.push(cell);
  }));
  grid.replaceChildren(...cells);
}

function setPixel(icon, x, y, lit, cell) {
  const row = icon.pixels[y];
  icon.pixels[y] = row.slice(0, x) + (lit ? "#" : ".") + row.slice(x + 1);
  cell.classList.toggle("lit", lit);
  iconChanged(icon);
}

function iconChanged(icon) {
  icon.image = iconImage(icon.pixels);
  const current = document.querySelector("#icon-list li.current img");
  if (current) current.src = icon.image;
  changed();
}

function redrawIcon(transform) {
  const icon = state.data.icons[state.icon];
  icon.pixels = icon.pixels.map(transform);
  iconChanged(icon);
  showIconGrid();
}

addEventListener("pointerup", () => { state.painting = null; });
document.getElementById("icon-clear").onclick = () => redrawIcon((row) => ".".repeat(row.length));
document.getElementById("icon-invert").onclick = () =>
  redrawIcon((row) => [...row].map((c) => (c === "#" ? "." : "#")).join(""));
document.getElementById("icon-restore").onclick = () => {
  const saved = JSON.parse(state.saved).icons[state.icon];
  redrawIcon((row, y) => saved.pixels[y]);
};

// --- tabs --------------------------------------------------------------------------------

for (const tab of document.querySelectorAll("nav [data-tab]")) {
  tab.onclick = () => {
    for (const other of document.querySelectorAll("nav [data-tab]")) {
      other.classList.toggle("current", other === tab);
      document.getElementById(other.dataset.tab).hidden = other !== tab;
    }
  };
}
document.getElementById("save").onclick = review;
document.getElementById("command-filter").oninput = filterCommands;
document.addEventListener("click", (event) => {
  for (const open of document.querySelectorAll("details.uses[open]")) {
    if (!open.contains(event.target)) open.open = false;
  }
});
document.getElementById("upload").onclick = openUpload;
document.getElementById("upload-confirm").onclick = startUpload;
document.getElementById("upload-cancel").onclick = () => document.getElementById("upload-dialog").close();
// Escape would close the dialog mid-upload and hide its progress.
document.getElementById("upload-dialog").oncancel = (event) => {
  if (document.getElementById("upload-cancel").disabled) event.preventDefault();
};
document.getElementById("review-cancel").onclick = () => document.getElementById("review").close();
document.getElementById("review-save").onclick = () => { document.getElementById("review").close(); save(state.reviewed); };
document.getElementById("undo").onclick = undo;
document.getElementById("redo").onclick = redo;

// Shortcuts: save, undo and redo anywhere; [ and ] step through the zone's pages on the
// Keypad tab, when no field has the focus.
function typing(target) {
  return target instanceof HTMLInputElement || target instanceof HTMLSelectElement || target instanceof HTMLTextAreaElement;
}

function stepPage(by) {
  const pages = state.data.pages.filter((page) => page.zone === state.zone);
  const i = pages.findIndex((page) => page.id === state.page);
  const next = pages[i + by];
  if (!next) return;
  state.page = next.id;
  state.button = null;
  showPages();
}

addEventListener("keydown", (event) => {
  if (!state.data || document.querySelector("dialog[open]")) return; // a dialog has its own keys
  const command = event.metaKey || event.ctrlKey;
  const key = event.key.toLowerCase();
  if (command && key === "s") {
    event.preventDefault();
    review();
  } else if (command && (key === "y" || (key === "z" && event.shiftKey))) {
    event.preventDefault();
    redo();
  } else if (command && key === "z") {
    event.preventDefault();
    undo();
  } else if (event.key === "/" && !command && !typing(event.target) && !document.getElementById("commands").hidden) {
    event.preventDefault();
    document.getElementById("command-filter").focus();
  } else if (!command && !event.altKey && !typing(event.target) && !document.getElementById("keypad").hidden
             && (event.key === "[" || event.key === "]")) {
    stepPage(event.key === "[" ? -1 : 1);
  }
});
document.getElementById("revert").onclick = revert;
document.getElementById("add-link").onclick = addLink;
addEventListener("beforeunload", (event) => {
  if (state.data && JSON.stringify(edits()) !== state.saved) event.preventDefault();
});
load();
