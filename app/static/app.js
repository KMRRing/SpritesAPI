const $ = (s) => document.querySelector(s);
const esc = (t) => String(t ?? "").replace(/[<&>"]/g, (c) => ({ "<": "&lt;", "&": "&amp;", ">": "&gt;", '"': "&quot;" }[c]));

const SHADING = { 1: "1 · flat", 2: "2 · shaded", 3: "3 · rich" };
const FACINGS = ["front", "back", "left", "right", "top", "angled", "auto"];
const state = { mode: "sprite", costs: {}, sprites: [], units: [], anchor: null,
                reference: null, open: null, busy: false, poll: 0 };

// The recipe the game asked for, so the first unit is one button rather than a lot of typing.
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
}

// ---------------------------------------------------------------- settings the two shapes share
const colours = () => (+$("#colours").value || null);
const outline = () => (+$("#outline").value < 0 ? null : +$("#outline").value);

function shared() {
  return {
    height: +$("#height").value,
    detail: +$("#detail").value,
    max_colours: colours(),
    outline_thickness: outline(),
    style_notes: $("#notes").value,
  };
}

function settings() {
  const base = { mode: state.mode, prompt: $("#prompt").value, quality: $("#quality").value };
  if (state.mode === "sprite") {
    return { ...base, ...shared(), direction: $("#direction").value, isometric: $("#isometric").checked,
             style_reference_id: state.reference ? state.reference.spritelab_id : "" };
  }
  if (state.mode === "micro") {
    return { ...base, size: +$("#size").value, detail: $("#microdetail").value, style_notes: $("#notes").value };
  }
  return { ...base, grid: $("#grid").value, variance: $("#variance").value };
}

// ---------------------------------------------------------------- the unit builder
function stateRows() {
  return [...document.querySelectorAll("#staterows .staterow")].map((row) => ({
    name: row.querySelector(".sname").value,
    line: row.querySelector(".sline").value,
    direction: row.querySelector(".sdir").value,
  })).filter((s) => s.name.trim());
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
    <button type="button" class="link removestate" aria-label="Remove state">drop</button>
    <input class="sline" type="text" spellcheck="false" placeholder="what the sprite is doing"
           value="${esc(seed.line)}" aria-label="State line">`;
  row.querySelector(".removestate").onclick = () => { row.remove(); paintComposer(); };
  row.querySelector(".sname").oninput = paintComposer;
  $("#staterows").append(row);
  return row;
}

function unitPlan() {
  return { unit: $("#unitname").value, prompt: $("#prompt").value, states: stateRows(),
           anchor_id: $("#anchorpick").value, anchor_quality: $("#anchorquality").value, ...shared() };
}

function paintAnchorPick() {
  const current = $("#anchorpick").value;
  const usable = state.sprites.filter((s) => s.spritelab_id);
  $("#anchorpick").innerHTML = `<option value="">a new anchor from the first state</option>`
    + usable.map((s) => `<option value="${esc(s.spritelab_id)}">`
        + `${esc(s.anchor ? "★ " : "")}${esc(s.unit ? `${s.unit} · ` : "")}${esc((s.state || s.prompt).slice(0, 44))}`
        + `</option>`).join("");
  const preferred = state.anchor ? state.anchor.spritelab_id : "";
  $("#anchorpick").value = [...$("#anchorpick").options].some((o) => o.value === current)
    ? current : (preferred || "");
}

// ---------------------------------------------------------------- painting
const HINTS = {
  sprite: "One sprite from a description. Height is exact; the width follows the subject.",
  micro: "An exact square icon, every pixel on the grid. Not resizable afterwards.",
  pack: "A whole grid of related sprites in one call — the cheapest sprite each.",
  unit: "One description, a line per state. The first state is drawn, then the rest are matched to it.",
};

function paintComposer() {
  document.querySelectorAll(".mode").forEach((b) => {
    const on = b.dataset.mode === state.mode;
    b.classList.toggle("on", on);
    b.setAttribute("aria-selected", String(on));
  });
  document.querySelectorAll("[data-for]").forEach((row) => {
    row.hidden = !row.dataset.for.split(" ").includes(state.mode);
  });
  $("#modehint").textContent = HINTS[state.mode];
  $("#heightout").textContent = `${$("#height").value} px`;
  $("#detailout").textContent = SHADING[$("#detail").value];
  $("#sizeout").textContent = `${$("#size").value} × ${$("#size").value}`;
  $("#coloursout").textContent = colours() ? `${colours()} max` : "as it comes";
  $("#outlineout").textContent = outline() === null ? "as it comes"
    : (outline() === 0 ? "none" : `${outline()} px`);
  $("#reference").hidden = !(state.reference && state.mode === "sprite");
  $("#draw").textContent = state.mode === "unit" ? "Draw the unit " : "Draw it ";
  $("#draw").append($("#cost"));

  if (state.mode === "unit") {
    const rows = stateRows().length;
    const matched = $("#anchorpick").value;
    const anchorCost = matched ? 1 : ({ mythic: 6, epic: 1 })[$("#anchorquality").value];
    $("#cost").textContent = rows ? `${anchorCost + Math.max(0, rows - 1)} CR` : "";
    $("#facingnote").textContent = matched || rows > 1
      ? "Facing is dropped on every matched state — SpriteLab ignores direction when style_reference_id is "
        + "set, so a back view has to be carried by the wording."
      : "";
  } else {
    const each = (state.costs[state.mode] || {})[$("#quality").value];
    $("#cost").textContent = each ? `${each} CR${state.mode === "pack" ? " / grid" : ""}` : "";
    $("#facingnote").textContent = "";
  }
}

function paintGallery(freshIds = []) {
  const fresh = new Set(freshIds);
  $("#empty").hidden = state.sprites.length > 0;
  $("#tools").hidden = state.sprites.length === 0;
  document.querySelectorAll("[data-desktop]").forEach((b) => { b.hidden = state.transport === "ios"; });
  $("#unitbar").hidden = state.units.length === 0;
  $("#unitbar").innerHTML = state.units.map((u) => `
    <a class="chip" href="/api/unit.zip?unit=${encodeURIComponent(u.unit)}" download="${esc(u.unit)}.zip">
      ${esc(u.unit)} · ${u.count} ↓</a>`).join("");
  $("#grid-out").innerHTML = state.sprites.map((s) => `
    <figure class="tile checker${fresh.has(s.id) ? " fresh" : ""}" data-id="${esc(s.id)}" tabindex="0" role="button">
      <img src="/api/sprite.png?id=${encodeURIComponent(s.id)}" alt="${esc(s.prompt)}" loading="lazy">
      ${s.anchor ? '<span class="star" title="the style anchor">★</span>' : ""}
      <figcaption>${esc(s.unit ? `${s.unit}/${s.state}` : s.prompt)}</figcaption>
    </figure>`).join("");
}

async function reload(freshIds) {
  const body = await ask("/api/sprites");
  state.sprites = body.sprites || [];
  state.units = body.units || [];
  state.anchor = body.anchor || null;
  state.transport = body.transport || "";
  state.costs = Object.fromEntries(Object.entries(body.modes || {}).map(([m, d]) => [m, d.cost]));
  $("#keybtn").textContent = body.keyed ? `Key ${body.key}` : "Add key";
  $("#syncsprites").checked = !!(body.settings || {}).sync_sprites;
  $("#trustnet").checked = (body.settings || {}).certificates === "trust-network";
  paintGallery(freshIds);
  paintAnchorPick();
  paintComposer();
  return body;
}

// ---------------------------------------------------------------- drawing
function working(on) {
  state.busy = on;
  $("#draw").disabled = on;
  $("#fillout").disabled = on;
}

async function drawOne() {
  say(state.mode === "pack" ? "Drawing the grid. This can take a minute." : "Drawing.");
  const made = await post("/api/generate", settings());
  const ids = (made.sprites || []).map((s) => s.id);
  await reload(ids);
  const left = made.credits_remaining;
  say(`${ids.length} sprite${ids.length === 1 ? "" : "s"} drawn.`
      + (left == null ? "" : ` ${left} CR left.`), "good");
  if (left != null) $("#credits").textContent = `${left} CR`;
}

function paintProgress(job) {
  $("#progress").hidden = false;
  $("#progress").innerHTML = (job.steps || []).map((s) => `
    <li class="step ${esc(s.status)}">${esc(s.name)}${s.anchor ? " ★" : ""}
      <span class="meta">${esc(s.error || s.status)}</span></li>`).join("");
}

async function drawUnit() {
  const started = await post("/api/unit", unitPlan());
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
    else say(`${job.unit} drawn. Download it from the strip below.`, "good");
  }, 2000);
}

async function draw() {
  if (state.busy) return;
  if (!$("#prompt").value.trim()) return say("Say what to draw first.", "bad");
  working(true);
  try {
    if (state.mode === "unit") return await drawUnit();      // the poller releases the button
    await drawOne();
  } catch (e) {
    say(e.message, "bad");
  } finally {
    if (state.mode !== "unit") working(false);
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

// ---------------------------------------------------------------- one sprite
const FACTS = [
  ["Unit", (s) => (s.unit ? `${s.unit} / ${s.state || "?"}` : "")],
  ["Pixels", (s) => (s.width ? `${s.width} × ${s.height}` : "")],
  ["Made", (s) => `${ago(s.created_at)} on ${s.device || "?"}`],
  ["Cost", (s) => (s.cost == null ? "" : `${s.cost} CR`)],
  ["Quality", (s) => (s.settings || {}).quality],
  ["Facing", (s) => (s.settings || {}).direction],
  ["Colours", (s) => (s.settings || {}).max_colours],
  ["Outline", (s) => (s.settings || {}).outline_thickness],
  ["Matched", (s) => (s.settings || {}).style_reference_id],
  ["SpriteLab", (s) => s.spritelab_id],
  ["Synced", (s) => (s.travels ? "" : "this device only")],
  ["Cropped", (s) => (s.cropped ? "feet on the floor" : "")],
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
  $("#cropone").hidden = !!sprite.cropped;
  $("#makeanchor").textContent = sprite.anchor ? "Clear anchor" : "Make anchor";
  $("#doretune").disabled = !(sprite.spritelab_id && sprite.width);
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

// ---------------------------------------------------------------- the key and this device
function openKey() {
  $("#keyin").value = "";
  $("#keysays").textContent = "";
  $("#keysheet").hidden = false;
  $("#keyin").focus();
}

async function saveKey(value) {
  $("#keysays").className = "says";
  $("#keysays").textContent = value ? "Checking it." : "Forgetting it.";
  try {
    const body = await post("/api/key", { key: value });
    $("#keysays").textContent = body.keyed
      ? `Kept. ${body.credits ?? "?"} CR on the ${body.tier || "account"}.` : "Forgotten.";
    $("#keysays").className = "says good";
    await reload();
    await credits();
    if (body.keyed) setTimeout(() => { $("#keysheet").hidden = true; }, 900);
  } catch (e) {
    $("#keysays").textContent = e.message;
    $("#keysays").className = "says bad";
  }
}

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

$("#sync").onclick = async () => {
  $("#sync").disabled = true;
  say("Syncing.");
  try {
    const up = await post("/api/sync/push");
    const down = await post("/api/sync/pull");
    say(up.error || down.error || `Sent ${up.pushed.length}, received ${down.applied.length}.`,
        up.error || down.error ? "bad" : "good");
    await reload();
  } catch {
    say("Could not reach GitHub.", "bad");
  }
  $("#sync").disabled = false;
};

$("#stop").onclick = async () => {
  $("#stop").disabled = true;
  await fetch("/api/quit", { method: "POST" }).catch(() => {});
  say("Stopped. The launcher is pushing the data.");
  $("#draw").disabled = true;
};

// ---------------------------------------------------------------- wiring
document.querySelectorAll(".mode").forEach((b) => {
  b.onclick = () => {
    state.mode = b.dataset.mode;
    if (state.mode === "unit" && !$("#prompt").value.trim()) {
      $("#prompt").value = SEED.prompt;
      $("#notes").value = SEED.notes;
      $("#detail").value = 2;
      $("#colours").value = 24;
      $("#outline").value = 1;
      if (!stateRows().length) SEED.states.forEach(addStateRow);
    }
    paintComposer();
  };
});
["height", "detail", "size", "quality", "colours", "outline"].forEach((id) => {
  $(`#${id}`).oninput = paintComposer;
});
["anchorpick", "anchorquality"].forEach((id) => { $(`#${id}`).onchange = paintComposer; });
["recolours", "reoutline"].forEach((id) => { $(`#${id}`).oninput = paintRetune; });

$("#addstate").onclick = () => { addStateRow().querySelector(".sname").focus(); paintComposer(); };
$("#draw").onclick = draw;
$("#fillout").onclick = fillOut;
$("#prompt").onkeydown = (e) => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) draw(); };
$("#credits").onclick = credits;
$("#clearreference").onclick = () => { state.reference = null; paintComposer(); };

$("#grid-out").onclick = (e) => {
  const tile = e.target.closest(".tile");
  if (tile) openSheet(tile.dataset.id);
};
$("#grid-out").onkeydown = (e) => {
  const tile = e.target.closest(".tile");
  if (tile && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); openSheet(tile.dataset.id); }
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
  paintComposer();
  $("#prompt").focus();
  say("The next sprite matches that palette and outline. Its facing comes from the wording.");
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
    await post("/api/retune", { id: sprite.id, max_colours: +$("#recolours").value,
                                outline_thickness: +$("#reoutline").value });
    await reload();
    openSheet(sprite.id);
    say("Retuned. That one was free.", "good");
  } catch (e) {
    say(e.message, "bad");
    $("#doretune").disabled = false;
  }
};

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

$("#cropall").onclick = cropAll;
$("#exportfolder").onclick = () => exportAll("folder");
$("#zipall").onclick = () => exportAll("zip");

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

$("#keybtn").onclick = openKey;
$("#keysave").onclick = () => saveKey($("#keyin").value);
$("#keyforget").onclick = () => saveKey("");
$("#keyclose").onclick = () => { $("#keysheet").hidden = true; };
$("#keyin").onkeydown = (e) => { if (e.key === "Enter") saveKey($("#keyin").value); };
$("#syncsprites").onchange = async () => {
  await post("/api/settings", { sync_sprites: $("#syncsprites").checked }).catch(() => {});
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

(async () => {
  $("#unitname").value = SEED.unit;
  paintComposer();
  const body = await reload().catch(() => ({}));
  await where();
  if (body.keyed) credits(); else $("#credits").textContent = "no key";
})();
