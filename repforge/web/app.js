"use strict";

const $ = id => document.getElementById(id);
let viewer;
let S = null;                 // last /api/state
let modelRev = -1, gcodeRev = -1, layerCount = 0;
const tempHistory = [];       // [t, tool, toolTarget, bed, bedTarget]

// ---------------------------------------------------------------- helpers
async function api(path, body, opts = {}) {
  const init = { method: body === undefined ? "GET" : "POST", headers: {} };
  if (body instanceof ArrayBuffer || typeof body === "string") {
    init.body = body;
    init.headers["Content-Type"] = "application/octet-stream";
  } else if (body !== undefined) {
    init.body = JSON.stringify(body);
    init.headers["Content-Type"] = "application/json";
  }
  const r = await fetch(path, init);
  if (opts.binary) {
    if (!r.ok) throw new Error("HTTP " + r.status);
    return r.arrayBuffer();
  }
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || ("HTTP " + r.status));
  return data;
}

let toastTimer;
function toast(msg, isError) {
  const t = $("toast");
  t.textContent = msg;
  t.className = "show" + (isError ? " error" : "");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.className = "", isError ? 6000 : 2600);
}

async function act(fn, okMsg) {
  try {
    const r = await fn();
    if (okMsg) toast(okMsg);
    refresh();
    return r;
  } catch (e) {
    toast(e.message, true);
  }
}

function fmtTime(sec) {
  if (sec == null) return "–";
  sec = Math.round(sec);
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60);
  return h ? `${h}h ${m}m` : (m ? `${m}m ${sec % 60}s` : `${sec}s`);
}

// ---------------------------------------------------------------- settings form
const SETTINGS = [
  ["Temperature", [
    ["extruder_temp", "Extruder", "°C", 1],
    ["bed_temp", "Build platform", "°C", 1, "bed"],
  ]],
  ["Layers", [
    ["layer_height", "Layer height", "mm", 0.05],
    ["first_layer_height", "First layer height", "mm", 0.05],
    ["perimeters", "Walls (perimeters)", "", 1],
    ["top_layers", "Top solid layers", "", 1],
    ["bottom_layers", "Bottom solid layers", "", 1],
  ]],
  ["Infill", [
    ["infill_density", "Infill density", "%", 5, "pct"],
    ["infill_angle", "Infill angle", "°", 15],
  ]],
  ["Support", [
    ["support_enabled", "Generate support", "", 0, "bool"],
    ["support_buildplate_only", "Support only from the build plate", "", 0, "bool"],
    ["support_angle", "Overhang angle", "°", 5],
    ["support_density", "Support density", "%", 5, "pct"],
    ["support_xy_gap", "Gap to model (sides)", "mm", 0.1],
    ["support_z_gap_layers", "Gap to model (layers)", "", 1],
    ["support_interface_layers", "Dense interface layers", "", 1],
    ["support_speed", "Support speed", "mm/s", 5],
  ]],
  ["Speed", [
    ["print_speed", "Infill speed", "mm/s", 5],
    ["perimeter_speed", "Wall speed", "mm/s", 5],
    ["outer_perimeter_speed", "Outer wall speed", "mm/s", 5],
    ["solid_speed", "Top/bottom speed", "mm/s", 5],
    ["first_layer_speed", "First layer speed", "mm/s", 1],
    ["travel_speed", "Travel speed", "mm/s", 10],
  ]],
  ["Adhesion", [
    ["skirt_loops", "Skirt loops", "", 1],
    ["skirt_distance", "Skirt distance", "mm", 0.5],
    ["brim_loops", "Brim loops", "", 1],
    ["prime_line", "Prime line before print", "", 0, "bool"],
    ["z_offset", "Z offset", "mm", 0.05],
  ]],
  ["Extrusion", [
    ["filament_diameter", "Filament diameter", "mm", 0.01],
    ["nozzle_diameter", "Nozzle diameter", "mm", 0.05],
    ["extrusion_width", "Line width", "mm", 0.01],
    ["first_layer_width", "First layer line width", "mm", 0.01],
    ["extrusion_multiplier", "Flow multiplier", "×", 0.01],
    ["retract_length", "Retraction length", "mm", 0.1],
    ["retract_speed", "Retraction speed", "mm/s", 1],
  ]],
  ["Cooling", [
    ["fan_enabled", "Part cooling fan", "", 0, "bool"],
    ["fan_layer", "Fan starts at layer", "", 1],
    ["min_layer_time", "Minimum layer time", "s", 1],
  ]],
];

function buildSettingsForm() {
  const f = $("settingsForm");
  f.innerHTML = "";
  for (const [group, items] of SETTINGS) {
    const fs = document.createElement("fieldset");
    fs.innerHTML = `<legend>${group}</legend>`;
    for (const [key, label, unit, step, kind] of items) {
      const row = document.createElement("label");
      row.className = "field-row";
      row.dataset.key = key;
      if (kind === "bed") row.dataset.bed = "1";
      const input = kind === "bool"
        ? `<input type="checkbox" name="${key}">`
        : `<input type="number" name="${key}" step="${step}" ${kind === "pct" ? 'min="0" max="100"' : 'min="0"'}>`;
      row.innerHTML = `<span>${label}${unit ? `<span class="unit">${unit}</span>` : ""}</span>${input}`;
      if (kind) row.querySelector("input").dataset.kind = kind;
      fs.appendChild(row);
    }
    f.appendChild(fs);
  }
  f.querySelector('[name="z_offset"]').min = "-2";
  let timer;
  f.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(saveSettings, 400); });
}

function fillSettingsForm(settings) {
  const f = $("settingsForm");
  for (const input of f.querySelectorAll("input")) {
    if (document.activeElement === input) continue;
    const v = settings[input.name];
    if (input.type === "checkbox") input.checked = !!v;
    else if (input.dataset.kind === "pct") input.value = Math.round(v * 100);
    else input.value = v;
  }
  for (const row of f.querySelectorAll("[data-bed]")) row.hidden = !S.machine_info.heated_bed;
  $("motion").value = S.motion;
  $("quickSupport").checked = !!settings.support_enabled;
}

function readSettingsForm() {
  const out = {};
  for (const input of $("settingsForm").querySelectorAll("input")) {
    if (input.type === "checkbox") out[input.name] = input.checked;
    else if (input.value !== "") out[input.name] = input.dataset.kind === "pct" ? Number(input.value) / 100 : Number(input.value);
  }
  return out;
}

async function saveSettings(extra) {
  const settings = Object.assign(readSettingsForm(), extra || {});
  try {
    const r = await api("/api/settings", { settings, motion: $("motion").value });
    S.settings = r.settings;
    if (extra) fillSettingsForm(S.settings);
  } catch (e) { toast(e.message, true); }
}

// ---------------------------------------------------------------- files
async function openFile(file) {
  if (!file) return;
  const name = file.name;
  const lower = name.toLowerCase();
  const buf = await file.arrayBuffer();
  if (lower.endsWith(".stl")) {
    toast("Loading " + name + "…");
    await act(() => api("/api/model?name=" + encodeURIComponent(name), buf));
    setMode("model");
    selectTab("model");
  } else if (/\.(gcode|gco|g)$/.test(lower)) {
    toast("Loading " + name + "…");
    await act(() => api("/api/gcode?name=" + encodeURIComponent(name), buf));
    setMode("paths");
  } else {
    toast("Please choose an .stl or .gcode file", true);
  }
}

// ---------------------------------------------------------------- view
function setMode(m) {
  viewer.setMode(m);
  $("viewModel").classList.toggle("active", m === "model");
  $("viewPaths").classList.toggle("active", m === "paths");
  $("layerCtl").hidden = m !== "paths" || !layerCount;
  $("legend").hidden = m !== "paths" || !layerCount;
}

function updateLayerLabel() {
  const i = Number($("layerSlider").value);
  const z = viewer.paths ? viewer.paths.layerZ[i] : 0;
  $("layerLabel").innerHTML = `Layer ${i + 1}<br>of ${layerCount}<br><small>${z ? z.toFixed(2) : 0} mm</small>`;
  viewer.setLayer(i, $("onlyLayer").checked);
}

async function loadModelMesh() {
  try {
    const buf = await api("/api/model.bin", undefined, { binary: true });
    viewer.setMesh(new Float32Array(buf));
  } catch { viewer.setMesh(null); }
}

async function loadPreview() {
  try {
    const buf = await api("/api/preview.bin", undefined, { binary: true });
    layerCount = viewer.setToolpaths(buf);
  } catch { layerCount = viewer.setToolpaths(null); }
  const sl = $("layerSlider");
  sl.max = Math.max(0, layerCount - 1);
  sl.value = sl.max;
  updateLayerLabel();
  const leg = $("legend");
  leg.innerHTML = "";
  if (viewer.paths) {
    for (const t of [...viewer.paths.present].sort()) {
      const c = PATH_COLORS[t].map(v => Math.round(v * 255)).join(",");
      leg.innerHTML += `<div><i style="background:rgb(${c})"></i>${PATH_NAMES[t]}</div>`;
    }
  }
  setMode(layerCount ? "paths" : "model");
}

// ---------------------------------------------------------------- state refresh
let refreshing = false;
let stopped = false;
async function refresh() {
  if (refreshing || stopped) return;
  refreshing = true;
  try {
    S = await api("/api/state");
    render();
    if (S.model_rev !== modelRev) { modelRev = S.model_rev; await loadModelMesh(); }
    if (S.gcode_rev !== gcodeRev) { gcodeRev = S.gcode_rev; await loadPreview(); }
  } catch (e) {
    $("connStatus").textContent = "App not running";
    $("connStatus").className = "chip";
  } finally {
    refreshing = false;
  }
}

let lastMachine = null, materialsBuilt = false;
function render() {
  // machine list
  const ms = $("machine");
  if (!ms.options.length) {
    for (const [k, name] of Object.entries(S.machines)) ms.add(new Option(name, k));
  }
  if (document.activeElement !== ms) ms.value = S.machine;
  if (lastMachine !== S.machine) {
    lastMachine = S.machine;
    const b = S.machine_info.bed_size;
    viewer.setBed(b[0], b[1], b[2]);
    fillSettingsForm(S.settings);
    $("bedHeatRow").hidden = !S.machine_info.heated_bed;
  }
  if (!materialsBuilt) {
    materialsBuilt = true;
    buildSettingsForm();
    fillSettingsForm(S.settings);
    const mb = $("materialBtns");
    for (const name of Object.keys(S.materials)) {
      const b = document.createElement("button");
      b.className = "ghost";
      b.textContent = name;
      b.onclick = () => {
        const preset = Object.assign({}, S.materials[name]);
        if (!S.machine_info.heated_bed) preset.bed_temp = 0;
        saveSettings(preset).then(() => toast(name + " settings applied"));
      };
      mb.appendChild(b);
    }
  }

  // connection
  const job = S.job, printing = job && ["queued", "printing", "paused", "finishing"].includes(job.state);
  const cs = $("connStatus");
  if (S.connected) {
    const fw = S.firmware ? ` · fw ${Math.floor(S.firmware / 100)}.${S.firmware % 100}` : "";
    cs.textContent = (printing ? "Printing" : "Connected") + fw;
    cs.className = "chip " + (printing ? "busy" : "ok");
  } else {
    cs.textContent = "Not connected";
    cs.className = "chip";
  }
  $("connectBtn").textContent = S.connected ? "Disconnect" : "Connect";
  $("port").disabled = S.connected;
  $("machine").disabled = printing;

  // temps
  const T = S.temps, heated = S.machine_info.heated_bed;
  const fmt = (v, t) => v == null ? "–" : `<b>${v}°</b>${t ? ` / ${t}°` : ""}`;
  let mini = "";
  let cards = "";
  if (S.connected) {
    mini += `<span>Extruder ${fmt(T.tool0, T.tool0_target)}</span>`;
    cards += `<div class="temp-card"><small>Extruder</small><br><b>${T.tool0 ?? "–"}°</b> <small>/ ${T.tool0_target ?? 0}°</small></div>`;
    if (S.machine_info.extruders > 1) {
      mini += `<span>Left ${fmt(T.tool1, T.tool1_target)}</span>`;
      cards += `<div class="temp-card"><small>Left extruder</small><br><b>${T.tool1 ?? "–"}°</b> <small>/ ${T.tool1_target ?? 0}°</small></div>`;
    }
    if (heated) {
      mini += `<span>Platform ${fmt(T.bed, T.bed_target)}</span>`;
      cards += `<div class="temp-card"><small>Platform</small><br><b>${T.bed ?? "–"}°</b> <small>/ ${T.bed_target ?? 0}°</small></div>`;
    }
    if (T.tool0 != null) {
      tempHistory.push([Date.now(), T.tool0, T.tool0_target, T.bed, T.bed_target]);
      while (tempHistory.length > 400) tempHistory.shift();
    }
  } else {
    cards = `<div class="temp-card"><small>Connect to the printer to see temperatures.</small></div>`;
  }
  const pos = S.position, ho = S.home_offsets;
  $("posRow").innerHTML = S.connected && pos
    ? `Position <b>X ${pos.x.toFixed(2)}</b><b>Y ${pos.y.toFixed(2)}</b><b>Z ${pos.z.toFixed(2)}</b>` +
      (ho ? `<br>Stored home offsets: X ${ho[0]} · Y ${ho[1]} · Z ${ho[2]} mm` : "")
    : "";
  if (document.activeElement !== $("invertExtruder")) $("invertExtruder").checked = !!S.invert_extruder;
  $("zOffsetVal").textContent = (S.settings.z_offset >= 0 ? "+" : "") + Number(S.settings.z_offset).toFixed(2);
  $("tempsMini").innerHTML = mini;
  $("tempCards").innerHTML = cards;
  drawTempChart();

  // model panel
  const m = S.model;
  $("modelPanel").hidden = !m;
  $("emptyMsg").hidden = !!(m || S.gcode);
  if (m) {
    $("modelName").textContent = m.name;
    $("modelSize").textContent = m.size.map(v => v.toFixed(1)).join(" × ");
    $("modelTris").textContent = m.triangles.toLocaleString();
    $("fitWarn").hidden = m.fits;
    const t = m.transform;
    for (const [id, k] of [["tScale", "scale"], ["tRotZ", "rot_z"], ["tX", "x"], ["tY", "y"]]) {
      if (document.activeElement !== $(id)) $(id).value = +t[k].toFixed(2);
    }
  }

  // gcode / summary
  const g = S.gcode;
  $("gcodePanel").hidden = !g;
  if (g) {
    $("gcodeName").textContent = g.name + (g.source === "file" ? " (imported)" : "");
    const s = g.summary || {};
    $("summary").innerHTML =
      `<div><span class="label">Est. print time</span><b>${fmtTime(s.est_seconds)}</b></div>` +
      `<div><span class="label">Layers</span><b>${s.layers ?? "–"}</b></div>` +
      (s.filament_mm != null ? `<div><span class="label">Filament</span><b>${(s.filament_mm / 1000).toFixed(2)} m</b></div>` +
        `<div><span class="label">Weight (approx.)</span><b>${s.filament_g} g</b></div>` : "");
    const warns = s.warnings || [];
    $("sumWarn").hidden = !warns.length;
    $("sumWarn").innerHTML = warns.map(w => "• " + w).join("<br>");
  }

  // slicing progress
  $("sliceBtn").disabled = !m || S.slicing || printing;
  $("sliceBtn").textContent = S.slicing ? "Slicing…" : "Slice";
  const sp = $("sliceProg");
  if (S.slicing) {
    sp.hidden = false;
    sp.querySelector("div").style.width = (S.slice_progress * 100).toFixed(0) + "%";
    sp.querySelector("span").textContent = S.slice_msg;
  } else {
    sp.hidden = true;
  }
  if (S.slice_error && S.slice_error !== render.lastSliceErr) toast("Slicing failed: " + S.slice_error, true);
  render.lastSliceErr = S.slice_error;

  $("saveGcode").disabled = !g;
  $("saveX3g").disabled = !g;

  // job
  const jp = $("jobProg");
  if (job) {
    const pct = job.total ? job.sent / job.total : 0;
    jp.querySelector("div").style.width = (pct * 100).toFixed(1) + "%";
    let label = `${job.state[0].toUpperCase() + job.state.slice(1)} · ${(pct * 100).toFixed(1)}%`;
    if (job.state === "printing" || job.state === "paused") {
      const remaining = pct > 0.02 ? job.elapsed / pct - job.elapsed : job.est_seconds;
      label += ` · ${fmtTime(job.elapsed)} elapsed · ~${fmtTime(Math.max(0, remaining))} left`;
    } else if (job.state === "done") {
      label = `Done in ${fmtTime(job.elapsed)}`;
    } else if (job.state === "error") {
      label = "Error: " + job.error;
    }
    jp.querySelector("span").textContent = label;
  } else {
    jp.querySelector("div").style.width = "0";
    jp.querySelector("span").textContent = S.connected ? "Ready" : "Idle";
  }
  $("printBtn").disabled = !S.connected || !g || printing || S.slicing;
  $("pauseBtn").hidden = !printing;
  $("pauseBtn").textContent = job && job.state === "paused" ? "Resume" : "Pause";
  $("cancelBtn").hidden = !printing;
  for (const b of document.querySelectorAll("#tab-control button")) b.disabled = !S.connected || printing;

  // log
  const log = $("log");
  const atBottom = log.scrollTop + log.clientHeight >= log.scrollHeight - 4;
  const text = S.log.join("\n");
  if (log.textContent !== text) {
    log.textContent = text;
    if (atBottom) log.scrollTop = log.scrollHeight;
  }
}

function drawTempChart() {
  const c = $("tempChart"), dpr = window.devicePixelRatio || 1;
  const w = c.clientWidth, h = c.clientHeight;
  if (!w) return;
  c.width = w * dpr; c.height = h * dpr;
  const g = c.getContext("2d");
  g.scale(dpr, dpr);
  g.clearRect(0, 0, w, h);
  if (tempHistory.length < 2) {
    g.fillStyle = "#5d6472"; g.font = "12px sans-serif";
    g.fillText("Temperature history appears here", 10, h / 2);
    return;
  }
  let max = 60;
  for (const r of tempHistory) for (const v of r.slice(1)) if (v != null) max = Math.max(max, v + 10);
  const t0 = tempHistory[0][0], t1 = tempHistory[tempHistory.length - 1][0] || t0 + 1;
  const X = t => 6 + (w - 12) * (t - t0) / Math.max(1, t1 - t0), Y = v => h - 6 - (h - 12) * v / max;
  g.strokeStyle = "#2a2e36"; g.lineWidth = 1;
  g.fillStyle = "#5d6472"; g.font = "10px sans-serif";
  for (let v = 50; v < max; v += 50) { g.beginPath(); g.moveTo(0, Y(v)); g.lineTo(w, Y(v)); g.stroke(); g.fillText(v + "°", 4, Y(v) - 2); }
  const line = (idx, color, dash) => {
    g.strokeStyle = color; g.setLineDash(dash ? [4, 4] : []); g.lineWidth = dash ? 1 : 2;
    g.beginPath();
    let started = false;
    for (const r of tempHistory) {
      if (r[idx] == null) continue;
      started ? g.lineTo(X(r[0]), Y(r[idx])) : g.moveTo(X(r[0]), Y(r[idx]));
      started = true;
    }
    g.stroke();
  };
  line(2, "#ff8a3d88", true); line(1, "#ff8a3d");
  if (S && S.machine_info.heated_bed) { line(4, "#4fa3ff88", true); line(3, "#4fa3ff"); }
  g.setLineDash([]);
}

function selectTab(name) {
  for (const b of document.querySelectorAll(".tabs button")) b.classList.toggle("active", b.dataset.tab === name);
  for (const s of document.querySelectorAll(".tab")) s.classList.toggle("active", s.id === "tab-" + name);
  if (name === "control") drawTempChart();
}

async function refreshPorts() {
  try {
    const ports = await api("/api/ports");
    const sel = $("port"), prev = sel.value || (S && S.last_port);
    sel.innerHTML = "";
    for (const p of ports) sel.add(new Option(`${p.device} — ${p.description}`, p.device));
    if (prev && ports.some(p => p.device === prev)) sel.value = prev;
    else if (ports.some(p => p.likely_printer)) sel.value = ports.find(p => p.likely_printer).device;
  } catch (e) { toast(e.message, true); }
}

// ---------------------------------------------------------------- wire up
function setTransform(patch) {
  return act(() => api("/api/transform", patch));
}

window.addEventListener("DOMContentLoaded", async () => {
  try {
    viewer = new Viewer($("gl"));
  } catch (e) {
    // keep the app usable without WebGL; only the 3D view is lost
    const noop = () => 0;
    viewer = { mode: "model", paths: null, setBed: noop, setMesh: noop, setToolpaths: noop, setMode(m) { this.mode = m; }, setLayer: noop };
    toast("3D view unavailable: " + e.message, true);
  }
  for (const b of document.querySelectorAll(".tabs button")) b.onclick = () => selectTab(b.dataset.tab);

  $("openBtn").onclick = () => $("fileInput").click();
  $("fileInput").onchange = e => { openFile(e.target.files[0]); e.target.value = ""; };
  const vp = $("viewport");
  vp.addEventListener("dragover", e => { e.preventDefault(); vp.classList.add("dragover"); });
  vp.addEventListener("dragleave", () => vp.classList.remove("dragover"));
  vp.addEventListener("drop", e => { e.preventDefault(); vp.classList.remove("dragover"); openFile(e.dataTransfer.files[0]); });
  document.addEventListener("dragover", e => e.preventDefault());
  document.addEventListener("drop", e => e.preventDefault());

  $("viewModel").onclick = () => setMode("model");
  $("viewPaths").onclick = () => { if (layerCount) setMode("paths"); else toast("Slice the model first"); };
  $("layerSlider").oninput = updateLayerLabel;
  $("onlyLayer").onchange = updateLayerLabel;
  window.addEventListener("keydown", e => {
    if (viewer.mode !== "paths" || ["INPUT", "SELECT"].includes(document.activeElement.tagName)) return;
    const sl = $("layerSlider");
    if (e.key === "ArrowUp") { sl.value = Math.min(+sl.max, +sl.value + 1); updateLayerLabel(); }
    if (e.key === "ArrowDown") { sl.value = Math.max(0, +sl.value - 1); updateLayerLabel(); }
  });

  // transform controls
  $("tScale").onchange = e => setTransform({ scale: +e.target.value });
  $("tRotZ").onchange = e => setTransform({ rot_z: +e.target.value });
  $("tX").onchange = e => setTransform({ x: +e.target.value });
  $("tY").onchange = e => setTransform({ y: +e.target.value });
  for (const b of document.querySelectorAll("[data-rot]")) {
    b.onclick = () => {
      const k = "rot_" + b.dataset.rot;
      setTransform({ [k]: ((S.model.transform[k] || 0) + 90) % 360 });
    };
  }
  $("resetTransform").onclick = () => setTransform({ scale: 100, rot_x: 0, rot_y: 0, rot_z: 0, x: 0, y: 0 });

  // settings
  for (const b of document.querySelectorAll("[data-quality]")) {
    b.onclick = () => {
      const h = +b.dataset.quality;
      saveSettings({ layer_height: h, first_layer_height: Math.max(0.3, h) }).then(() => toast(`Layer height ${h} mm`));
    };
  }
  $("motion").onchange = () => saveSettings();
  $("quickSupport").onchange = e => saveSettings({ support_enabled: e.target.checked })
    .then(() => toast(e.target.checked ? "Supports on - slice again to apply" : "Supports off"));

  // connection
  $("refreshPorts").onclick = refreshPorts;
  $("machine").onchange = e => act(() => api("/api/machine", { machine: e.target.value }), "Printer type changed");
  $("connectBtn").onclick = async () => {
    if (S && S.connected) return act(() => api("/api/disconnect", {}));
    $("connectBtn").disabled = true;
    $("connStatus").textContent = "Connecting…";
    await act(() => api("/api/connect", { port: $("port").value }), "Connected to printer");
    $("connectBtn").disabled = false;
  };
  $("quitBtn").onclick = async () => {
    const job = S && S.job;
    const printing = job && ["queued", "printing", "paused", "finishing"].includes(job.state);
    const msg = printing ? "A print is running. Quitting will CANCEL it. Quit RepForge anyway?" : "Quit RepForge?";
    if (!confirm(msg)) return;
    try { await api("/api/quit", {}); } catch (e) { /* server is going away */ }
    stopped = true;
    $("quitOverlay").hidden = false;
  };
  $("estop").onclick = () => act(() => api("/api/estop", {}), "Stop sent - heaters and motors off");

  // slicing / files
  $("sliceBtn").onclick = () => act(() => api("/api/slice", {}));
  $("saveGcode").onclick = () => location.href = "/api/download/gcode";
  $("saveX3g").onclick = () => location.href = "/api/download/x3g";

  // printing
  $("printBtn").onclick = () => {
    const m = S.model;
    if (m && !m.fits && S.gcode && S.gcode.source === "sliced" && !confirm("The model does not fit on the build plate. Print anyway?")) return;
    act(() => api("/api/print", {}), "Print started");
  };
  $("pauseBtn").onclick = () => act(() => api(S.job && S.job.state === "paused" ? "/api/resume" : "/api/pause", {}));
  $("cancelBtn").onclick = () => { if (confirm("Cancel this print? Heaters will be turned off.")) act(() => api("/api/cancel", {}), "Cancelling…"); };

  // manual control
  for (const b of document.querySelectorAll("[data-jog]")) {
    b.onclick = () => act(() => api("/api/jog", { axis: b.dataset.jog, distance: +b.dataset.dir * +$("jogStep").value }));
  }
  $("homeBtn").onclick = () => act(() => api("/api/home", {}), "Homing");
  const hotEnough = () => (S.temps.tool0 || 0) >= 170 || confirm("The extruder is below 170°C. Extruding cold can strip the filament. Continue?");
  $("extrudeBtn").onclick = () => hotEnough() && act(() => api("/api/jog", { axis: "a", distance: 10 }));
  $("retractBtn").onclick = () => hotEnough() && act(() => api("/api/jog", { axis: "a", distance: -10 }));
  $("invertExtruder").onchange = e => act(() => api("/api/settings", { invert_extruder: e.target.checked }),
    "Extruder direction " + (e.target.checked ? "reversed" : "normal"));
  let atPaper = false;
  const goPaper = () => act(() => api("/api/zcheck", {}).then(r => { atPaper = true; return r; }));
  $("zPaper").onclick = () => { toast("Homing, then moving to paper height…"); goPaper(); };
  const nudgeZ = d => {
    const z = Math.round((Number(S.settings.z_offset) + d) * 100) / 100;
    saveSettings({ z_offset: z }).then(() => { if (atPaper) goPaper(); });
  };
  $("zCloser").onclick = () => nudgeZ(-0.05);
  $("zFurther").onclick = () => nudgeZ(0.05);
  $("motorsOff").onclick = () => act(() => api("/api/motors_off", {}), "Motors released");
  $("heatTool").onclick = () => act(() => api("/api/temp", { target: 0, value: +$("setTool").value }));
  $("coolTool").onclick = () => act(() => api("/api/temp", { target: 0, value: 0 }));
  $("heatBed").onclick = () => act(() => api("/api/temp", { target: "bed", value: +$("setBed").value }));
  $("coolBed").onclick = () => act(() => api("/api/temp", { target: "bed", value: 0 }));
  $("consoleForm").onsubmit = e => {
    e.preventDefault();
    const v = $("consoleInput").value.trim();
    if (!v) return;
    act(() => api("/api/console", { gcode: v }));
    $("consoleInput").value = "";
  };

  await refresh();
  await refreshPorts();
  setInterval(refresh, 1000);
});
