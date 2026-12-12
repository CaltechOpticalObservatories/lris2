// Slitmask design page: the server generates a mask, this draws it, lets slit widths be
// edited, and downloads it as the JSON file the desktop slitmask GUI opens.
"use strict";

const SVG_NS = "http://www.w3.org/2000/svg";
const STORAGE_KEY = "lris2-slitmask-web";
const MIN_DRAWN_SLIT_MM = 0.8;  // real slits are ~0.5 mm, too thin to see at this scale
const FORM_FIELDS = ["name", "starlist", "center", "slit-width", "rows", "grism"];
const SPECTRAL_LABEL_SPACE = 22;  // CCD mm to the right of the CCD for star names

const $ = (id) => document.getElementById(id);
let config = null;
// {name, rows (preset id), center: {ra, dec}, pa, entries}; entries are the saved file's list
let mask = null;
let selectedBar = null;
let sky = { key: null, url: null };

function showMessage(text, kind = "error") {
  const box = $("message");
  box.textContent = text;
  box.className = kind;
  box.hidden = false;
}

function clearMessage() {
  $("message").hidden = true;
}

async function post(path, body) {
  const response = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!response.ok) {
    let reason = `${response.status} ${response.statusText}`;
    try {
      reason = (await response.json()).error || reason;
    } catch (_) { /* not JSON; keep the status */ }
    throw new Error(reason);
  }
  return response;
}

function svgElement(tag, attributes) {
  const element = document.createElementNS(SVG_NS, tag);
  for (const [name, value] of Object.entries(attributes)) element.setAttribute(name, value);
  return element;
}

function svgText(className, x, y, text, size) {
  const element = svgElement("text", { class: className, x, y, "font-size": size });
  element.textContent = text;
  return element;
}

function cell(row, text) {
  const td = document.createElement("td");
  td.textContent = text;
  row.append(td);
  return td;
}

// One slit per bar: a long slit repeats its star on each bar, the first entry stands
function slitsOf(entries) {
  const byBar = new Map();
  for (const entry of entries) {
    if (entry.bar_id === undefined || byBar.has(entry.bar_id)) continue;
    byBar.set(entry.bar_id, entry);
  }
  return [...byBar.values()].sort((a, b) => a.bar_id - b.bar_id);
}

function targetsOf(entries) {
  const byName = new Map();
  for (const entry of entries) if (!byName.has(entry.name)) byName.set(entry.name, entry);
  return [...byName.values()];
}

function presetBars(id) {
  const preset = config.presets.find((p) => p.id === id) || config.presets[0];
  return preset.bars ?? [...Array(config.rows).keys()];
}

function slitOnBar(bar) {
  return mask ? slitsOf(mask.entries).find((slit) => slit.bar_id === bar) : undefined;
}

function drawMask() {
  const svg = $("mask-svg");
  svg.replaceChildren();
  const bars = presetBars(mask ? mask.rows : $("rows").value);
  const rowHeight = config.csu_height / config.rows;
  const sceneWidth = config.csu_width * 1.8;
  const height = Math.max(bars.length, 1) * rowHeight;
  svg.setAttribute("viewBox", `${-sceneWidth / 2} 0 ${sceneWidth} ${height}`);
  svg.setAttribute("preserveAspectRatio", "xMidYMin meet");
  const slits = new Map(mask ? slitsOf(mask.entries).map((slit) => [slit.bar_id, slit]) : []);
  const fontSize = rowHeight * 0.7;
  bars.forEach((bar, index) => {
    const y = index * rowHeight;
    const row = svgElement("g", { class: "row", "data-bar": bar });
    row.append(svgElement("rect", { class: "bar", x: -sceneWidth / 2, y, width: sceneWidth, height: rowHeight }));
    row.append(svgText("row-number", -sceneWidth / 2 + 2, y + rowHeight * 0.75, String(bar + 1), fontSize));
    const slit = slits.get(bar);
    if (slit) {
      const width = Math.max(Number(slit.slit_width) * config.plate_scale, MIN_DRAWN_SLIT_MM);
      const x = Number(slit.x_mm);
      row.append(svgElement("rect", { class: "slit", x: x - width / 2, y: y + rowHeight * 0.1, width, height: rowHeight * 0.8 }));
      row.append(svgText("label", x + width / 2 + 1.5, y + rowHeight * 0.75, slit.name, fontSize));
    }
    row.addEventListener("click", () => select(bar));
    svg.append(row);
  });
  svg.append(svgElement("rect", { class: "field", x: -config.csu_width / 2, y: 0, width: config.csu_width, height }));
}

// An approximate display colour for a wavelength, so each spectrum runs blue to red
function wavelengthColor(nm) {
  const stops = [[380, [130, 0, 200]], [440, [40, 60, 255]], [490, [0, 200, 255]], [530, [60, 220, 60]],
                 [580, [255, 230, 0]], [620, [255, 120, 0]], [700, [230, 20, 20]], [1000, [110, 0, 0]]];
  if (nm <= stops[0][0]) return `rgb(${stops[0][1]})`;
  for (let i = 1; i < stops.length; i++) {
    const [high, highColor] = stops[i];
    if (nm > high) continue;
    const [low, lowColor] = stops[i - 1];
    const t = (nm - low) / (high - low);
    return `rgb(${lowColor.map((c, k) => Math.round(c + t * (highColor[k] - c)))})`;
  }
  return `rgb(${stops[stops.length - 1][1]})`;
}

function selectedGrism() {
  return config.grisms.find((g) => g.id === $("grism").value) || config.grisms[0];
}

// The spectra on the CCD, as the desktop GUI's spectral view: each slit's spectrum is centred
// on the slit, demagnified from the CSU. The CCD clips them, as the detector does; a clipped
// spectrum is outlined in red
function drawSpectral() {
  const svg = $("spectral-svg");
  svg.replaceChildren();
  const grism = selectedGrism();
  const bars = presetBars(mask ? mask.rows : $("rows").value);
  const rowHeight = config.ccd_height / Math.max(bars.length, 1);
  const fontSize = Math.min(rowHeight * 0.7, 2.5);
  const margin = 2;
  svg.setAttribute("viewBox", `${-margin} ${-margin} ${config.ccd_width + SPECTRAL_LABEL_SPACE + margin} ${config.ccd_height + 2 * margin}`);
  svg.setAttribute("preserveAspectRatio", "xMidYMin meet");

  const gradient = svgElement("linearGradient", { id: "spectrum-gradient" });
  const [low, high] = grism.passband;
  for (let step = 0; step <= 10; step++) {
    gradient.append(svgElement("stop", { offset: step / 10, "stop-color": wavelengthColor(low + (high - low) * step / 10) }));
  }
  const clip = svgElement("clipPath", { id: "ccd-clip" });
  clip.append(svgElement("rect", { x: 0, y: 0, width: config.ccd_width, height: config.ccd_height }));
  const defs = svgElement("defs", {});
  defs.append(gradient, clip);
  svg.append(defs);

  const slits = new Map(mask ? slitsOf(mask.entries).map((slit) => [slit.bar_id, slit]) : []);
  // A long slit spans several drawn rows: name it once, in the middle of its rows
  const labelAt = new Map();
  for (let start = 0; start < bars.length;) {
    const name = slits.get(bars[start])?.name;
    let end = start;
    while (name !== undefined && end + 1 < bars.length && slits.get(bars[end + 1])?.name === name) end++;
    if (name !== undefined) labelAt.set(start, { name, y: (start + end + 1) / 2 * rowHeight });
    start = end + 1;
  }

  const clipped = new Set();  // star names, so a long slit counts once
  bars.forEach((bar, index) => {
    const y = index * rowHeight;
    const row = svgElement("g", { class: "row", "data-bar": bar });
    row.append(svgElement("rect", { class: "row-hit", x: -margin, y, width: config.ccd_width + SPECTRAL_LABEL_SPACE + margin, height: rowHeight }));
    const slit = slits.get(bar);
    if (slit) {
      const center = config.ccd_width / 2 + Number(slit.x_mm) / config.magnification;
      const left = center - grism.length / 2;
      const offCcd = left < 0 || left + grism.length > config.ccd_width;
      if (offCcd) clipped.add(slit.name);
      const top = y + rowHeight * 0.15;
      const height = rowHeight * 0.7;
      const onCcd = svgElement("g", { "clip-path": "url(#ccd-clip)" });
      onCcd.append(svgElement("rect", { class: "spectrum", x: left, y: top, width: grism.length, height }));
      onCcd.append(svgElement("line", { class: "slit-mark", x1: center, x2: center, y1: y, y2: y + rowHeight }));
      row.append(onCcd);
      if (offCcd) {
        const visibleLeft = Math.max(left, 0);
        const visibleRight = Math.min(left + grism.length, config.ccd_width);
        row.append(svgElement("rect", { class: "clipped", x: visibleLeft, y: top, width: Math.max(visibleRight - visibleLeft, 0), height }));
      }
    }
    const label = labelAt.get(index);
    if (label) row.append(svgText("label", config.ccd_width + 1, label.y + fontSize * 0.35, label.name, fontSize));
    row.addEventListener("click", () => select(bar));
    svg.append(row);
  });
  svg.append(svgElement("rect", { class: "ccd", x: 0, y: 0, width: config.ccd_width, height: config.ccd_height }));

  $("spectral-summary").textContent = `${low}–${high} nm · ${grism.length.toFixed(1)} mm on the CCD` +
    (mask ? ` · ${clipped.size ? `${clipped.size} of ${targetsOf(slitsOf(mask.entries)).length} slits run off the CCD` : "every spectrum fits"}` : "");
}

function drawSlitTable() {
  const body = $("slit-table").tBodies[0];
  body.replaceChildren();
  if (!mask) return;
  for (const slit of slitsOf(mask.entries)) {
    const row = document.createElement("tr");
    row.dataset.bar = slit.bar_id;
    cell(row, slit.bar_id + 1);
    cell(row, Number(slit.x_mm).toFixed(1));
    const input = document.createElement("input");
    input.type = "number";
    input.min = "0.01";
    input.step = "any";  // any width over 0, not only 0.01 + a multiple of 0.1
    input.value = slit.slit_width;
    input.addEventListener("change", () => setWidth(slit.bar_id, input));
    cell(row, "").append(input);
    row.addEventListener("click", () => select(slit.bar_id));
    body.append(row);
  }
}

function drawTargetTable() {
  const body = $("target-table").tBodies[0];
  body.replaceChildren();
  if (!mask) return;
  for (const target of targetsOf(mask.entries)) {
    const row = document.createElement("tr");
    row.dataset.name = target.name;
    const distance = Number(target["center distance"]);
    for (const value of [target.name, target.priority, target.vmag, target.ra, target.dec,
                         Number.isFinite(distance) ? distance.toFixed(2) : ""]) cell(row, value);
    row.addEventListener("click", () => {
      const slit = slitsOf(mask.entries).find((s) => s.name === target.name);
      if (slit) select(slit.bar_id);
    });
    body.append(row);
  }
}

function render() {
  $("mask-title").textContent = mask ? mask.name : "No mask";
  $("download").disabled = !mask;
  $("mask-info").textContent = mask
    ? `Center ${mask.center.ra} ${mask.center.dec} · PA ${mask.pa}° · ${slitsOf(mask.entries).length} slits`
    : "Run mask generation, or open a saved mask.";
  drawMask();
  drawSpectral();
  drawSlitTable();
  drawTargetTable();
  highlight();
}

// Select a bar in all three views, as the desktop GUI's views follow each other
function select(bar) {
  selectedBar = bar;
  highlight();
}

function highlight() {
  const name = slitOnBar(selectedBar)?.name;
  for (const row of document.querySelectorAll("#mask-svg .row, #spectral-svg .row")) {
    row.classList.toggle("selected", Number(row.dataset.bar) === selectedBar);
  }
  for (const row of $("slit-table").tBodies[0].rows) {
    const on = Number(row.dataset.bar) === selectedBar;
    row.classList.toggle("selected", on);
    if (on) row.scrollIntoView({ block: "nearest" });
  }
  for (const row of $("target-table").tBodies[0].rows) {
    const on = row.dataset.name === name;
    row.classList.toggle("selected", on);
    if (on) row.scrollIntoView({ block: "nearest" });
  }
}

function setWidth(bar, input) {
  const width = Number(input.value);
  if (!(Number.isFinite(width) && width > 0)) {
    input.classList.add("invalid");
    showMessage(`Row ${bar + 1}: the slit width must be a number more than 0 arcsec`);
    return;
  }
  input.classList.remove("invalid");
  clearMessage();
  for (const entry of mask.entries) if (entry.bar_id === bar) entry.slit_width = String(width);
  save();
  drawMask();
  highlight();
}

function readForm() {
  return Object.fromEntries([
    ...FORM_FIELDS.map((id) => [id, $(id).value]),
    ["use-priority", $("use-priority").checked],
  ]);
}

function save() {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify({ form: readForm(), mask }));
  } catch (_) { /* storage full or disabled: the page still works, it just won't remember */ }
}

function restore() {
  let saved;
  try {
    saved = JSON.parse(localStorage.getItem(STORAGE_KEY) || "null");
  } catch (_) {
    return;
  }
  if (!saved) return;
  for (const id of FORM_FIELDS) if (saved.form?.[id] !== undefined) $(id).value = saved.form[id];
  if (!config.presets.some((p) => p.id === $("rows").value)) $("rows").value = config.presets[0].id;
  if (!config.grisms.some((g) => g.id === $("grism").value)) $("grism").value = config.grisms[0].id;
  $("use-priority").checked = Boolean(saved.form?.["use-priority"]);
  if (saved.mask && Array.isArray(saved.mask.entries)) mask = saved.mask;
}

function newMask(next) {
  mask = next;
  selectedBar = null;
  showSky();
  render();
  save();
}

async function runMaskGeneration(event) {
  event.preventDefault();
  clearMessage();
  $("run").disabled = true;
  try {
    const response = await post("/api/mask", {
      name: $("name").value,
      starlist: $("starlist").value,
      center: $("center").value,
      use_center_of_priority: $("use-priority").checked,
      slit_width: $("slit-width").value,
      rows: $("rows").value,
    });
    const data = await response.json();
    newMask({ name: data.name, rows: data.rows, center: data.center, pa: data.pa, entries: data.mask });
    if (data.unread_lines) {
      showMessage(`${data.unread_lines} starlist line(s) couldn't be read and were left out`, "notice");
    }
  } catch (error) {
    showMessage(error.message);
  } finally {
    $("run").disabled = false;
  }
}

async function openMask(input) {
  const file = input.files[0];
  input.value = "";
  if (!file) return;
  clearMessage();
  try {
    const entries = JSON.parse(await file.text());
    if (!Array.isArray(entries) || !entries.length) throw new Error("expected a list of slits");
    const center = await (await post("/api/center", { mask: entries })).json();
    // An opened mask shows every row, so no slit is hidden by the rows chosen for generation
    newMask({ name: file.name.replace(/\.json$/i, ""), rows: "all", center, pa: 0, entries });
  } catch (error) {
    showMessage(`Couldn't open ${file.name}: ${error.message}`);
  }
}

function downloadMask() {
  const blob = new Blob([JSON.stringify(mask.entries, null, 4)], { type: "application/json" });
  const link = document.createElement("a");
  link.href = URL.createObjectURL(blob);
  link.download = `${mask.name.replace(/[^\w.-]+/g, "_") || "untitled"}.json`;
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}

async function showSky() {
  if ($("sky-view").hidden) return;  // fetched when the tab is opened
  const message = $("sky-message");
  const image = $("sky-image");
  if (!mask) {
    image.hidden = true;
    message.textContent = "Run mask generation to see the sky.";
    message.hidden = false;
    return;
  }
  const key = `${mask.center.ra} ${mask.center.dec}`;
  if (sky.key === key) return;
  sky.key = key;
  image.hidden = true;
  message.textContent = "Fetching the DSS image…";
  message.hidden = false;
  try {
    const blob = await (await post("/api/skyview", mask.center)).blob();
    if (sky.key !== key) return;  // the mask changed while this was fetching
    if (sky.url) URL.revokeObjectURL(sky.url);
    sky.url = URL.createObjectURL(blob);
    image.src = sky.url;
    image.hidden = false;
    message.hidden = true;
  } catch (error) {
    if (sky.key !== key) return;
    sky.key = null;  // try again next time the tab is opened
    message.textContent = error.message;
  }
}

function showTab(name) {
  for (const tab of document.querySelectorAll(".tab")) tab.classList.toggle("selected", tab.dataset.tab === name);
  for (const body of document.querySelectorAll(".tab-body")) body.hidden = body.id !== name;
  showSky();
}

async function start() {
  config = await (await fetch("/api/config")).json();
  for (const preset of config.presets) $("rows").append(new Option(preset.label, preset.id));
  for (const grism of config.grisms) $("grism").append(new Option(grism.label, grism.id));
  $("slit-width").value = config.default_slit_width;
  restore();

  $("mask-form").addEventListener("submit", runMaskGeneration);
  $("mask-form").addEventListener("change", save);
  $("rows").addEventListener("change", () => { if (!mask) { drawMask(); drawSpectral(); } });
  $("grism").addEventListener("change", () => { drawSpectral(); highlight(); save(); });
  $("starlist-file").addEventListener("change", async (event) => {
    const file = event.target.files[0];
    event.target.value = "";
    if (file) {
      $("starlist").value = await file.text();
      save();
    }
  });
  $("open-mask").addEventListener("change", (event) => openMask(event.target));
  $("download").addEventListener("click", downloadMask);
  for (const tab of document.querySelectorAll(".tab")) tab.addEventListener("click", () => showTab(tab.dataset.tab));
  render();
}

start().catch((error) => showMessage(`The page couldn't start: ${error.message}`));
