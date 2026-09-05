const $ = (s) => document.querySelector(s);
const esc = (t) => String(t ?? "").replace(/[<&>"]/g, (c) => ({ "<": "&lt;", "&": "&amp;", ">": "&gt;", '"': "&quot;" }[c]));

const SHADING = { 1: "1 · flat", 2: "2 · shaded", 3: "3 · rich" };
const state = { mode: "sprite", costs: {}, sprites: [], reference: null, open: null, busy: false };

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

// ---------------------------------------------------------------- the composer
function settings() {
  const shared = { mode: state.mode, prompt: $("#prompt").value, quality: $("#quality").value };
  if (state.mode === "sprite") {
    return {
      ...shared,
      height: +$("#height").value,
      detail: +$("#detail").value,
      direction: $("#direction").value,
      isometric: $("#isometric").checked,
      style_notes: $("#notes").value,
      style_reference_id: state.reference ? state.reference.spritelab_id : "",
    };
  }
  if (state.mode === "micro") {
    return { ...shared, size: +$("#size").value, detail: $("#microdetail").value, style_notes: $("#notes").value };
  }
  return { ...shared, grid: $("#grid").value, variance: $("#variance").value };
}

const HINTS = {
  sprite: "One sprite from a description. Height is exact; the width follows the subject.",
  micro: "An exact square icon, every pixel on the grid. Not resizable afterwards.",
  pack: "A whole grid of related sprites in one call — the cheapest sprite each.",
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
  $("#reference").hidden = !(state.reference && state.mode === "sprite");

  const each = (state.costs[state.mode] || {})[$("#quality").value];
  const perGrid = state.mode === "pack" ? " / grid" : "";
  $("#cost").textContent = each ? `${each} CR${perGrid}` : "";
}

// ---------------------------------------------------------------- the gallery
function paintGallery(freshIds = []) {
  const fresh = new Set(freshIds);
  $("#empty").hidden = state.sprites.length > 0;
  $("#grid-out").innerHTML = state.sprites.map((s) => `
    <figure class="tile checker${fresh.has(s.id) ? " fresh" : ""}" data-id="${esc(s.id)}" tabindex="0" role="button">
      <img src="/api/sprite.png?id=${encodeURIComponent(s.id)}" alt="${esc(s.prompt)}" loading="lazy">
      <figcaption>${esc(s.prompt)}</figcaption>
    </figure>`).join("");
}

async function reload(freshIds) {
  const body = await ask("/api/sprites");
  state.sprites = body.sprites || [];
  state.costs = Object.fromEntries(Object.entries(body.modes || {}).map(([m, d]) => [m, d.cost]));
  $("#keybtn").textContent = body.keyed ? `Key ${body.key}` : "Add key";
  paintGallery(freshIds);
  paintComposer();
  return body;
}

// ---------------------------------------------------------------- drawing
async function draw() {
  if (state.busy) return;
  if (!$("#prompt").value.trim()) return say("Say what to draw first.", "bad");
  state.busy = true;
  $("#draw").disabled = true;
  $("#fillout").disabled = true;
  say(state.mode === "pack" ? "Drawing the grid. This can take a minute." : "Drawing.");
  try {
    const made = await post("/api/generate", settings());
    const ids = (made.sprites || []).map((s) => s.id);
    await reload(ids);
    const left = made.credits_remaining;
    say(`${ids.length} sprite${ids.length === 1 ? "" : "s"} drawn.`
        + (left === null || left === undefined ? "" : ` ${left} CR left.`), "good");
    if (left !== null && left !== undefined) $("#credits").textContent = `${left} CR`;
  } catch (e) {
    say(e.message, "bad");
  } finally {
    state.busy = false;
    $("#draw").disabled = false;
    $("#fillout").disabled = false;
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
  ["Mode", (s) => s.mode],
  ["Made", (s) => `${ago(s.created_at)} on ${s.device || "?"}`],
  ["Cost", (s) => (s.cost === null || s.cost === undefined ? "" : `${s.cost} CR`)],
  ["Size", (s) => (s.settings || {}).size || (s.settings || {}).height || (s.settings || {}).grid || ""],
  ["Quality", (s) => (s.settings || {}).quality],
  ["Facing", (s) => (s.settings || {}).direction],
  ["Style", (s) => (s.settings || {}).style_notes],
  ["Matched", (s) => (s.settings || {}).style_reference_id],
  ["SpriteLab", (s) => s.spritelab_id],
];

function openSheet(id) {
  const sprite = state.sprites.find((s) => s.id === id);
  if (!sprite) return;
  state.open = sprite;
  $("#sheetimg").src = `/api/sprite.png?id=${encodeURIComponent(sprite.id)}`;
  $("#sheetimg").alt = sprite.prompt || "";
  $("#sheetprompt").textContent = sprite.prompt || "";
  $("#sheetfacts").innerHTML = FACTS
    .map(([label, read]) => [label, read(sprite)])
    .filter(([, value]) => value !== "" && value !== undefined && value !== null)
    .map(([label, value]) => `<dt>${label}</dt><dd>${esc(value)}</dd>`).join("");
  const link = $("#download");
  link.href = `/api/sprite.png?id=${encodeURIComponent(sprite.id)}`;
  link.download = `${slug(sprite.prompt)}.png`;
  $("#usestyle").hidden = !sprite.spritelab_id;
  $("#sheet").hidden = false;
}

function closeSheet() {
  $("#sheet").hidden = true;
  $("#sheetimg").removeAttribute("src");
  state.open = null;
}

// ---------------------------------------------------------------- the key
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
    $("#credits").textContent = body.credits === null || body.credits === undefined
      ? "no key" : `${body.credits} CR`;
  } catch {
    $("#credits").textContent = "no key";
  }
}

// ---------------------------------------------------------------- the delivery system's own controls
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
  b.onclick = () => { state.mode = b.dataset.mode; paintComposer(); };
});
["height", "detail", "size", "quality"].forEach((id) => { $(`#${id}`).oninput = paintComposer; });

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
  $("#referencename").textContent = state.open.prompt.slice(0, 40);
  closeSheet();
  paintComposer();
  $("#prompt").focus();
  say("The next sprite matches that palette and outline.");
};

$("#drop").onclick = async () => {
  if (!state.open) return;
  $("#drop").disabled = true;
  try {
    await post("/api/sprite/delete", { id: state.open.id });
    closeSheet();
    await reload();
    say("Deleted. Other devices drop it on their next sync.", "good");
  } catch (e) {
    say(e.message, "bad");
  }
  $("#drop").disabled = false;
};

$("#keybtn").onclick = openKey;
$("#keysave").onclick = () => saveKey($("#keyin").value);
$("#keyforget").onclick = () => saveKey("");
$("#keyclose").onclick = () => { $("#keysheet").hidden = true; };
$("#keyin").onkeydown = (e) => { if (e.key === "Enter") saveKey($("#keyin").value); };

// The heartbeat. When it stops, the server stops, and the launcher pushes the data — which is how closing
// this window means the same thing on a laptop and on the phone. Do not remove it.
setInterval(() => fetch("/api/ping").catch(() => {}), 30000);
setInterval(where, 60000);

(async () => {
  paintComposer();
  const body = await reload().catch(() => ({}));
  await where();
  if (body.keyed) credits(); else $("#credits").textContent = "no key";
})();
