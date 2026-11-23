const $ = (s) => document.querySelector(s);
const esc = (t) => String(t ?? "").replace(/[<&>"]/g, (c) => ({ "<": "&lt;", "&": "&amp;", ">": "&gt;", '"': "&quot;" }[c]));

// Elements the page rewrites: held once, never looked up again after a parent's text is replaced.
const DRAW = $("#draw"), DRAW_LABEL = $("#drawlabel"), COST = $("#cost");

const SHADING = { 1: "1 · flat", 2: "2 · shaded", 3: "3 · rich" };
const FACINGS = ["front", "back", "left", "right", "top", "angled", "auto"];
const state = { ribbon: "spritelab", mode: "sprite", costs: {}, sprites: [], units: [], anchor: null, maxPrompt: 500,
                presets: [], preset: null, transient: null, transport: "", sync: null, lastSync: "",
                reference: null, open: null, busy: false, poll: 0 };

// A worked example for the unit tab, so the shape of it is visible before anything is typed.
const SEED = {
  unit: "Soldier",
  prompt: "A rank-and-file imperial foot soldier of a grim medieval legion. Weathered iron helmet with a "
        + "nasal guard, mail hauberk over a faded crimson tabard, round wooden shield strapped to the left "
        + "arm, short arming sword in the right hand. Stocky, grounded stance, feet planted. Muted "
        + "steel-grey and oxblood palette, no heroic ornament — a disciplined common trooper who has "
        + "marched a long way.",
  notes: "muted earthy palette, thick dark outline, flat shading, grim low-fantasy, readable at small size",
  states: [
    { name: "front_idle", direction: "front", line: "Standing at the ready, facing the viewer, shield up, sword lowered." },
    { name: "front_attack", direction: "front", line: "Facing the viewer, lunging forward mid-thrust, sword arm extended, shield swung wide." },
    { name: "back_idle", direction: "back", line: "Seen from directly behind, back view, shield and cloak visible from the rear, sword lowered." },
    { name: "back_attack", direction: "back", line: "Seen from directly behind, back view, lunging away from the viewer mid-thrust, sword arm extended." },
  ],
};

const ago = (iso) => {
  const then = Date.parse((iso || "").replace(" ", "T"));
  if (Number.isNaN(then)) return "";
  const s = Math.max(0, (Date.now() - then) / 1000);
  if (s < 90) return "just now";
  if (s < 5400) return `${Math.round(s / 60)} min ago`;
  if (s < 172800) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} d ago`;
};

const slug = (t) => (String(t || "sprite").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "") || "sprite").slice(0, 40);

async function ask(path, options) {
  const response = await fetch(path, options);
  const body = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(body.error || `${path} answered ${response.status}`);
  return body;
}

const post = (path, body) => ask(path, {
  method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}),
});

function say(text, kind) {
  const el = $("#says");
  el.textContent = text || "";
  el.className = "says" + (kind ? ` ${kind}` : "");
  const home = state.ribbon === "view" ? $("#view") : $("#create");
  if (el.parentElement !== home) home.append(el);            // the one status line follows the open ribbon
}

// ---------------------------------------------------------------- ribbons

function showRibbon(name) {
  state.ribbon = name;
  document.querySelectorAll(".ribbon").forEach((b) => {
    const on = b.dataset.ribbon === name;
    b.classList.toggle("on", on);
    b.setAttribute("aria-pressed", String(on));
  });
  $("#create").hidden = name !== "spritelab";
  $("#view").hidden = name !== "view";
  if ($("#studio")) $("#studio").hidden = name !== "studio";
  window.dispatchEvent(new CustomEvent("ribbon", { detail: name }));   // the 3D ribbon (studio.js) listens
  if (name === "spritelab") {
    if (state.mode === "preset") { paintPresetPick(); state.preset = currentPreset(); }
    paintComposer();
  }
}

// ---------------------------------------------------------------- settings the shapes share
const colours = () => (+$("#colours").value || null);
const outline = () => (+$("#outline").value < 0 ? null : +$("#outline").value);

function shared() {
  const out = {
    height: +$("#height").value,
    detail: +$("#detail").value,
    max_colours: colours(),
    outline_thickness: outline(),
    style_notes: $("#notes").value,
  };
  return out;
}

function formSettings(mode) {
  if (mode === "sprite") {
    return { ...shared(), direction: $("#direction").value, isometric: $("#isometric").checked,
             quality: $("#quality").value };
  }
  if (mode === "micro") {
    return { size: +$("#size").value, detail: $("#microdetail").value, style_notes: $("#notes").value,
             quality: $("#quality").value };
  }
  if (mode === "pack") return { grid: $("#grid").value, variance: $("#variance").value, quality: $("#quality").value };
  return shared();
}

function oneRequest(mode, settings, prompt) {
  const matched = mode === "sprite" ? (refId() || (state.reference ? state.reference.spritelab_id : "")) : "";
  return { mode, prompt, ...settings, style_reference_id: matched };
}

// ---------------------------------------------------------------- the unit builder
function stateRows() {
  return [...document.querySelectorAll("#staterows .staterow")].map((row) => ({
    name: row.querySelector(".sname").value,
    line: row.querySelector(".sline").value,
    direction: row.querySelector(".sdir").value,
    source: row.querySelector(".ssource").options.length ? row.querySelector(".ssource").value : (row.dataset.seedSource || ""),
  })).filter((s) => s.name.trim());
}

// every row's "from" list holds the other rows' names; the row remembers its choice across repaints
function paintSources() {
  const rows = [...document.querySelectorAll("#staterows .staterow")];
  const names = rows.map((r) => r.querySelector(".sname").value.trim()).filter(Boolean);
  const facings = ["S", "N", "SW", "NW", "SE", "NE", "E", "W"];
  const facingLabel = { S: "front", N: "back", SW: "front, toward the left", NW: "back, toward the left",
                        SE: "front, toward the right", NE: "back, toward the right", E: "right side", W: "left side" };
  rows.forEach((row) => {
    const sel = row.querySelector(".ssource");
    const me = row.querySelector(".sname").value.trim();
    const want = sel.options.length ? sel.value : (row.dataset.seedSource || "");   // keep what is chosen; else the seed
    sel.innerHTML = `<option value="">from the words</option>`
      + facings.map((f) => `<option value="rotate:${f}">rotation · ${f} (${facingLabel[f]})</option>`).join("")
      + names.filter((n) => n && n !== me).map((n) => `<option value="${esc(n)}">merge from ${esc(n)}</option>`).join("");
    sel.value = [...sel.options].some((o) => o.value === want) ? want : "";
    row.dataset.seedSource = sel.value;
  });
}


function addStateRow(seed = { name: "", line: "", direction: "front" }) {
  const row = document.createElement("div");
  row.className = "staterow";
  row.innerHTML = `
    <input class="sname" type="text" spellcheck="false" placeholder="front_idle" value="${esc(seed.name)}"
           aria-label="State name">
    <select class="sdir" aria-label="Facing">
      ${FACINGS.map((f) => `<option value="${f}"${f === seed.direction ? " selected" : ""}>${f}</option>`).join("")}
    </select>
    <select class="ssource" aria-label="From" title="SpriteLab: drawn from the words, or transformed from another state"></select>
    <button type="button" class="link removestate" aria-label="Remove state">drop</button>
    <input class="sline" type="text" spellcheck="false" placeholder="what the sprite is doing"
           value="${esc(seed.line)}" aria-label="State line">`;
  row.dataset.seedSource = seed.source || "";                 // remembered until the options exist
  row.querySelector(".sname").onchange = () => { paintSources(); };
  row.querySelector(".ssource").onchange = () => { paintComposer(); };
  row.querySelector(".removestate").onclick = () => { row.remove(); paintComposer(); };
  row.querySelector(".sname").oninput = paintComposer;
  row.querySelector(".sline").oninput = paintComposer;
  $("#staterows").append(row);
  return row;
}

const refId = () => $("#refid").value.trim();

function unitPlan() {
  return { unit: $("#unitname").value, prompt: $("#prompt").value, states: stateRows(),
           anchor_id: refId() || $("#anchorpick").value, anchor_quality: $("#anchorquality").value,
           versions: +$("#versions").value || 1, ...shared() };
}

function setStateRows(states) {
  $("#staterows").innerHTML = "";
  (states || []).forEach(addStateRow);
  paintSources();
}

function paintAnchorPick() {
  const current = $("#anchorpick").value;
  // only what SpriteLab can match against: sprites it drew with /generate. A rotation frame carries the
  // rotation's id, a merge its own — either answers "Reference sprite has no image saved".
  const usable = state.sprites.filter((s) => s.spritelab_id && s.mode === "sprite" && !s.rotation_id && !s.transform);
  $("#anchorpick").innerHTML = `<option value="">a new anchor from the first state</option>`
    + usable.map((s) => `<option value="${esc(s.spritelab_id)}">`
        + `${esc(s.anchor ? "★ " : "")}${esc(s.unit ? `${s.unit} · ` : "")}${esc((s.state || s.prompt).slice(0, 44))}`
        + `</option>`).join("");
  const preferred = state.anchor ? state.anchor.spritelab_id : "";
  $("#anchorpick").value = [...$("#anchorpick").options].some((o) => o.value === current)
    ? current : (preferred || "");
}

// ---------------------------------------------------------------- presets
function allPresets() {
  return state.transient ? [...state.presets, state.transient] : state.presets;
}

function currentPreset() {
  return allPresets().find((p) => p.slug === $("#presetpick").value) || allPresets()[0] || null;
}

function paintPresetPick() {
  const current = $("#presetpick").value;
  $("#presetpick").innerHTML = allPresets().map((p) =>
    `<option value="${esc(p.slug)}">${esc(p.name)} · ${esc(p.mode)}${p.builtin ? " · built in" : p.transient ? " · unsaved" : ""}</option>`).join("");
  if ([...$("#presetpick").options].some((o) => o.value === current)) $("#presetpick").value = current;
  state.preset = currentPreset();
}

function describePreset(p) {
  if (!p) return "No presets yet. Save one from any other tab, or press “Use as preset” on a sprite.";
  return p.mode === "unit"
    ? `${p.name}: a unit of ${(p.states || []).length} states. Everything below is loaded from it and can be changed; only the words are missing.`
    : `${p.name}: one ${p.mode}. Everything below is loaded from it; only the words are missing.`;
}

// Put a preset into the form. The words are only touched when the preset carries them (one built from a sprite).
function loadPreset(p) {
  if (!p) return;
  const st = p.settings || {};
  if (st.height) $("#height").value = st.height;
  if (st.detail && p.mode !== "micro") $("#detail").value = st.detail;
  $("#colours").value = st.max_colours || 0;
  $("#outline").value = st.outline_thickness === undefined || st.outline_thickness === null ? -1 : st.outline_thickness;
  $("#notes").value = st.style_notes || "";
  $("#isometric").checked = !!st.isometric;
  if (st.direction) $("#direction").value = st.direction;
  if (st.quality) $("#quality").value = st.quality;
  if (st.size) $("#size").value = st.size;
  if (st.detail && p.mode === "micro") $("#microdetail").value = st.detail;
  if (st.grid) $("#grid").value = st.grid;
  if (st.variance) $("#variance").value = st.variance;
  if (p.mode === "unit") {
    setStateRows(p.states);
    $("#anchorquality").value = p.anchor_quality || "mythic";
    if (p.unit) $("#unitname").value = p.unit;
  }
  $("#refid").value = p.reference_id || (p.match_anchor && state.anchor ? state.anchor.spritelab_id : "");
  if (p.prompt) $("#prompt").value = p.prompt;
}

function presetBody(name) {
  const mode = state.mode === "preset" ? (state.preset ? state.preset.mode : "sprite") : state.mode;
  const body = { name, mode, settings: formSettings(mode), reference_id: refId() };
  if (mode === "unit") {
    body.states = stateRows();
    body.anchor_quality = $("#anchorquality").value;
    body.match_anchor = !refId();
  }
  return body;
}

const savePresetFromTab = (name) => post("/api/presets", presetBody(name));

// ---------------------------------------------------------------- the paste box
// A description, then a line per state: `* front_idle — "…"`, `- back_attack: …`. Keyed on the shape, not on
// any particular names: a new name gets its facing from the name itself, a name the form already has keeps it.
const COMPASS_FACING = { s: "front", n: "back", e: "right", w: "left", sw: "angled", se: "angled", nw: "angled", ne: "angled" };
const facingFrom = (name) => {
  const compass = (name || "").toLowerCase().match(/^attack_(s|n|e|w|sw|se|nw|ne)$/);
  if (compass) return COMPASS_FACING[compass[1]];
  return ["front", "back", "left", "right", "top", "angled"].find((w) => name.toLowerCase().includes(w)) || "front";
};

function extract(text) {
  // Two shapes are read. With a "Per state:" heading, everything above it is the description and every line
  // below it that looks like `name — text` is a state, bullet or not, quotes or not, dash or en-dash or colon.
  // Without the heading, a state line is a bulleted one, or one whose name is a single token with an
  // underscore in it like front_idle; everything else is the description. "Unit: X" anywhere names the unit.
  const heading = /^(base description|description)\s*:?\s*$/i;
  const stateHeading = /^(per[- ]?state|states)\s*:?\s*$/i;
  const stateLine = /^\s*(?:[-*•]\s*)?([A-Za-z][A-Za-z0-9_]*(?: [A-Za-z0-9_]+){0,2})\s*(?:[—–:]|-\s|-)\s*["“”']?(.+?)["“”']*\s*$/;
  const lines = text.replace(/\r/g, "").split("\n").map((l) => l.trim()).filter(Boolean);
  const states = [], rest = [];
  let unit = "", below = false;
  const headed = lines.some((l) => stateHeading.test(l));
  for (const l of lines) {
    const named = l.match(/^(?:unit|name|unit name)\s*:\s*(.+)$/i);
    if (named) { unit = named[1].trim(); continue; }
    if (stateHeading.test(l)) { below = true; continue; }
    if (heading.test(l)) continue;
    const m = l.match(stateLine);
    const single = m && /_/.test(m[1]) && !/\s/.test(m[1]);         // front_idle, not a sentence's first word
    if (m && m[1].length <= 40 && (headed ? below : (single || /^[-*•]/.test(l)))) {
      const rawName = m[1].trim().replace(/\s+/g, "_").toLowerCase()
        .replace(/^attack_(s|n|e|w|sw|se|nw|ne)$/, (_, d) => `attack_${d.toUpperCase()}`);   // compass suffixes keep their case
      states.push({ name: OLD_NAMES[rawName] || rawName, line: m[2].trim() });
      continue;
    }
    rest.push(l.replace(/^(base description|description)\s*:\s*/i, ""));
  }
  return { unit, prompt: rest.join(" ").trim(), states };
}

function runExtract() {
  const got = extract($("#pastebox").value);
  if (!got.prompt && !got.states.length) { $("#extractsays").textContent = "Nothing I could read in that."; return; }
  const known = Object.fromEntries(stateRows().map((r) => [r.name, r.direction]));
  if (got.prompt) $("#prompt").value = got.prompt;
  if (got.unit) $("#unitname").value = got.unit;
  paintSources();                                             // make sure the rows' sources are readable first
  const rows = stateRows();
  const canon = (n) => (n || "").toLowerCase();
  const byLower = Object.fromEntries(rows.map((r) => [canon(r.name), r.name]));
  got.states = got.states.map((st) => ({ ...st, name: byLower[canon(st.name)] || st.name }));   // a row's name wins over the paste's case
  const sources = Object.fromEntries(rows.map((r) => [r.name, r.source]));
  const isRotation = (r) => (r.source || "").startsWith("rotate:");
  const anchorRow = rows.find((r) => !isRotation(r) && !r.source && rows.some((o) => o.source === r.name));
  const anchorName = anchorRow ? anchorRow.name : (rows.find((r) => r.source === "rotate:S") || {}).name || "";
  const usesAnchor = rows.some((r) => r.source);
  if (got.states.length) {
    const pasted = got.states.map((st) => ({
      ...st, direction: known[st.name] || facingFrom(st.name),
      source: st.name in sources ? sources[st.name] : (usesAnchor && st.name !== anchorName ? anchorName : ""),
    }));
    // the rows everything else comes from stay even when the paste has no line for them: the anchor, and
    // every facing of the rotation (the paste's line for the S facing is the rotation's prompt)
    const kept = rows.filter((r) => (isRotation(r) || r === anchorRow) && !pasted.some((st) => st.name === r.name));
    const order = rows.map((r) => r.name);                     // the preset's order for the rows it already knew
    const rank = (st) => (isRotation(st) || st === anchorRow ? 0 : 1) * 1000 + (order.indexOf(st.name) < 0 ? 999 : order.indexOf(st.name));
    setStateRows([...kept, ...pasted].sort((a, b) => rank(a) - rank(b)));
  }
  const now = stateRows();
  const rot = now.filter((r) => (r.source || "").startsWith("rotate:")).length;
  const mer = now.filter((r) => r.source && !r.source.startsWith("rotate:")).length;
  $("#extractsays").textContent = `${got.prompt ? "Description" : "No description"} and ${got.states.length} line${got.states.length === 1 ? "" : "s"} read`
    + `${got.unit ? ` for “${got.unit}”` : ""}${rot ? ` → ${rot} attack facings from one rotation, ${mer} idle${mer === 1 ? "" : "s"} merged from them` : ""}. Draw when ready.`;
  paintComposer();
}

// ---------------------------------------------------------------- painting
const HINTS = {
  sprite: "One sprite from a description. Height is exact; the width follows the subject.",
  micro: "An exact square icon, every pixel on the grid. Not resizable afterwards.",
  pack: "A whole grid of related sprites in one call — the cheapest sprite each.",
  unit: "One description, a line per state. The first state is drawn, then the rest are matched to it.",
  preset: "Everything already set. Pick one, type the words, draw.",
};

// SpriteLab caps the prompt at 500 characters. For a unit the prompt is the description plus one state
// line, so the count that matters is the description plus the longest line.
function promptBudget(drawn) {
  const base = $("#prompt").value.trim().replace(/\s+/g, " ");
  if (drawn !== "unit") return { total: base.length, over: Math.max(0, base.length - state.maxPrompt), which: "" };
  let worst = { name: "", total: base.length };
  const rows = stateRows();
  for (const r of rows.filter((x) => !x.source || x.source.startsWith("rotate:"))) {   // merge instructions are not prompts
    if (!r.line.trim()) continue;
    const total = `${base} ${r.line.trim()}`.trim().replace(/\s+/g, " ").length;
    if (total > worst.total) worst = { name: r.name, total };
  }
  return { total: worst.total, over: Math.max(0, worst.total - state.maxPrompt), which: worst.name, base: base.length };
}

function paintCount(drawn) {
  const b = promptBudget(drawn);
  const el = $("#count");
  if (drawn === "unit" && stateRows().some((r) => r.source)) {
    // the rotation and the merges are separate requests: the description stands alone, the lines are
    // instructions of their own, and nothing is added together — so nothing here is checked against a cap
    el.textContent = `${b.base} characters`;
    el.classList.remove("over");
    return false;
  }
  if (drawn === "unit") {
    el.textContent = b.which
      ? `${b.base} description + longest state (${b.which}) = ${b.total} / ${state.maxPrompt}${b.over ? ` — ${b.over} over; SpriteLab refuses above ${state.maxPrompt}` : ""}`
      : `${b.base} / ${state.maxPrompt} — the state line counts too`;
  } else {
    el.textContent = `${b.total} / ${state.maxPrompt}${b.over ? ` — ${b.over} over; SpriteLab refuses above ${state.maxPrompt}` : ""}`;
  }
  el.classList.toggle("over", b.over > 0);
  return b.over > 0;
}

function paintComposer() {
  document.querySelectorAll(".mode").forEach((b) => {
    const on = b.dataset.mode === state.mode;
    b.classList.toggle("on", on);
    b.setAttribute("aria-selected", String(on));
  });
  const keys = [state.mode];
  if (state.mode === "preset" && state.preset) keys.push(state.preset.mode);
  document.querySelectorAll("[data-for]").forEach((row) => {
    row.hidden = !row.dataset.for.split(" ").some((k) => keys.includes(k));
  });
  $("#modehint").textContent = HINTS[state.mode];
  $("#heightout").textContent = `${$("#height").value} px`;
  $("#detailout").textContent = SHADING[$("#detail").value];
  $("#sizeout").textContent = `${$("#size").value} × ${$("#size").value}`;
  $("#coloursout").textContent = colours() ? `${colours()} max` : "as it comes";
  $("#outlineout").textContent = outline() === null ? "as it comes"
    : (outline() === 0 ? "none" : `${outline()} px`);
  $("#reference").hidden = !(state.reference && state.mode === "sprite");
  $("#facingnote").textContent = "";

  const drawn = state.mode === "preset" ? (state.preset ? state.preset.mode : "") : state.mode;
  if (state.mode === "preset") {
    $("#presetsays").textContent = describePreset(state.preset);
    $("#droppreset").hidden = !state.preset || !!state.preset.builtin || !!state.preset.transient;
    $("#savepreset").hidden = !state.preset;
    if (!state.preset) { DRAW_LABEL.textContent = "Draw it"; COST.textContent = ""; DRAW.disabled = true; return; }
  }
  const over = paintCount(drawn);
  DRAW.disabled = state.busy || over;
  if (drawn === "unit") {
    paintSources();
    const all = stateRows();
    const rows = all.length;
    const rotated = all.filter((r) => (r.source || "").startsWith("rotate:"));
    const derived = all.filter((r) => r.source && !r.source.startsWith("rotate:")).length;
    const matched = refId() || $("#anchorpick").value;
    const q = $("#anchorquality").value;
    const anchorCost = matched ? 1 : ({ mythic: 6, epic: 1 })[q];
    if (rotated.length) {
      const eight = rotated.some((r) => r.source.length === 9);          // "rotate:SW" — a diagonal
      const rotateCost = (eight ? { epic: 6, mythic: 16 } : { epic: 4, mythic: 12 })[q];
      const mergeEach = q === "epic" ? 2 : 6;
      const versions = +$("#versions").value || 1;
      const worded = all.filter((r) => !r.source).length;
      const merged = all.filter((r) => r.source && !r.source.startsWith("rotate:"));
      DRAW_LABEL.textContent = versions > 1 ? `Draw ${versions} rotations` : "Draw the rotation";
      COST.textContent = `${rotateCost * versions + worded} CR`;
      $("#anchorhint").textContent = `quality of the whole unit`;
      $("#stateshint").textContent = `States — the rotation draws the description as it is (put the attack pose in the description); only the idle lines are used, as merge instructions`;
      $("#planline").hidden = false;
      $("#planline").innerHTML = `<b>Step 1 · Draw the rotation</b> — one /rotate, ${rotated.length} attack facings drawn at once: `
        + `${rotated.map((r) => `${esc(r.name)} (${esc(r.source.slice(7))})`).join(", ")} — <b>${rotateCost} CR</b>${versions > 1 ? ` × ${versions}` : ""}.<br>`
        + `<b>Step 2 · Create variants</b> on the version you keep — ${merged.length} /merge: `
        + `${merged.map((r) => `${esc(r.name)} from ${esc(r.source)}`).join(", ")} — <b>${mergeEach * merged.length} CR</b>.<br>`
        + `<b>${rotated.length + merged.length} sprites, ${rotateCost * versions + worded + mergeEach * merged.length} CR at ${q}.</b>`;
      $("#facingnote").textContent = "";
      return;
    }
    $("#planline").hidden = true;
    $("#stateshint").textContent = "States — each line is appended to the description above";
    if (derived) {
      const versions = +$("#versions").value || 1;
      const drawnNow = rows - derived;
      DRAW_LABEL.textContent = versions > 1 ? `Draw ${versions} anchors` : "Draw the anchor";
      COST.textContent = `${anchorCost * versions + Math.max(0, drawnNow - 1)} CR`;
      $("#anchorhint").textContent = `then Create variants on the one you like: ${derived} × ${q === "epic" ? 2 : 6} CR`;
      $("#facingnote").textContent = "";
      return;
    }
    $("#anchorhint").textContent = "the first state, which the rest are matched to";
    $("#planline").hidden = true;
    DRAW_LABEL.textContent = "Draw the unit";
    COST.textContent = rows ? `${anchorCost + Math.max(0, rows - 1)} CR` : "";
    $("#facingnote").textContent = matched || rows > 1
      ? "Facing is dropped on every matched state — SpriteLab ignores direction when style_reference_id is "
        + "set, so a back view has to be carried by the wording."
      : "";
    return;
  }
  const each = (state.costs[drawn] || {})[$("#quality").value];
  DRAW_LABEL.textContent = "Draw it";
  COST.textContent = each ? `${each} CR${drawn === "pack" ? " / grid" : ""}` : "";
}

const SHEET_ORDER = ["front_idle", "back_idle", "attack_S", "attack_SW", "attack_W", "attack_NW", "attack_N", "attack_NE", "attack_E", "attack_SE",
                     "front_attack", "front_attack_diag", "back_attack", "back_attack_diag", "front_death", "back_death"];
const OLD_NAMES = { front_attack: "attack_S", back_attack: "attack_N", front_attack_diag: "attack_SW", back_attack_diag: "attack_NW" };
const stateRank = (st) => { const i = SHEET_ORDER.indexOf(st || ""); return i < 0 ? 99 : i; };

function matches(s, q) {
  if (!q) return true;
  return `${s.unit || ""} ${s.state || ""} ${s.prompt || ""}`.toLowerCase().includes(q);
}

function tileHtml(s, fresh) {
  return `
    <figure class="tile checker${fresh.has(s.id) ? " fresh" : ""}" data-id="${esc(s.id)}" tabindex="0" role="button">
      <img src="/api/sprite.png?id=${encodeURIComponent(s.id)}&v=${esc(s.edited_at || s.cropped_at || s.retuned_at || "")}" alt="${esc(s.prompt)}" loading="lazy">
      ${s.anchor ? '<span class="star" title="the style anchor">★</span>' : ""}
      ${s.edited ? '<span class="pen" title="hand-edited">✎</span>' : ""}
      <figcaption>${esc(s.state || s.prompt)}</figcaption>
    </figure>`;
}

function paintGallery(freshIds = []) {
  const fresh = new Set(freshIds);
  const q = ($("#search").value || "").trim().toLowerCase();
  $("#empty").hidden = state.sprites.length > 0;
  $("#tools").hidden = state.sprites.length === 0;
  document.querySelectorAll("[data-desktop]").forEach((b) => { b.hidden = state.transport === "ios"; });
  $("#viewcount").textContent = state.sprites.length ? `· ${state.sprites.length}` : "";

  const groups = new Map();
  for (const s of state.sprites) {
    if (!matches(s, q)) continue;
    const key = s.unit || "";
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(s);
  }
  const ordered = [...groups.entries()].sort((a, b) => (a[0] === "" ? 1 : b[0] === "" ? -1 : 0)
    || (state.units.findIndex((u) => u.unit === a[0]) - state.units.findIndex((u) => u.unit === b[0])));
  const versionKey = (s) => `${s.batch || ""}:${s.version || ""}`;
  for (const id of ["gamecheck", "regen", "redo"]) $("#panels").appendChild($(`#${id}`));   // safe from the repaint below
  $("#rows").innerHTML = ordered.map(([unit, list]) => {
    const byState = (a, b) => (stateRank(a.state) - stateRank(b.state)) || (a.id < b.id ? 1 : -1);
    if (!unit) {
      const sorted = [...list].sort(byState);
      return `<section class="unitrow"><h3 id="row-loose">Other <span class="hint">· ${sorted.length}</span></h3>
        <div class="tiles">${sorted.map((s) => tileHtml(s, fresh)).join("")}</div></section>`;
    }
    const groups = new Map();
    for (const s of list) { const k = versionKey(s); if (!groups.has(k)) groups.set(k, []); groups.get(k).push(s); }
    const versions = [...groups.entries()].sort((a, b) => {            // oldest run first; runs without a batch last
      const oa = a[1].reduce((m, s) => (s.id < m ? s.id : m), "~"), ob = b[1].reduce((m, s) => (s.id < m ? s.id : m), "~");
      return (a[0] === ":" ? 1 : 0) - (b[0] === ":" ? 1 : 0) || (oa < ob ? -1 : 1);
    });
    const head = `<h3 id="row-${esc(slug(unit))}">${esc(unit)} <span class="hint">· ${list.length}${versions.length > 1 ? ` in ${versions.length} versions` : ""}</span>
        <span class="rowgo">
          <a class="chip" href="/api/unit.zip?unit=${encodeURIComponent(unit)}" download="${esc(unit)}.zip" title="Newest of each state">zip ↓</a>
          <button type="button" class="chip togame" data-unit="${esc(unit)}" title="Newest of each state, checked against the game and pushed">→ game</button>
        </span></h3>`;
    const body = versions.map(([key, members], i) => {
      const sorted = [...members].sort(byState);
      const [batch, version] = key.split(":");
      const label = key === ":" ? "earlier" : String(i + 1);
      const q = `unit=${encodeURIComponent(unit)}${batch ? `&batch=${encodeURIComponent(batch)}` : ""}${version ? `&version=${version}` : ""}`;
      return `<div class="version" data-unit="${esc(unit)}" data-batch="${esc(batch)}" data-version="${esc(version)}"><div class="versionhead"><span class="vlabel">${esc(label)}</span>
          <span class="hint">${sorted.map((s) => s.state).filter(Boolean).join(" · ")}</span>
          <span class="rowgo"><a class="chip" href="/api/unit.zip?${q}" download="${esc(unit)}-${esc(label)}.zip">zip ↓</a>
            <button type="button" class="chip togame" data-unit="${esc(unit)}" data-batch="${esc(batch)}" data-version="${esc(version)}" title="This version, checked against the game and pushed">→ game</button>
            <button type="button" class="chip regen" data-unit="${esc(unit)}" data-batch="${esc(batch)}" data-version="${esc(version)}" title="Whatever this version lacks, transformed from the best sprite it has">regenerate missing</button>
            <button type="button" class="chip redo" data-unit="${esc(unit)}" data-batch="${esc(batch)}" data-version="${esc(version)}" title="Edit the words, delete this version whole, draw it again">regenerate</button>
            <button type="button" class="chip danger delversion" data-unit="${esc(unit)}" data-batch="${esc(batch)}" data-version="${esc(version)}" data-count="${sorted.length}" title="Delete every sprite of this version">delete</button></span></div>
        <div class="tiles">${sorted.map((s) => tileHtml(s, fresh)).join("")}</div></div>`;
    }).join("");
    return `<section class="unitrow">${head}${body}</section>`;
  }).join("") || (state.sprites.length ? `<p class="hint">Nothing matches “${esc(q)}”.</p>` : "");

  $("#unitlinks").innerHTML = ordered.map(([unit, list]) =>
    `<a class="unitlink" href="#${unit ? `row-${esc(slug(unit))}` : "row-loose"}">${esc(unit || "Other")} <span class="hint">${list.length}</span></a>`).join("");
  document.querySelectorAll(".togame").forEach((b) => { b.onclick = () => gameCheck(b.dataset.unit, b.dataset.batch || "", b.dataset.version || ""); });
  document.querySelectorAll(".regen").forEach((b) => { b.onclick = () => regenOpen(b.dataset.unit, b.dataset.batch || "", b.dataset.version || ""); });
  document.querySelectorAll(".redo").forEach((b) => { b.onclick = () => redoOpen(b.dataset.unit, b.dataset.batch || "", b.dataset.version || ""); });
  document.querySelectorAll(".delversion").forEach((b) => {
    b.onclick = async () => {
      const n = +b.dataset.count;
      if (window.confirm && !window.confirm(`Delete this version of ${b.dataset.unit} — ${n} sprite${n === 1 ? "" : "s"}? They go on every device.`)) return;
      b.disabled = true;
      try {
        const done = await post("/api/version/delete", { unit: b.dataset.unit, batch: b.dataset.batch || "",
                                                         version: b.dataset.version ? +b.dataset.version : undefined });
        await reload();
        say(`${done.count} sprite${done.count === 1 ? "" : "s"} of ${b.dataset.unit} deleted.`, "good");
      } catch (e) { say(e.message, "bad"); b.disabled = false; }
    };
  });
  paintSyncLine();
}

function paintSyncLine() {
  $("#folderline").textContent = state.folder
    ? `Records live in ${state.folder} — ${state.sprites.length} showing.` : "";
  const v = state.sync;
  if (!v) return;
  const parts = [];
  parts.push(v.linked ? `Linked to ${v.repo}.` : "Not linked to GitHub in this session — no token reached the app.");
  parts.push(`${v.travelling} sprite${v.travelling === 1 ? "" : "s"} travel, ${v.private} stay on this device.`);
  if (state.lastSync) parts.push(state.lastSync);
  $("#syncline").textContent = parts.join(" ");
}

async function reload(freshIds) {
  const body = await ask("/api/sprites");
  state.sprites = body.sprites || [];
  state.units = body.units || [];
  state.anchor = body.anchor || null;
  state.presets = body.presets || [];
  state.transport = body.transport || "";
  state.sync = body.sync || null;
  state.folder = body.folder || "";
  state.maxPrompt = body.max_prompt || 500;
  state.costs = Object.fromEntries(Object.entries(body.modes || {}).map(([m, d]) => [m, d.cost]));
  $("#keybtn").textContent = body.keyed ? "Keys" : "Keys · no SpriteLab key";
  $("#syncsprites").checked = !!(body.settings || {}).sync_sprites;
  $("#trustnet").checked = (body.settings || {}).certificates === "trust-network";
  paintGallery(freshIds);
  paintAnchorPick();
  paintPresetPick();
  paintComposer();
  return body;
}

// ---------------------------------------------------------------- drawing
function working(on) {
  state.busy = on;
  DRAW.disabled = on;
  $("#fillout").disabled = on;
}

async function drawOne(request) {
  say(request.mode === "pack" ? "Drawing the grid. This can take a minute." : "Drawing.");
  const made = await post("/api/generate", request);
  const ids = (made.sprites || []).map((s) => s.id);
  await reload(ids);
  const left = made.credits_remaining;
  say(`${ids.length} sprite${ids.length === 1 ? "" : "s"} drawn — under View.`
      + (left == null ? "" : ` ${left} CR left.`), "good");
  if (left != null) $("#credits").textContent = `${left} CR`;
}

function paintProgress(job) {
  $("#progress").hidden = false;
  $("#progress").innerHTML = (job.steps || []).map((s) => `
    <li class="step ${esc(s.status)}">${esc(s.name)}${s.anchor ? " ★" : ""}
      <span class="meta">${esc(s.error || s.status)}</span></li>`).join("");
}

async function drawUnit(plan) {
  const started = await post("/api/unit", plan);
  paintProgress(started);
  say(`Drawing ${started.unit} — ${started.steps.length} states, ${started.cost} CR.`);
  clearInterval(state.poll);
  state.poll = setInterval(async () => {
    let job;
    try {
      job = await ask(`/api/job?id=${encodeURIComponent(started.id)}`);
    } catch {
      return;
    }
    paintProgress(job);
    if (job.credits_remaining != null) $("#credits").textContent = `${job.credits_remaining} CR`;
    if (!job.done) return;
    clearInterval(state.poll);
    working(false);
    await reload(job.steps.filter((s) => s.id).map((s) => s.id));
    if (job.error) say(job.error, "bad");
    else say(`${job.unit} drawn — under View. Download it from the strip there.`, "good");
  }, 2000);
}

async function draw() {
  if (state.busy) return;
  if (!$("#prompt").value.trim()) return say("Say what to draw first.", "bad");
  if (state.mode === "preset" && !state.preset) return say("No preset to draw with.", "bad");
  const drawn = state.mode === "preset" ? state.preset.mode : state.mode;
  if (paintCount(drawn)) return say(`Over SpriteLab's ${state.maxPrompt}-character limit — see the count under the description.`, "bad");
  const isUnit = drawn === "unit";
  working(true);
  try {
    if (isUnit) return await drawUnit(unitPlan());              // the poller releases the button
    await drawOne(oneRequest(drawn, formSettings(drawn), $("#prompt").value));
  } catch (e) {
    say(e.message, "bad");
  } finally {
    if (!isUnit) working(false);
  }
}

async function fillOut() {
  if (!$("#prompt").value.trim()) return say("Write a rough idea first.", "bad");
  $("#fillout").disabled = true;
  say("Filling it out.");
  try {
    const body = await post("/api/enhance", { prompt: $("#prompt").value });
    if (body.enhanced) $("#prompt").value = body.enhanced;
    say(body.enhanced ? "Rewritten. Edit it or draw it." : "Nothing came back.", body.enhanced ? "good" : "");
  } catch (e) {
    say(e.message, "bad");
  } finally {
    $("#fillout").disabled = false;
  }
}

// ---------------------------------------------------------------- one sprite: the edit screen
const FACTS = [
  ["Unit", (s) => (s.unit ? `${s.unit} / ${s.state || "?"}` : "")],
  ["Pixels", (s) => (s.width ? `${s.width} × ${s.height}` : "")],
  ["Cropped", (s) => (s.cropped ? "feet on the floor" : "")],
  ["Edited", (s) => (s.edited ? `by hand${s.edited_by ? ` on ${s.edited_by}` : ""}` : "")],
  ["Made", (s) => `${ago(s.created_at)} on ${s.device || "?"}`],
  ["Cost", (s) => (s.cost == null ? "" : `${s.cost} CR`)],
  ["Quality", (s) => (s.settings || {}).quality],
  ["Facing", (s) => (s.settings || {}).direction],
  ["Colours", (s) => (s.settings || {}).max_colours],
  ["Outline", (s) => (s.settings || {}).outline_thickness],
  ["Matched", (s) => (s.settings || {}).style_reference_id],
  ["SpriteLab", (s) => s.spritelab_id],
  ["Transform", (s) => (s.transform ? `${s.transform}: “${(s.instruction || "").slice(0, 60)}”${s.frames ? ` · ${s.frames} frames` : ""}` : "")],
  ["Version", (s) => (s.version ? `${s.version} of the anchor` : "")],
  ["Rotation", (s) => (s.rotation_id ? `facing ${s.facing}` : "")],
  ["Synced", (s) => (s.travels ? "" : "this device only")],
];

function openSheet(id) {
  const sprite = state.sprites.find((s) => s.id === id);
  if (!sprite) return;
  state.open = sprite;
  $("#sheetimg").src = `/api/sprite.png?id=${encodeURIComponent(sprite.id)}&t=${Date.now()}`;
  $("#sheetimg").alt = sprite.prompt || "";
  $("#sheetprompt").textContent = sprite.prompt || "";
  $("#sheetfacts").innerHTML = FACTS
    .map(([label, read]) => [label, read(sprite)])
    .filter(([, value]) => value !== "" && value != null)
    .map(([label, value]) => `<dt>${label}</dt><dd>${esc(value)}</dd>`).join("");
  const link = $("#download");
  link.href = `/api/sprite.png?id=${encodeURIComponent(sprite.id)}`;
  link.download = `${sprite.state || slug(sprite.prompt)}.png`;
  $("#usestyle").hidden = !sprite.spritelab_id;
  $("#makeanchor").hidden = !sprite.spritelab_id;
  $("#makeanchor").textContent = sprite.anchor ? "Clear anchor" : "Make anchor";
  $("#cropone").hidden = !!sprite.cropped;
  $("#transform").hidden = true;
  $("#rename").hidden = true;
  $("#transformbtn").hidden = !sprite.width;
  const planned = (sprite.variants_plan || {}).states ? sprite.variants_plan.states.filter((x) => x.source && !x.source.startsWith("rotate:")).length : 0;
  $("#variantsbtn").hidden = !planned;
  $("#variantsinstr").hidden = !planned;
  $("#variantpanel").hidden = true;
  if (planned) {
    const q = (sprite.settings || {}).quality || sprite.variants_plan.quality || "epic";
    $("#variantscost").textContent = `${planned * (q === "epic" ? 2 : 6)} CR`;
  }
  $("#doretune").disabled = !(sprite.spritelab_id && sprite.width);
  $("#doretune").title = sprite.edited ? "This sprite has hand edits; retuning would throw them away" : "";
  $("#recolours").value = (sprite.settings || {}).max_colours || 24;
  $("#reoutline").value = (sprite.settings || {}).outline_thickness ?? 1;
  paintRetune();
  $("#sheet").hidden = false;
}

function paintRetune() {
  $("#recoloursout").textContent = $("#recolours").value;
  $("#reoutlineout").textContent = +$("#reoutline").value === 0 ? "none" : `${$("#reoutline").value} px`;
}

function closeSheet() {
  $("#sheet").hidden = true;
  $("#sheetimg").removeAttribute("src");
  state.open = null;
}

// ---------------------------------------------------------------- files for the game
async function cropAll() {
  $("#cropall").disabled = true;
  say("Cropping.");
  try {
    const done = await post("/api/crop", {});
    await reload(done.cropped.map((c) => c.id));
    const sides = [...new Set(done.cropped.map((c) => c.side))].join(", ");
    say(done.cropped.length
      ? `Cropped ${done.cropped.length} to ${sides} square, feet on the floor.`
        + (done.skipped.length ? ` Skipped ${done.skipped.length}.` : "")
      : "Everything is already cropped.", "good");
  } catch (e) {
    say(e.message, "bad");
  }
  $("#cropall").disabled = false;
}

async function exportAll(kind) {
  const button = $(kind === "zip" ? "#zipall" : "#exportfolder");
  button.disabled = true;
  say(kind === "zip" ? "Zipping." : "Writing the files.");
  try {
    const done = await post("/api/export", { kind });
    const where = kind === "zip" ? done.zip : done.folder;
    say(`${done.files} file${done.files === 1 ? "" : "s"} → ${where}`
        + (done.opened ? " — opened." : done.why ? ` — ${done.why}.` : ""), done.why ? "" : "good");
  } catch (e) {
    say(e.message, "bad");
  }
  button.disabled = false;
}

// ---------------------------------------------------------------- the three keys
const KEY_LABEL = { spritelab: "SpriteLab", github: "GitHub (SpritesAPI)", game: "GitHub (the game)" };

function keySay(which, text, kind) {
  const el = $(`#kr-${which}`);
  el.textContent = text || "";
  el.className = "says" + (kind ? ` ${kind}` : "");
}

async function paintKeys() {
  let k;
  try { k = await ask("/api/keys"); } catch (e) { $("#keysays").textContent = e.message; return; }
  $("#ks-spritelab").textContent = k.spritelab.set ? `kept on this device: ${k.spritelab.masked}` : "none yet";
  $("#kn-github").textContent = k.github.repo || "?";
  $("#ks-github").textContent = k.github.set
    ? `${k.github.masked} — ${k.github.source === "session" ? "the launcher's, in use now" : "from token.txt"}`
    : "none — the launcher was started without one; sync is off until there is one";
  $("#kn-game").textContent = `${k.game.repo} · ${k.game.branch}`;
  $("#ks-game").textContent = k.game.set
    ? (k.game.own ? `its own token, kept here: ${k.game.masked}` : `falls back to the SpritesAPI token (${k.game.masked}) — fine if that token covers both repositories`)
    : "none";
  $("#gamerepo").value = k.game.repo; $("#gamebranch").value = k.game.branch; $("#gamepath").value = k.game.path;
}

function openKey() {
  ["spritelab", "github", "game"].forEach((w) => { $(`#in-${w}`).value = ""; keySay(w, ""); });
  $("#keysays").textContent = "";
  $("#keysheet").hidden = false;
  paintKeys();
}

async function testKey(which) {
  keySay(which, "Testing…");
  try {
    const r = await post("/api/keys/test", { which });
    if (which === "spritelab") {
      keySay(which, r.ok ? `✓ ${r.credits ?? "?"} CR on the ${r.tier || "account"}.` : `✗ ${r.error}`, r.ok ? "good" : "bad");
    } else {
      const bits = [`sees ${r.repo}: ${r.sees ? "✓" : "✗"}`, `writes: ${r.writes ? "✓" : "✗"}`];
      if (r.ids_known !== undefined) bits.push(`${r.ids_known} unit ids, ${r.manifest} in the manifest`);
      keySay(which, `${bits.join(" · ")}${r.error ? ` — ${r.error}` : ""}`, r.ok ? "good" : "bad");
    }
    return r.ok;
  } catch (e) {
    keySay(which, `✗ ${e.message}`, "bad");
    return false;
  }
}

async function saveKey(which, value) {
  keySay(which, value ? "Checking it." : "Forgetting it.");
  try {
    let r;
    if (which === "spritelab") r = await post("/api/key", { key: value });
    else if (which === "github") r = await post("/api/keys/github", { token: value });
    else r = await post("/api/game/token", { token: value });
    keySay(which, value ? "Kept." : "Forgotten.", "good");
    $(`#in-${which}`).value = "";
    await paintKeys();
    await reload();
    if (value) await testKey(which);
    if (which === "spritelab") credits();
    return r;
  } catch (e) {
    keySay(which, `✗ ${e.message}`, "bad");
    return null;
  }
}

document.querySelectorAll(".keysave").forEach((b) => { b.onclick = () => saveKey(b.dataset.key, $(`#in-${b.dataset.key}`).value.trim()); });
document.querySelectorAll(".keytest").forEach((b) => { b.onclick = () => testKey(b.dataset.key); });
document.querySelectorAll(".keyforget").forEach((b) => { b.onclick = () => saveKey(b.dataset.key, ""); });
["spritelab", "github", "game"].forEach((w) => {
  $(`#in-${w}`).onkeydown = (e) => { if (e.key === "Enter") saveKey(w, $(`#in-${w}`).value.trim()); };
});
$("#keytestall").onclick = async () => {
  $("#keytestall").disabled = true;
  const results = [];
  for (const w of ["spritelab", "github", "game"]) results.push([w, await testKey(w)]);
  const bad = results.filter(([, ok]) => !ok).map(([w]) => KEY_LABEL[w]);
  $("#keysays").className = "says " + (bad.length ? "bad" : "good");
  $("#keysays").textContent = bad.length ? `Not working: ${bad.join(", ")}.` : "All three work.";
  $("#keytestall").disabled = false;
};
$("#gamesave").onclick = async () => {
  try {
    await post("/api/settings", { game_repo: $("#gamerepo").value, game_branch: $("#gamebranch").value, game_path: $("#gamepath").value });
    keySay("game", "Destination saved.", "good");
    await paintKeys();
  } catch (e) { keySay("game", e.message, "bad"); }
};

async function credits() {
  try {
    const body = await ask("/api/credits");
    $("#credits").textContent = body.credits == null ? "no key" : `${body.credits} CR`;
  } catch {
    $("#credits").textContent = "no key";
  }
}

async function where() {
  try {
    const s = await ask("/api/state");
    $("#where").textContent = `${s.version} · ${s.transport}${s.linked ? "" : " · local only"}`;
    $("#where").title = `data: ${s.data}`;
  } catch {
    $("#where").textContent = "stopped";
  }
}

async function syncNow() {
  $("#sync").disabled = true;
  say("Syncing.");
  try {
    const up = await post("/api/sync/push");
    if (up.error) throw new Error(up.error);
    const down = await post("/api/sync/pull");
    if (down.error) throw new Error(down.error);
    state.lastSync = down.forced
      ? `Took ${down.forced_by || "another laptop"}'s library whole: ${down.applied.length} received, ${down.replaced.length} of this laptop's own moved aside (data/.replaced).`
      : `Last sync: sent ${up.pushed.length}, received ${down.applied.length}.`;
    say(state.lastSync, "good");
    await reload(down.applied.filter((p) => p.startsWith("sprites/")).map((p) => p.slice(8, -5)));
  } catch (e) {
    state.lastSync = `Last sync failed: ${e.message}`;
    say(state.lastSync, "bad");
    paintSyncLine();
  }
  $("#sync").disabled = false;
}

// ---------------------------------------------------------------- wiring
document.querySelectorAll(".ribbon").forEach((b) => { b.onclick = () => showRibbon(b.dataset.ribbon); });

document.querySelectorAll(".mode").forEach((b) => {
  b.onclick = () => {
    state.mode = b.dataset.mode;
    if (state.mode === "unit" && !$("#prompt").value.trim()) {
      $("#unitname").value = $("#unitname").value || SEED.unit;
      $("#prompt").value = SEED.prompt;
      $("#notes").value = SEED.notes;
      $("#detail").value = 2;
      $("#colours").value = 24;
      $("#outline").value = 1;
      if (!stateRows().length) SEED.states.forEach(addStateRow);
    }
    $("#presetname").hidden = true;
    if (state.mode === "preset") { state.preset = currentPreset(); loadPreset(state.preset); }
    paintComposer();
  };
});
["height", "detail", "size", "quality", "colours", "outline"].forEach((id) => {
  $(`#${id}`).oninput = paintComposer;
});
["anchorpick", "anchorquality", "versions"].forEach((id) => { $(`#${id}`).onchange = paintComposer; });
["recolours", "reoutline"].forEach((id) => { $(`#${id}`).oninput = paintRetune; });
$("#presetpick").onchange = () => { state.preset = currentPreset(); loadPreset(state.preset); paintComposer(); };
$("#refid").oninput = paintComposer;
$("#extract").onclick = runExtract;

$("#addstate").onclick = () => { addStateRow().querySelector(".sname").focus(); paintComposer(); };
DRAW.onclick = draw;
$("#fillout").onclick = fillOut;
$("#prompt").onkeydown = (e) => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) draw(); };
$("#prompt").oninput = paintComposer;
$("#credits").onclick = credits;
$("#clearreference").onclick = () => { state.reference = null; paintComposer(); };

$("#savepreset").onclick = () => {
  $("#presetname").hidden = false;
  $("#presetnamein").value = state.mode === "preset" && state.preset && !state.preset.transient ? state.preset.name : "";
  $("#presetnamein").focus();
};
$("#presetnamecancel").onclick = () => { $("#presetname").hidden = true; };
async function savePresetNow() {
  const name = $("#presetnamein").value.trim();
  if (!name) return say("Give the preset a name.", "bad");
  try {
    const body = await savePresetFromTab(name);
    $("#presetname").hidden = true;
    if (state.transient && state.mode === "preset") state.transient = null;
    await reload();
    $("#presetpick").value = body.preset.slug;
    state.preset = currentPreset();
    paintComposer();
    say(`Saved “${name}” — it is under the preset tab on every device.`, "good");
  } catch (e) {
    say(e.message, "bad");
  }
}
$("#presetnamesave").onclick = savePresetNow;
$("#presetnamein").onkeydown = (e) => { if (e.key === "Enter") savePresetNow(); };

$("#droppreset").onclick = async () => {
  const p = state.preset;
  if (!p || p.builtin) return;
  try {
    await post("/api/presets/delete", { slug: p.slug });
    await reload();
    say(`Deleted “${p.name}”.`, "good");
  } catch (e) {
    say(e.message, "bad");
  }
};

$("#rows").onclick = (e) => {
  const tile = e.target.closest(".tile");
  if (tile) openSheet(tile.dataset.id);
};
$("#rows").onkeydown = (e) => {
  const tile = e.target.closest(".tile");
  if (tile && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); openSheet(tile.dataset.id); }
};
$("#search").oninput = () => paintGallery();
$("#unitlinks").onclick = (e) => {
  const a = e.target.closest(".unitlink");
  if (!a) return;
  e.preventDefault();
  const target = document.getElementById(a.getAttribute("href").slice(1));
  if (target) target.scrollIntoView({ behavior: "smooth", block: "start" });
};

$("#close").onclick = closeSheet;
$("#sheet").onclick = (e) => { if (e.target === $("#sheet")) closeSheet(); };
document.onkeydown = (e) => {
  if (e.key !== "Escape") return;
  if (!$("#sheet").hidden) closeSheet();
  if (!$("#keysheet").hidden) $("#keysheet").hidden = true;
};

$("#usestyle").onclick = () => {
  state.reference = state.open;
  state.mode = "sprite";
  $("#referencename").textContent = (state.open.state || state.open.prompt).slice(0, 40);
  closeSheet();
  showRibbon("spritelab");
  paintComposer();
  $("#prompt").focus();
  say("The next sprite matches that palette and outline. Its facing comes from the wording.");
};

$("#usepreset").onclick = async () => {
  const sprite = state.open;
  try {
    const got = await ask(`/api/preset-from?id=${encodeURIComponent(sprite.id)}`);
    state.transient = { ...got.preset, slug: "unsaved" };
    closeSheet();
    showRibbon("spritelab");
    state.mode = "preset";
    paintPresetPick();
    $("#presetpick").value = "unsaved";
    state.preset = currentPreset();
    loadPreset(state.preset);
    paintComposer();
    say(`Loaded everything ${sprite.unit ? `the unit ${sprite.unit}` : "that sprite"} was made with. Change what you like, then Draw — or Save to presets.`, "good");
  } catch (e) {
    say(e.message, "bad");
  }
};

$("#makeanchor").onclick = async () => {
  const wanted = state.open.anchor ? "" : state.open.id;
  try {
    await post("/api/anchor", { id: wanted });
    closeSheet();
    await reload();
    say(wanted ? "Anchor set. Every unit can be matched to it." : "Anchor cleared.", "good");
  } catch (e) {
    say(e.message, "bad");
  }
};

$("#doretune").onclick = async () => {
  const sprite = state.open;
  $("#doretune").disabled = true;
  try {
    const wanted = { id: sprite.id, max_colours: +$("#recolours").value, outline_thickness: +$("#reoutline").value };
    if (sprite.edited) {
      if (!(window.confirm && window.confirm("This sprite has hand edits. Retune throws them away — go on?"))) { $("#doretune").disabled = false; return; }
      wanted.discard_edits = true;
    }
    await post("/api/retune", wanted);
    await reload();
    openSheet(sprite.id);
    say("Retuned. That one was free.", "good");
  } catch (e) {
    say(e.message, "bad");
    $("#doretune").disabled = false;
  }
};

$("#editone").onclick = async () => {
  const sprite = state.open;
  const siblings = state.sprites.filter((s) => sprite.unit && s.unit === sprite.unit);
  closeSheet();
  try {
    await Editor.open(sprite.id, siblings, async () => { await reload([sprite.id]); });
  } catch (e) {
    say(e.message, "bad");
  }
};

// ---------------------------------------------------------------- transform: an instruction against a sprite
function paintTransformCost() {
  const m = $("#tmethod").value, n = +$("#tcount").value || 1, q = $("#tquality").value;
  $("#tcost").textContent = m === "animate" ? "20 CR" : `${(q === "epic" ? 2 : 6) * Math.min(n, 6)} CR`;
  $("#tcount").title = m === "animate" ? "frames (2–8)" : "variants (1–6)";
  $("#tquality").hidden = m === "animate";
  $("#transformreplace").hidden = m === "animate";           // a strip cannot take a still's place
}
$("#variantsinstr").onclick = () => {
  const sprite = state.open;
  const derived = (sprite.variants_plan || {}).states.filter((x) => x.source && !x.source.startsWith("rotate:"));
  $("#variantlines").innerHTML = derived.map((st) => `
    <div class="row variantline" data-name="${esc(st.name)}"><label>${esc(st.name)}</label>
      <input type="text" spellcheck="false" class="wide" value="${esc(st.line || "")}" placeholder="from ${esc(st.source)}"></div>`).join("");
  $("#variantgocost").textContent = $("#variantscost").textContent;
  $("#variantpanel").hidden = false;
  $("#rename").hidden = true; $("#transform").hidden = true;
};
$("#variantcancel").onclick = () => { $("#variantpanel").hidden = true; };
$("#variantgo").onclick = () => {
  const lines = Object.fromEntries([...document.querySelectorAll("#variantlines .variantline")].map((d) => [d.dataset.name, d.querySelector("input").value]));
  createVariants(lines);
};
$("#variantsbtn").onclick = () => createVariants(null);

async function createVariants(lines) {
  const sprite = state.open;
  $("#variantsbtn").disabled = true; $("#variantgo").disabled = true;
  try {
    const started = await post("/api/variants", lines ? { id: sprite.id, lines } : { id: sprite.id });
    closeSheet();
    showRibbon("spritelab");
    paintProgress(started);
    say(`Creating ${started.steps.length} variants of ${sprite.unit || "the unit"} from this ${sprite.state || "sprite"} — ${started.cost} CR.`);
    clearInterval(state.poll);
    state.poll = setInterval(async () => {
      let job;
      try { job = await ask(`/api/job?id=${encodeURIComponent(started.id)}`); } catch { return; }
      paintProgress(job);
      if (job.credits_remaining != null) $("#credits").textContent = `${job.credits_remaining} CR`;
      if (!job.done) return;
      clearInterval(state.poll);
      await reload(job.steps.filter((s) => s.id).map((s) => s.id));
      if (job.error) say(job.error, "bad");
      else { say(`${sprite.unit || "The unit"} is complete — under View.`, "good"); showRibbon("view"); }
    }, 2000);
  } catch (e) {
    say(e.message, "bad");
  }
  $("#variantsbtn").disabled = false; $("#variantgo").disabled = false;
}

$("#renamebtn").onclick = () => {
  const s = state.open;
  $("#rename").hidden = false;
  $("#rnstate").value = s.state || "";
  $("#rnunit").value = s.unit || "";
  $("#rnstate").focus();
};
$("#renamecancel").onclick = () => { $("#rename").hidden = true; };
$("#renamego").onclick = async () => {
  const sprite = state.open;
  $("#renamego").disabled = true;
  try {
    const done = await post("/api/sprite/rename", { id: sprite.id, state: $("#rnstate").value, unit: $("#rnunit").value });
    closeSheet();
    await reload([done.sprite.id]);
    say(`Now ${done.sprite.unit ? `${done.sprite.unit} · ` : ""}${done.sprite.state}.`, "good");
  } catch (e) { say(e.message, "bad"); }
  $("#renamego").disabled = false;
};

$("#transformbtn").onclick = () => {
  const s = state.open;
  $("#transform").hidden = false;
  $("#tstate").value = s.state ? (s.state.includes("idle") ? s.state.replace("idle", "attack") : `${s.state}_x`) : "front_attack";
  if (!$("#tinstruction").value.trim()) $("#tinstruction").value = "Change pose: ";
  paintTransformCost();
  $("#tinstruction").focus();
};
["tmethod", "tcount", "tquality"].forEach((id) => { $(`#${id}`).onchange = paintTransformCost; });
$("#transformcancel").onclick = () => { $("#transform").hidden = true; };
async function runTransform(replace) {
  const sprite = state.open;
  const body = { id: sprite.id, instruction: $("#tinstruction").value, method: $("#tmethod").value,
                 state: replace ? sprite.state : $("#tstate").value, frames: +$("#tcount").value,
                 variants: replace ? 1 : +$("#tcount").value, quality: $("#tquality").value, replace };
  $("#transformgo").disabled = true; $("#transformreplace").disabled = true;
  try {
    const started = await post("/api/transform", body);
    closeSheet();
    showRibbon("spritelab");
    paintProgress(started);
    say(replace
      ? `${body.method} on ${sprite.state} — ${started.cost} CR. The result takes the name ${sprite.state}; this one becomes ${sprite.state}_v2.`
      : `${body.method} on ${sprite.state || "the sprite"} — ${started.cost} CR. Results land under ${sprite.unit || "Other"} as ${body.state}.`);
    clearInterval(state.poll);
    state.poll = setInterval(async () => {
      let job;
      try { job = await ask(`/api/job?id=${encodeURIComponent(started.id)}`); } catch { return; }
      paintProgress(job);
      if (!job.done) return;
      clearInterval(state.poll);
      const ids = (job.steps[0] || {}).ids || [];
      await reload(ids);
      if (job.error) say(job.error, "bad");
      else { say(`${ids.length} result${ids.length === 1 ? "" : "s"} under View.${job.credits_remaining != null ? ` ${job.credits_remaining} CR left.` : ""}`, "good"); showRibbon("view"); }
    }, 2000);
  } catch (e) {
    say(e.message, "bad");
  }
  $("#transformgo").disabled = false; $("#transformreplace").disabled = false;
}
$("#transformgo").onclick = () => runTransform(false);
$("#transformreplace").onclick = () => runTransform(true);

$("#listroutes").onclick = async () => {
  $("#routesout").textContent = " looking…";
  try {
    const r = await ask("/api/spritelab/routes");
    $("#routesout").innerHTML = `<br>${r.count} routes:<br>` + r.routes.map((x) => `<code>${esc(x.method)} ${esc(x.path)}</code> ${esc(x.summary || "")}`).join("<br>");
  } catch (e) { $("#routesout").textContent = ` ${e.message}`; }
};


$("#cropone").onclick = async () => {
  const sprite = state.open;
  $("#cropone").disabled = true;
  try {
    const done = await post("/api/crop", { id: sprite.id });
    await reload([sprite.id]);
    openSheet(sprite.id);
    say(done.cropped.length ? `Cropped to ${done.cropped[0].side} square.` : done.skipped[0].why,
        done.cropped.length ? "good" : "bad");
  } catch (e) {
    say(e.message, "bad");
  }
  $("#cropone").disabled = false;
};

$("#dropsprite").onclick = async () => {
  if (!state.open) return;
  $("#dropsprite").disabled = true;
  try {
    await post("/api/sprite/delete", { id: state.open.id });
    closeSheet();
    await reload();
    say("Deleted. Other devices drop it on their next sync.", "good");
  } catch (e) {
    say(e.message, "bad");
  }
  $("#dropsprite").disabled = false;
};

// ---------------------------------------------------------------- the game
let gameUnit = "", gameBatch = "", gameVersion = "";

// ---------------------------------------------------------------- panels dock under the version they concern
function dock(id, unit, batch, version) {
  const panel = $(`#${id}`);
  for (const other of ["gamecheck", "regen", "redo"]) if (other !== id) $(`#${other}`).hidden = true;
  const rows = [...document.querySelectorAll(".version")].filter((v) => v.dataset.unit === unit);
  const target = rows.find((v) => v.dataset.batch === (batch || "") && v.dataset.version === (version || ""))
    || rows[0] || document.querySelector(`.unitrow h3#row-${CSS.escape(slug(unit))}`)?.parentElement;
  (target || $("#panels")).appendChild(panel);
  panel.hidden = false;
  if (panel.scrollIntoView) panel.scrollIntoView({ behavior: "smooth", block: "nearest" });
}

// ---------------------------------------------------------------- regenerate: edit the words, delete, redraw
let redoPlan = null;

function paintRedoCost() {
  if (!redoPlan) return;
  const q = $("#redoquality").value;
  const rotated = redoPlan.states.filter((s) => (s.source || "").startsWith("rotate:"));
  const eight = rotated.some((s) => s.source.length === 9);
  const worded = redoPlan.states.filter((s) => !s.source).length;
  const merged = redoPlan.states.filter((s) => s.source && !s.source.startsWith("rotate:")).length;
  const first = rotated.length ? (eight ? { epic: 6, mythic: 16 } : { epic: 4, mythic: 12 })[q] : ({ epic: 1, mythic: 6 })[q] * worded;
  $("#redocost").textContent = `${first + merged * (q === "epic" ? 2 : 6)} CR`;
}

async function redoOpen(unit, batch, version) {
  dock("redo", unit, batch, version);
  $("#redosays").textContent = `Reading what ${unit} was drawn from…`;
  $("#redolines").innerHTML = "";
  try {
    redoPlan = await ask(`/api/version/plan?unit=${encodeURIComponent(unit)}${batch ? `&batch=${encodeURIComponent(batch)}` : ""}${version ? `&version=${version}` : ""}`);
    $("#redosays").textContent = `${unit}: the description and the lines it was drawn from. Change what you like; the ${redoPlan.count} sprites of this version are deleted and the whole unit drawn again.`;
    $("#redoprompt").value = redoPlan.prompt || "";
    $("#redolines").innerHTML = redoPlan.states.filter((s) => s.source && !s.source.startsWith("rotate:") || (!s.source && s.line)).map((s) => `
      <div class="row redoline" data-name="${esc(s.name)}"><label>${esc(s.name)}</label>
        <input type="text" spellcheck="false" value="${esc(s.line || "")}" class="wide"></div>`).join("");
    $("#redoquality").value = redoPlan.quality || "epic";
    paintRedoCost();
  } catch (e) { $("#redosays").textContent = e.message; }
}
$("#redoquality").onchange = paintRedoCost;
$("#redocancel").onclick = () => { $("#redo").hidden = true; };
$("#redogo").onclick = async () => {
  if (!redoPlan) return;
  if (window.confirm && !window.confirm(`Delete the ${redoPlan.count} sprites of this version of ${redoPlan.unit} and draw it again?`)) return;
  const lines = Object.fromEntries([...document.querySelectorAll("#redolines .redoline")].map((d) => [d.dataset.name, d.querySelector("input").value]));
  const states = redoPlan.states.map((s) => ({ ...s, line: s.name in lines ? lines[s.name] : s.line }));
  const body = { unit: redoPlan.unit, batch: redoPlan.batch, version: redoPlan.version, prompt: $("#redoprompt").value, states,
                 anchor_quality: $("#redoquality").value, ...redoPlan.shared };
  $("#redogo").disabled = true;
  try {
    const started = await post("/api/version/regenerate-all", body);
    $("#redo").hidden = true;
    showRibbon("spritelab");
    paintProgress(started);
    say(`${redoPlan.unit}: ${started.replaced} deleted, drawing again — ${started.cost} CR.`);
    clearInterval(state.poll);
    state.poll = setInterval(async () => {
      let job;
      try { job = await ask(`/api/job?id=${encodeURIComponent(started.id)}`); } catch { return; }
      paintProgress(job);
      if (job.credits_remaining != null) $("#credits").textContent = `${job.credits_remaining} CR`;
      if (!job.done) return;
      clearInterval(state.poll);
      await reload(job.steps.filter((s) => s.id).map((s) => s.id));
      if (job.error) say(job.error, "bad");
      else { say(`${redoPlan.unit} drawn again — under View.`, "good"); showRibbon("view"); }
    }, 2000);
  } catch (e) { say(e.message, "bad"); }
  $("#redogo").disabled = false;
};

// ---------------------------------------------------------------- regenerate missing
let regenTarget = { unit: "", batch: "", version: "" };

function paintRegenCost() {
  const n = document.querySelectorAll("#regenitems .regenitem").length;
  const q = $("#regenquality").value;
  $("#regencost").textContent = n ? `${n * (q === "epic" ? 2 : 6)} CR` : "";
  $("#regengo").disabled = !n;
}

async function regenOpen(unit, batch, version) {
  regenTarget = { unit, batch, version };
  dock("regen", unit, batch, version);
  $("#regensays").textContent = `Looking at what ${unit} is missing…`;
  $("#regenitems").innerHTML = "";
  try {
    const r = await ask(`/api/version/missing?unit=${encodeURIComponent(unit)}${batch ? `&batch=${encodeURIComponent(batch)}` : ""}${version ? `&version=${version}` : ""}`);
    if (!r.missing.length) {
      $("#regensays").textContent = r.have.length ? `${unit} has all ten.` : `${unit} has nothing to start from.`;
      paintRegenCost();
      return;
    }
    $("#regensays").textContent = `${r.missing.length} missing. Each is merged from the sprite chosen for it with the instruction below — change either.`;
    $("#regenitems").innerHTML = r.missing.map((m, i) => `
      <div class="regenitem" data-state="${esc(m.state)}">
        <div class="row"><b class="rstate">${esc(m.state)}</b>
          <label class="tight">from</label>
          <select class="rsource">${m.alternatives.map((a) => `<option value="${esc(a.id)}"${a.id === m.source_id ? " selected" : ""}>${esc(a.state)}</option>`).join("")}</select>
          <button type="button" class="link rdrop">skip</button></div>
        <textarea class="rinstruction" rows="2" spellcheck="false">${esc(m.instruction)}</textarea>
      </div>`).join("");
    document.querySelectorAll("#regenitems .rdrop").forEach((b) => { b.onclick = () => { b.closest(".regenitem").remove(); paintRegenCost(); }; });
    paintRegenCost();
  } catch (e) {
    $("#regensays").textContent = e.message;
  }
}
$("#regenquality").onchange = paintRegenCost;
$("#regencancel").onclick = () => { $("#regen").hidden = true; };
$("#regengo").onclick = async () => {
  const items = [...document.querySelectorAll("#regenitems .regenitem")].map((d) => ({
    state: d.dataset.state, source_id: d.querySelector(".rsource").value, instruction: d.querySelector(".rinstruction").value,
  }));
  $("#regengo").disabled = true;
  try {
    const started = await post("/api/version/regenerate", { unit: regenTarget.unit, quality: $("#regenquality").value, items });
    $("#regen").hidden = true;
    showRibbon("spritelab");
    paintProgress(started);
    say(`Regenerating ${items.length} for ${regenTarget.unit} — ${started.cost} CR.`);
    clearInterval(state.poll);
    state.poll = setInterval(async () => {
      let job;
      try { job = await ask(`/api/job?id=${encodeURIComponent(started.id)}`); } catch { return; }
      paintProgress(job);
      if (!job.done) return;
      clearInterval(state.poll);
      await reload(job.steps.filter((s) => s.id).map((s) => s.id));
      if (job.error) say(job.error, "bad");
      else { say(`${regenTarget.unit}: ${job.steps.filter((s) => s.id).length} regenerated — under View.`, "good"); showRibbon("view"); }
    }, 2000);
  } catch (e) { say(e.message, "bad"); $("#regengo").disabled = false; }
};

async function gameCheck(unit, batch = "", version = "") {
  gameUnit = unit; gameBatch = batch; gameVersion = version;
  dock("gamecheck", unit, batch, version);
  $("#gamesays").textContent = `Checking ${unit}${batch ? " (this version)" : ""} against the game…`;
  $("#gamefacts").innerHTML = "";
  $("#gamepush").disabled = true;
  try {
    const c = await ask(`/api/game/check?unit=${encodeURIComponent(unit)}${batch ? `&batch=${encodeURIComponent(batch)}` : ""}${version ? `&version=${version}` : ""}`);
    const facts = [];
    facts.push(`destination: ${c.repo} · ${c.branch} · ${c.path}/${unit}/`);
    if (c.ids_known) facts.push(`${c.ids_known} blueprint ids known`);
    if (c.sheets && c.sheets.length) facts.push(`sheets: ${c.sheets.map((sh) => sh.stand_in ? `${sh.filename} (${sh.stand_in} standing in)` : sh.filename).join(", ")} — cell ${c.cell}×${c.cell}`);
    if (c.missing && c.missing.length) facts.push(`not drawn yet: ${c.missing.join(", ")} (the game shows what it has)`);
    if (c.left_out && c.left_out.length) facts.push(`left out: ${c.left_out.join("; ")}`);
    if (c.in_manifest !== undefined) facts.push(c.in_manifest ? "already in manifest.json" : "new to manifest.json — it will be added");
    $("#gamefacts").innerHTML = facts.map((f) => `<li>${esc(f)}</li>`).join("");
    if (c.problems.length) {
      $("#gamesays").textContent = c.problems.join(". ");
      $("#gamesays").className = "says bad";
    } else {
      $("#gamesays").textContent = `${unit} is ready.`;
      $("#gamesays").className = "says good";
      $("#gamepush").disabled = false;
    }
  } catch (e) {
    $("#gamesays").textContent = e.message;
    $("#gamesays").className = "says bad";
  }
}

$("#gamepush").onclick = async () => {
  $("#gamepush").disabled = true;
  $("#gamesays").textContent = `Pushing ${gameUnit}…`;
  $("#gamesays").className = "says";
  try {
    const done = await post("/api/game/push", { unit: gameUnit, batch: gameBatch || undefined, version: gameVersion ? +gameVersion : undefined });
    $("#gamesays").innerHTML = `Pushed ${done.pushed.length} sheet${done.pushed.length === 1 ? "" : "s"} at ${done.cell}×${done.cell}`
      + `${done.manifest_added ? ", and added the id to manifest.json" : ""}. Reload the game. `
      + `<a href="${esc(done.folder_url)}" target="_blank" rel="noopener">See the folder</a>`;
    $("#gamesays").className = "says good";
  } catch (e) {
    $("#gamesays").textContent = e.message;
    $("#gamesays").className = "says bad";
    $("#gamepush").disabled = false;
  }
};
$("#gamecancel").onclick = () => { $("#gamecheck").hidden = true; };

// ---------------------------------------------------------------- finding what went missing
function viewSay(text, kind) { say(text, kind); }

$("#openfolder").onclick = async () => {
  try {
    const done = await post("/api/open-folder", {});
    viewSay(done.opened ? `Opened ${done.folder}.` : `${done.folder} — ${done.why}`, done.opened ? "good" : "bad");
  } catch (e) { viewSay(e.message, "bad"); }
};

async function findSprites() {
  $("#findsprites").disabled = true;
  $("#strays").innerHTML = "";
  try {
    const found = await ask("/api/find");
    const lines = [`Looked. ${found.here} record${found.here === 1 ? "" : "s"} in ${found.folder}.`];
    if (!found.elsewhere.length) lines.push("No sprites folder anywhere else on this machine.");
    viewSay(lines.join(" "), found.elsewhere.length ? "" : "good");
    $("#strays").innerHTML = found.elsewhere.map((f) => `
      <div class="stray"><span>${f.records} record${f.records === 1 ? "" : "s"} in <code>${esc(f.folder)}</code></span>
        <button type="button" class="ghost adopt" data-folder="${esc(f.folder)}">Adopt</button></div>`).join("");
    document.querySelectorAll(".adopt").forEach((b) => {
      b.onclick = async () => {
        b.disabled = true;
        try {
          const done = await post("/api/adopt", { folder: b.dataset.folder });
          await reload();
          viewSay(`Adopted ${done.adopted}${done.already_here ? `, ${done.already_here} already here` : ""}. Press Sync to push them.`, "good");
        } catch (e) { viewSay(e.message, "bad"); b.disabled = false; }
      };
    });
  } catch (e) { viewSay(e.message, "bad"); }
  $("#findsprites").disabled = false;
}
$("#findsprites").onclick = findSprites;

$("#importfiles").onchange = async () => {
  const files = [...$("#importfiles").files];
  if (!files.length) return;
  viewSay(`Reading ${files.length} file${files.length === 1 ? "" : "s"}.`);
  const read = (file) => new Promise((resolve, reject) => {
    const r = new FileReader();
    r.onload = () => resolve({ name: file.name, b64: String(r.result).split(",", 2)[1] || "" });
    r.onerror = () => reject(new Error(`could not read ${file.name}`));
    r.readAsDataURL(file);
  });
  try {
    const done = await post("/api/import", { files: await Promise.all(files.map(read)) });
    await reload(done.sprites.map((s) => s.id));
    viewSay(`Imported ${done.sprites.length}.${done.refused.length ? ` Not PNG: ${done.refused.join(", ")}.` : ""}`, "good");
  } catch (e) { viewSay(e.message, "bad"); }
  $("#importfiles").value = "";
};

$("#fetchids").onclick = () => { $("#fetchrow").hidden = !$("#fetchrow").hidden; if (!$("#fetchrow").hidden) $("#fetchin").focus(); };
// the bookmarklet: run on SpriteLab's history page, it opens this app with the cards in the URL
function bookmarkletHref() {
  const code = `(()=>{const c=[...document.querySelectorAll('.history-card')].map(d=>({id:d.dataset.key,`
    + `kind:d.classList.contains('is-rotation')?'rotation':d.classList.contains('is-animation')?'animation':'sprite',`
    + `prompt:((d.querySelector('.history-card-prompt')||{}).textContent||'').trim(),`
    + `time:((d.querySelector('.history-card-time')||{}).textContent||'').trim()})).filter(x=>x.id);`
    + `if(!c.length){alert('No SpriteLab history cards on this page — open your history first.');return;}`
    + `window.open(${JSON.stringify(location.origin)}+'/#import='+encodeURIComponent(btoa(unescape(encodeURIComponent(JSON.stringify(c))))),'_blank');})();`;
  return "javascript:" + code;
}
$("#bookmarklet").href = bookmarkletHref();
$("#bookmarklet").onclick = (e) => { e.preventDefault(); say("Drag it to the bookmarks bar rather than clicking it here; it runs on SpriteLab's page."); };

async function importFromHash() {
  const m = /[#&]import=([^&]+)/.exec(location.hash || "");
  if (!m) return false;
  history.replaceState(null, "", location.pathname);
  let text = "";
  try { text = decodeURIComponent(escape(atob(decodeURIComponent(m[1])))); } catch { return false; }
  showRibbon("view");
  $("#histrow").hidden = false;
  $("#histin").value = text;
  $("#histparse").click();
  return true;
}

$("#histbtn").onclick = () => { $("#histrow").hidden = !$("#histrow").hidden; if (!$("#histrow").hidden) $("#histin").focus(); };
$("#histparse").onclick = async () => {
  try {
    const got = await post("/api/history/parse", { text: $("#histin").value });
    const rots = got.cards.filter((c) => c.kind === "rotation");
    if (!rots.length) { $("#histcards").innerHTML = `<p class="hint">No rotations found in that (${got.cards.length} other card${got.cards.length === 1 ? "" : "s"}).</p>`; $("#histgorow").hidden = true; return; }
    const guess = (p) => (p.match(/\b(?:imp|ram|knight|soldier|archer|shambler|bloater|mother|golem|plate)\b/i) || [""])[0];
    $("#histcards").innerHTML = rots.map((c) => `
      <div class="row histcard" data-id="${esc(c.id)}">
        <input type="checkbox" class="hpick"${c.known ? "" : " checked"}>
        <input type="text" class="hunit seedin" spellcheck="false" placeholder="unit" value="${esc(guess(c.prompt))}">
        <span class="hint">${c.known ? "<b>already here</b> · " : ""}${esc(c.time)} · ${esc(c.prompt.slice(0, 90))}${c.prompt.length > 90 ? "…" : ""}</span>
      </div>`).join("");
    $("#histgorow").hidden = false;
  } catch (e) { viewSay(e.message, "bad"); }
};
$("#histgo").onclick = async () => {
  const picked = [...document.querySelectorAll("#histcards .histcard")].filter((d) => d.querySelector(".hpick").checked)
    .map((d) => ({ id: d.dataset.id, unit: d.querySelector(".hunit").value.trim() }));
  const unnamed = picked.filter((p) => !p.unit);
  if (unnamed.length) return viewSay(`Name the unit for ${unnamed.length} of them (or untick).`, "bad");
  $("#histgo").disabled = true;
  let done = 0, ids = [];
  for (const p of picked) {
    viewSay(`Fetching ${p.unit} (${done + 1} of ${picked.length})…`);
    try {
      const r = await post("/api/fetch-rotation", { id: p.id, unit: p.unit, directions: $("#histdirs").value });
      ids = ids.concat(r.sprites.map((s) => s.id)); done += 1;
    } catch (e) { viewSay(`${p.unit}: ${e.message}`, "bad"); }
  }
  await reload(ids);
  viewSay(`${done} rotation${done === 1 ? "" : "s"} fetched as versions. Create variants on each attack_S for the idles.`, done ? "good" : "bad");
  $("#histgo").disabled = false;
};
$("#fetchrot").onclick = () => { $("#fetchrotrow").hidden = !$("#fetchrotrow").hidden; if (!$("#fetchrotrow").hidden) $("#fetchrotid").focus(); };
$("#fetchrotgo").onclick = async () => {
  const raw = $("#fetchrotid").value.trim();
  const id = (raw.match(/sprites\/([A-Za-z0-9_-]{4,80})/) || [])[1] || raw;      // a pasted link is fine too
  if (!id) return viewSay("Paste the rotation's id or its download link.", "bad");
  if (!$("#fetchrotunit").value.trim()) return viewSay("Name the unit it belongs to.", "bad");
  $("#fetchrotgo").disabled = true;
  try {
    const done = await post("/api/fetch-rotation", { id, unit: $("#fetchrotunit").value, directions: $("#fetchrotdirs").value });
    await reload(done.sprites.map((s) => s.id));
    viewSay(`${done.sprites.length} facings of ${done.unit} fetched as a version. Create variants on its attack_S for the idles.`, "good");
  } catch (e) { viewSay(e.message, "bad"); }
  $("#fetchrotgo").disabled = false;
};
$("#fetchgo").onclick = async () => {
  const ids = $("#fetchin").value.split(/[\s,]+/).filter(Boolean);
  if (!ids.length) return viewSay("Paste at least one id.", "bad");
  $("#fetchgo").disabled = true;
  try {
    const done = await post("/api/fetch", { ids });
    await reload(done.sprites.map((s) => s.id));
    viewSay(`Fetched ${done.sprites.length}.${done.failed.length ? ` Not: ${done.failed.map((f) => `${f.id} (${f.why})`).join("; ")}` : ""}`,
            done.failed.length ? "bad" : "good");
  } catch (e) { viewSay(e.message, "bad"); }
  $("#fetchgo").disabled = false;
};

$("#pushall").onclick = async () => {
  if (window.confirm && !window.confirm("Push every unit to the game? Each is checked first; the ones that cannot go are listed with the reason.")) return;
  $("#pushall").disabled = true;
  try {
    const started = await post("/api/game/push-all", {});
    showRibbon("spritelab");
    paintProgress(started);
    say(`Pushing ${started.steps.length} units…`);
    clearInterval(state.poll);
    state.poll = setInterval(async () => {
      let job;
      try { job = await ask(`/api/job?id=${encodeURIComponent(started.id)}`); } catch { return; }
      paintProgress(job);
      if (!job.done) return;
      clearInterval(state.poll);
      const went = job.steps.filter((s) => s.status.startsWith("pushed")), not = job.steps.filter((s) => !s.status.startsWith("pushed"));
      say(`${went.length} pushed${not.length ? `; ${not.length} not: ${not.map((s) => `${s.name} (${(s.error || "").slice(0, 60)})`).join("; ")}` : "."}`, not.length ? "bad" : "good");
      showRibbon("view");
    }, 2000);
  } catch (e) { say(e.message, "bad"); }
  $("#pushall").disabled = false;
};
$("#cropall").onclick = cropAll;
$("#exportfolder").onclick = () => exportAll("folder");
$("#zipall").onclick = () => exportAll("zip");

// ---------------------------------------------------------------- updating from the page
// The launcher installs releases at start; the page can only ask it to start again. So: check, then leave
// the flag and stop, then wait for whatever comes up on this port and reload onto it.
let updateReady = null;

async function checkUpdate() {
  $("#update").disabled = true;
  try {
    const u = await ask("/api/update-check");
    if (u.newer) {
      updateReady = u.latest;
      $("#update").textContent = `Restart to ${u.latest}`;
      say(`${u.latest} is on GitHub; this is ${u.installed}. Press again to restart onto it — the launcher pushes the data first.`, "good");
    } else {
      updateReady = null;
      say(`${u.installed} is the newest.`, "good");
    }
  } catch (e) {
    updateReady = null;
    say(e.message, "bad");
  }
  $("#update").disabled = false;
}

async function restartForUpdate() {
  $("#update").disabled = true;
  DRAW.disabled = true;
  try {
    await post("/api/restart", {});
  } catch (e) {
    say(e.message, "bad");
    $("#update").disabled = false;
    return;
  }
  say(`Restarting onto ${updateReady}. Pushing the data, fetching the release, starting again — the page reloads by itself.`);
  $("#where").textContent = "restarting…";
  let wentDown = false;
  const tick = setInterval(async () => {
    try {
      const r = await fetch("/health", { cache: "no-store" });
      if (!r.ok) throw new Error("not yet");
      if (wentDown) { clearInterval(tick); location.reload(); }
    } catch {
      wentDown = true;                                         // the old server is gone; keep asking
    }
  }, 1000);
  setTimeout(() => { clearInterval(tick); say("Still restarting after three minutes — check the launcher window.", "bad"); }, 180000);
}

$("#update").onclick = () => (updateReady ? restartForUpdate() : checkUpdate());
$("#sync").onclick = syncNow;
$("#forcepush").onclick = async () => {
  const n = state.sprites.length;
  if (window.confirm && !window.confirm(`Force push: this laptop's library (${n} sprites) replaces what is on GitHub, and every other laptop takes it whole the next time it starts — anything only they have is moved aside there. Go on?`)) return;
  $("#forcepush").disabled = true; $("#sync").disabled = true;
  say("Force pushing — every file, then the manifest.");
  try {
    const up = await post("/api/sync/push", { force: true });
    if (up.error) throw new Error(up.error);
    state.lastSync = `Force pushed ${up.pushed.length} files (epoch ${up.epoch}); ${up.removed.length} stray file${up.removed.length === 1 ? "" : "s"} removed from GitHub. Other laptops take it on their next start or Sync.`;
    say(state.lastSync, "good");
    paintSyncLine();
  } catch (e) { say(`Force push failed: ${e.message}`, "bad"); }
  $("#forcepush").disabled = false; $("#sync").disabled = false;
};
$("#stop").onclick = async () => {
  $("#stop").disabled = true;
  await fetch("/api/quit", { method: "POST" }).catch(() => {});
  say("Stopped. The launcher is pushing the data.");
  DRAW.disabled = true;
};

$("#keybtn").onclick = openKey;
$("#keyclose").onclick = () => { $("#keysheet").hidden = true; };
$("#syncsprites").onchange = async () => {
  try {
    const body = await post("/api/settings", { sync_sprites: $("#syncsprites").checked });
    $("#keysays").className = "says good";
    $("#keysays").textContent = body.sync_sprites
      ? `Sprites will travel${body.moved ? ` — ${body.moved} already here now travel too` : ""}. Press Sync to push them.`
      : "New sprites stay on this device.";
    await reload();
  } catch (e) {
    $("#keysays").textContent = e.message;
    $("#keysays").className = "says bad";
  }
};
$("#trustnet").onchange = async () => {
  const mode = $("#trustnet").checked ? "trust-network" : "verify";
  $("#keysays").className = "says";
  try {
    await post("/api/settings", { certificates: mode });
    $("#keysays").textContent = mode === "trust-network"
      ? "Not verifying certificates on this device. Save the key again to test the connection."
      : "Verifying certificates again.";
  } catch (e) {
    $("#keysays").textContent = e.message;
    $("#keysays").className = "says bad";
  }
};

// The heartbeat. When it stops, the server stops, and the launcher pushes the data — which is how closing
// this window means the same thing on a laptop and on the phone. Do not remove it.
setInterval(() => fetch("/api/ping").catch(() => {}), 30000);
setInterval(where, 60000);

Editor.wire();

(async () => {
  showRibbon("spritelab");
  window.addEventListener("hashchange", importFromHash);
  const body = await reload().catch((e) => { say(`The page could not load its sprites: ${e.message}`, "bad"); return {}; });
  state.preset = currentPreset();
  await where();
  if (body.keyed) credits(); else $("#credits").textContent = "no key";
  if (state.sprites.length && !body.keyed) showRibbon("view");
  await importFromHash();                                     // opened by the bookmarklet: the cards are in the URL
})();
