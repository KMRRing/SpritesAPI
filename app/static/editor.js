// The editor. Everything that changes pixels goes through Pix (pixels.js); this file paints a document
// onto a canvas, turns pointer events into pixel coordinates, keeps the undo stack, and talks to the app.
// It survives an environment with no drawing context (the page test runs it under jsdom), so every paint
// is guarded and every tool works on the model whether or not it can be seen.

const Editor = (() => {
  const $ = (s) => document.querySelector(s);
  const el = { };
  const ed = {
    open: false, id: "", meta: null, doc: null, undo: [], redo: [], tool: "draw", size: 1, mirror: false,
    colour: [0, 0, 0, 255], zoom: 6, grid: true, dark: true, overlay: null, overlayAlpha: 0.4,
    drag: null, ctx: null, octx: null, pctx: null, dirty: false, onSaved: null,
    prevTool: "draw", binding: "",
    keys: { b: "draw", e: "erase", l: "line", r: "rect", g: "fill", i: "pick", x: "replace", h: "pan", m: "mirror" },
  };
  const TOOLS = ["draw", "erase", "line", "rect", "fill", "pick", "replace", "pan", "mirror"];
  const MAXUNDO = 60;

  // ---------------------------------------------------------------- painting
  function ctxOf(canvas) {
    try { return canvas.getContext("2d"); } catch { return null; }
  }

  function paint() {
    if (!ed.doc) return;
    const d = ed.doc;
    el.canvas.width = d.w; el.canvas.height = d.h;
    el.canvas.style.width = `${d.w * ed.zoom}px`; el.canvas.style.height = `${d.h * ed.zoom}px`;
    el.stage.style.width = `${d.w * ed.zoom}px`; el.stage.style.height = `${d.h * ed.zoom}px`;
    el.gridlines.style.backgroundSize = `${ed.zoom}px ${ed.zoom}px`;
    el.gridlines.hidden = !ed.grid || ed.zoom < 4;
    if (ed.ctx) {
      const img = ed.ctx.createImageData(d.w, d.h);
      img.data.set(d.data);
      ed.ctx.putImageData(img, 0, 0);
    }
    paintOverlay();
    el.info.textContent = `${d.w}×${d.h} · ${ed.zoom}×`;
    el.undoBtn.disabled = !ed.undo.length; el.redoBtn.disabled = !ed.redo.length;
    el.saveBtn.disabled = !ed.dirty;
    paintPalette();
    paintPlacement();
  }

  function paintOverlay() {
    const d = ed.doc, o = ed.overlay;
    el.overlay.width = d.w; el.overlay.height = d.h;
    el.overlay.style.width = `${d.w * ed.zoom}px`; el.overlay.style.height = `${d.h * ed.zoom}px`;
    el.overlay.style.opacity = String(ed.overlayAlpha);
    el.overlay.hidden = !o;
    if (!o || !ed.octx) return;
    ed.octx.clearRect(0, 0, d.w, d.h);
    // aligned bottom-centre — the game's convention, so a mismatch in feet or width shows as such
    const dx = Math.floor((d.w - o.w) / 2), dy = d.h - o.h;
    const img = ed.octx.createImageData(o.w, o.h);
    img.data.set(o.data);
    ed.octx.putImageData(img, dx, dy);
  }

  function paintPreview(fn) {                                    // line / rect while dragging
    if (!ed.pctx) return;
    const d = ed.doc;
    el.preview.width = d.w; el.preview.height = d.h;
    el.preview.style.width = `${d.w * ed.zoom}px`; el.preview.style.height = `${d.h * ed.zoom}px`;
    ed.pctx.clearRect(0, 0, d.w, d.h);
    if (!fn) return;
    const tmp = Pix.make(d.w, d.h);
    fn(tmp);
    const img = ed.pctx.createImageData(d.w, d.h);
    img.data.set(tmp.data);
    ed.pctx.putImageData(img, 0, 0);
  }

  function paintPalette() {
    const swatches = Pix.palette(ed.doc, 48);
    el.palette.innerHTML = swatches.map((c) =>
      `<button type="button" class="swatch${Pix.same(c, ed.colour) ? " on" : ""}" style="background:${Pix.hex(c)}" `
      + `data-c="${c.join(",")}" title="${Pix.hex(c)} — click to use, right-click to replace with the current colour"></button>`).join("");
    el.palette.querySelectorAll(".swatch").forEach((b) => {
      const c = b.dataset.c.split(",").map(Number);
      b.onclick = () => setColour(c);
      b.oncontextmenu = (e) => { e.preventDefault(); replaceWithCurrent(c); };
    });
    el.hex.value = Pix.hex(ed.colour);
    el.picker.value = Pix.hex(ed.colour);
    el.swatchNow.style.background = Pix.hex(ed.colour);
  }

  function paintPlacement() {
    const p = Pix.placement(ed.doc);
    el.cell.value = ed.doc.w;
    el.placement.textContent = p ? `art ${p.w}×${p.h} at (${p.ox}, ${p.oy}); feet on row ${p.oy + p.h - 1} of ${ed.doc.h - 1}` : "nothing opaque";
  }

  // ---------------------------------------------------------------- history
  function commit(next) {                                         // a whole new doc (flip, crop, …)
    ed.undo.push(ed.doc); if (ed.undo.length > MAXUNDO) ed.undo.shift();
    ed.redo = [];
    ed.doc = next; ed.dirty = true; paint();
  }
  function beginStroke() { ed.undo.push(Pix.clone(ed.doc)); if (ed.undo.length > MAXUNDO) ed.undo.shift(); ed.redo = []; ed.dirty = true; }
  function undo() { if (!ed.undo.length) return; ed.redo.push(ed.doc); ed.doc = ed.undo.pop(); ed.dirty = true; paint(); }
  function redo() { if (!ed.redo.length) return; ed.undo.push(ed.doc); ed.doc = ed.redo.pop(); ed.dirty = true; paint(); }

  // ---------------------------------------------------------------- colour
  function setColour(c) { ed.colour = c; paintPalette(); }
  function replaceWithCurrent(from) {
    if (Pix.same(from, ed.colour)) return;
    const next = Pix.clone(ed.doc);
    const n = Pix.replaceColour(next, from, ed.colour);
    commit(next);
    say(`${n} pixel${n === 1 ? "" : "s"} of ${Pix.hex(from)} → ${Pix.hex(ed.colour)}.`);
  }

  // ---------------------------------------------------------------- pointer → pixel
  function at(e) {
    const r = el.canvas.getBoundingClientRect();
    return [Math.floor((e.clientX - r.left) / ed.zoom), Math.floor((e.clientY - r.top) / ed.zoom)];
  }

  function down(e) {
    if (!ed.doc) return;
    if (e.button === 1 || ed.tool === "pan" || ed.space) { ed.drag = { pan: true, x: e.clientX, y: e.clientY, sl: el.scroll.scrollLeft, st: el.scroll.scrollTop }; return; }
    const [x, y] = at(e);
    if (e.button === 2 || ed.tool === "pick") {
      const c = Pix.get(ed.doc, x, y);
      if (c[3]) { setColour(c); if (ed.tool === "pick") setTool(ed.prevTool || "draw"); }   // one pick, then back
      return;
    }
    const c = ed.tool === "erase" ? Pix.TRANSPARENT : ed.colour;
    if (ed.tool === "draw" || ed.tool === "erase") {
      beginStroke(); Pix.stamp(ed.doc, x, y, c, ed.size, ed.mirror); ed.drag = { x, y, c }; paint(); return;
    }
    if (ed.tool === "fill") { beginStroke(); Pix.fill(ed.doc, x, y, c); paint(); return; }
    if (ed.tool === "replace") { const from = Pix.get(ed.doc, x, y); if (from[3]) replaceWithCurrent(from); return; }
    if (ed.tool === "line" || ed.tool === "rect") { ed.drag = { x0: x, y0: y, c, shape: ed.tool }; return; }
  }

  function move(e) {
    if (!ed.doc) return;
    const [x, y] = at(e);
    el.coords.textContent = `${x}, ${y}`;
    if (!ed.drag) return;
    if (ed.drag.pan) { el.scroll.scrollLeft = ed.drag.sl - (e.clientX - ed.drag.x); el.scroll.scrollTop = ed.drag.st - (e.clientY - ed.drag.y); return; }
    if (ed.drag.shape) {
      const { x0, y0, c, shape } = ed.drag;
      paintPreview((tmp) => (shape === "line" ? Pix.line(tmp, x0, y0, x, y, c, ed.size, ed.mirror)
                                               : Pix.rect(tmp, x0, y0, x, y, c, e.shiftKey, ed.size, ed.mirror)));
      return;
    }
    Pix.line(ed.doc, ed.drag.x, ed.drag.y, x, y, ed.drag.c, ed.size, ed.mirror);
    ed.drag.x = x; ed.drag.y = y;
    paint();
  }

  function up(e) {
    if (!ed.drag) return;
    if (ed.drag.shape) {
      const [x, y] = at(e);
      const { x0, y0, c, shape } = ed.drag;
      beginStroke();
      if (shape === "line") Pix.line(ed.doc, x0, y0, x, y, c, ed.size, ed.mirror);
      else Pix.rect(ed.doc, x0, y0, x, y, c, e.shiftKey, ed.size, ed.mirror);
      paintPreview(null);
      paint();
    }
    ed.drag = null;
  }

  // ---------------------------------------------------------------- crop as cell and placement
  function recrop(side, ox, oy) {
    const bx = Pix.bounds(ed.doc);
    if (!bx) return say("Nothing opaque to place.", "bad");
    side = Math.max(1, Math.min(2048, side | 0));
    if (bx.w > side || bx.h > side) return say(`The art is ${bx.w}×${bx.h}; a ${side} cell would clip it.`, "bad");
    ox = Math.max(0, Math.min(side - bx.w, ox | 0)); oy = Math.max(0, Math.min(side - bx.h, oy | 0));
    commit(Pix.recanvas(ed.doc, side, ox, oy));
  }
  function feet() { const f = Pix.feetOnFloor(ed.doc, +el.cell.value || ed.doc.w); recrop(f.side, f.ox, f.oy); }
  function centre() { const bx = Pix.bounds(ed.doc); if (!bx) return; const s = +el.cell.value || ed.doc.w; recrop(s, Math.floor((s - bx.w) / 2), Math.floor((s - bx.h) / 2)); }
  function moveArt(dx, dy) { const p = Pix.placement(ed.doc); if (!p) return; recrop(ed.doc.w, p.ox + dx, p.oy + dy); }

  // ---------------------------------------------------------------- talking to the app
  async function fetchPixels(id) {
    const r = await fetch(`/api/sprite/pixels?id=${encodeURIComponent(id)}`);
    const body = await r.json();
    if (!r.ok) throw new Error(body.error || `pixels answered ${r.status}`);
    return { meta: body, doc: Pix.make(body.width, body.height, Pix.fromB64(body.rgba_b64)) };
  }

  async function open(id, siblings, onSaved) {
    const { meta, doc } = await fetchPixels(id);
    ed.id = id; ed.meta = meta; ed.doc = doc; ed.undo = []; ed.redo = []; ed.dirty = false; ed.overlay = null;
    ed.onSaved = onSaved; ed.open = true;
    const first = Pix.palette(doc, 1)[0];
    if (first) ed.colour = first;
    el.title.textContent = meta.unit ? `${meta.unit} / ${meta.state}` : (meta.prompt || id).slice(0, 60);
    el.edited.textContent = meta.edited ? "hand-edited" : "";
    el.revertBtn.hidden = !meta.revertable;
    el.overlayPick.innerHTML = `<option value="">no overlay</option>` + (siblings || [])
      .filter((s) => s.id !== id).map((s) => `<option value="${s.id}">${s.state || s.prompt.slice(0, 30)}</option>`).join("");
    el.overlayPick.value = "";
    el.root.hidden = false;
    ed.zoom = Math.max(1, Math.min(12, Math.floor(Math.min((window.innerWidth - 340) / doc.w, (window.innerHeight - 120) / doc.h))));
    setTool("draw");
    paint();
    say(`${doc.w}×${doc.h}. Right-click picks a colour; right-click a swatch to replace it with the current colour; space + drag pans.`);
  }

  async function save(asNew) {
    const d = ed.doc;
    const body = { id: ed.id, width: d.w, height: d.h, rgba_b64: Pix.toB64(d.data) };
    if (asNew) {
      // a flipped attack is usually the missing opposite facing: propose it
      const mirror = { E: "W", W: "E", NE: "NW", NW: "NE", SE: "SW", SW: "SE" };
      const m = /^attack_(E|W|NE|NW|SE|SW)$/.exec(ed.meta.state || "");
      const proposed = m ? `attack_${mirror[m[1]]}` : (ed.meta.state || "copy") + "_v2";
      const name = window.prompt ? window.prompt("State name for the copy (it stays in this version of the unit)", proposed) : proposed;
      if (name === null) return;
      body.as_new = true; body.state = name;
    }
    el.saveBtn.disabled = true;
    try {
      const r = await fetch("/api/sprite/pixels", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      const got = await r.json();
      if (!r.ok) throw new Error(got.error || `save answered ${r.status}`);
      ed.dirty = false;
      say(asNew ? `Saved as ${got.sprite.state || "a new sprite"}.` : "Saved.", "good");
      if (!asNew) { ed.meta.edited = true; el.edited.textContent = "hand-edited"; }
      if (ed.onSaved) ed.onSaved(got.sprite, asNew);
    } catch (e) {
      say(e.message, "bad");
    }
    paint();
  }

  async function revert() {
    if (!window.confirm || window.confirm("Throw away every edit and go back to the original?")) {
      try {
        const r = await fetch("/api/sprite/revert", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ id: ed.id }) });
        const got = await r.json();
        if (!r.ok) throw new Error(got.error || `revert answered ${r.status}`);
        const { meta, doc } = await fetchPixels(ed.id);
        ed.meta = meta; ed.doc = doc; ed.undo = []; ed.redo = []; ed.dirty = false;
        el.edited.textContent = "";
        say("Reverted.", "good");
        if (ed.onSaved) ed.onSaved(got.sprite, false);
        paint();
      } catch (e) { say(e.message, "bad"); }
    }
  }

  async function pickOverlay(id) {
    if (!id) { ed.overlay = null; paintOverlay(); return; }
    try {
      const { doc } = await fetchPixels(id);
      ed.overlay = doc; paintOverlay();
    } catch (e) { say(e.message, "bad"); }
  }

  function close() {
    if (ed.dirty && window.confirm && !window.confirm("Unsaved edits — close anyway?")) return;
    ed.open = false; ed.doc = null; ed.overlay = null; el.root.hidden = true;
  }

  // ---------------------------------------------------------------- chrome
  function setTool(t) {
    if (t === "mirror") { ed.mirror = !ed.mirror; $("#e-mirror").classList.toggle("on", ed.mirror); return; }
    if (t === "pick" && ed.tool !== "pick") ed.prevTool = ed.tool;
    ed.tool = t;
    el.root.querySelectorAll(".etool[data-tool]").forEach((b) => { if (b.dataset.tool !== "mirror") b.classList.toggle("on", b.dataset.tool === t); });
    el.stage.style.cursor = t === "pan" ? "grab" : "crosshair";
  }

  // ---------------------------------------------------------------- keys: double-click a tool, press a key
  function keyFor(tool) { return Object.keys(ed.keys).find((k) => ed.keys[k] === tool) || ""; }
  function paintKeys() {
    el.root.querySelectorAll(".etool[data-tool]").forEach((b) => {
      const k = keyFor(b.dataset.tool);
      let tag = b.querySelector(".kbd");
      if (!tag) { tag = document.createElement("span"); tag.className = "kbd"; b.append(tag); }
      tag.textContent = k ? k.toUpperCase() : "";
      b.classList.toggle("listening", ed.binding === b.dataset.tool);
      b.title = `${b.dataset.tool}${k ? ` — ${k.toUpperCase()}` : ""} · double-click to bind a key`;
    });
  }
  function bind(key, tool) {
    for (const k of Object.keys(ed.keys)) if (ed.keys[k] === tool || k === key) delete ed.keys[k];
    ed.keys[key] = tool;
    ed.binding = "";
    paintKeys();
    say(`${key.toUpperCase()} → ${tool}.`, "good");
    fetch("/api/settings", { method: "POST", headers: { "Content-Type": "application/json" },
                             body: JSON.stringify({ editor_keys: ed.keys }) }).catch(() => {});
  }
  async function loadKeys() {
    try {
      const r = await fetch("/api/sprites");
      const body = await r.json();
      const kept = (body.settings || {}).editor_keys;
      if (kept && Object.keys(kept).length) ed.keys = kept;
    } catch { /* the defaults stand */ }
    paintKeys();
  }
  function say(text, kind) { el.says.textContent = text || ""; el.says.className = "esays" + (kind ? ` ${kind}` : ""); }
  function setZoom(z) { ed.zoom = Math.max(1, Math.min(40, z | 0)); paint(); }

  function wire() {
    const ids = ["root", "title", "edited", "canvas", "overlay", "preview", "stage", "scroll", "gridlines", "info", "coords",
                 "palette", "hex", "picker", "swatchNow", "cell", "placement", "says", "undoBtn", "redoBtn", "saveBtn",
                 "saveNewBtn", "revertBtn", "closeBtn", "overlayPick", "overlayAlpha", "brushOut", "downloadBtn"];
    for (const k of ids) el[k] = $(`#e-${k}`);
    ed.ctx = ctxOf(el.canvas); ed.octx = ctxOf(el.overlay); ed.pctx = ctxOf(el.preview);

    el.root.querySelectorAll(".etool[data-tool]").forEach((b) => {
      b.onclick = () => setTool(b.dataset.tool);
      b.ondblclick = (ev) => { ev.preventDefault(); ed.binding = b.dataset.tool; paintKeys(); say(`Press a key for ${b.dataset.tool} (Esc cancels).`); };
    });
    loadKeys();
    $("#e-brushMinus").onclick = () => { ed.size = Math.max(1, ed.size - 1); el.brushOut.textContent = ed.size; };
    $("#e-brushPlus").onclick = () => { ed.size = Math.min(8, ed.size + 1); el.brushOut.textContent = ed.size; };
    el.undoBtn.onclick = undo; el.redoBtn.onclick = redo;
    $("#e-flipH").onclick = () => commit(Pix.flipH(ed.doc));
    $("#e-flipV").onclick = () => commit(Pix.flipV(ed.doc));
    $("#e-rotate").onclick = () => commit(Pix.rotate(ed.doc));
    $("#e-grid").onclick = () => { ed.grid = !ed.grid; paint(); };
    $("#e-bg").onclick = () => { ed.dark = !ed.dark; el.root.classList.toggle("light", !ed.dark); };
    $("#e-zoomIn").onclick = () => setZoom(ed.zoom + 1);
    $("#e-zoomOut").onclick = () => setZoom(ed.zoom - 1);
    el.saveBtn.onclick = () => save(false); el.saveNewBtn.onclick = () => save(true);
    el.revertBtn.onclick = revert; el.closeBtn.onclick = close;
    el.downloadBtn.onclick = () => { const a = document.createElement("a"); a.href = `/api/sprite.png?id=${encodeURIComponent(ed.id)}&t=${Date.now()}`; a.download = `${ed.meta.state || "sprite"}.png`; a.click(); };

    el.hex.onchange = () => { const c = Pix.fromHex(el.hex.value); if (c) setColour(c); else el.hex.value = Pix.hex(ed.colour); };
    el.picker.oninput = () => { const c = Pix.fromHex(el.picker.value); if (c) setColour(c); };
    $("#e-feet").onclick = feet; $("#e-centre").onclick = centre;
    $("#e-cellApply").onclick = () => { const p = Pix.placement(ed.doc); const s = +el.cell.value; if (p) recrop(s, Math.min(p.ox, s - p.w), Math.min(p.oy, s - p.h)); };
    $("#e-left").onclick = () => moveArt(-1, 0); $("#e-right").onclick = () => moveArt(1, 0);
    $("#e-up").onclick = () => moveArt(0, -1); $("#e-down").onclick = () => moveArt(0, 1);
    el.overlayPick.onchange = () => pickOverlay(el.overlayPick.value);
    el.overlayAlpha.oninput = () => { ed.overlayAlpha = +el.overlayAlpha.value / 100; paintOverlay(); };

    el.stage.addEventListener("pointerdown", (e) => {
      e.preventDefault();
      try { el.stage.setPointerCapture(e.pointerId); } catch { /* not every environment has pointer ids */ }
      down(e);
    });
    el.stage.addEventListener("pointermove", move);
    el.stage.addEventListener("pointerup", up);
    el.stage.addEventListener("pointercancel", () => { ed.drag = null; });
    el.stage.addEventListener("contextmenu", (e) => e.preventDefault());
    el.scroll.addEventListener("wheel", (e) => { if (!ed.open) return; e.preventDefault(); setZoom(ed.zoom + (e.deltaY < 0 ? 1 : -1)); }, { passive: false });
    document.addEventListener("keydown", (e) => {
      if (!ed.open) return;
      if (e.target && /INPUT|TEXTAREA|SELECT/.test(e.target.tagName)) return;
      if (ed.binding) {
        e.preventDefault();
        if (e.key === "Escape") { ed.binding = ""; paintKeys(); say("Not bound."); return; }
        if (e.key.length === 1 && !e.ctrlKey && !e.metaKey && e.key !== " ") bind(e.key.toLowerCase(), ed.binding);
        return;
      }
      if (e.key === " ") { ed.space = true; e.preventDefault(); return; }
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "z") { e.preventDefault(); if (e.shiftKey) redo(); else undo(); return; }
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "y") { e.preventDefault(); redo(); return; }
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") { e.preventDefault(); if (ed.dirty) save(false); return; }
      if (!e.ctrlKey && !e.metaKey && ed.keys[e.key.toLowerCase()]) { setTool(ed.keys[e.key.toLowerCase()]); return; }
      if (e.key === "+" || e.key === "=") setZoom(ed.zoom + 1);
      if (e.key === "-") setZoom(ed.zoom - 1);
      if (e.key === "Escape") close();
      if (e.key === "ArrowLeft") moveArt(-1, 0); if (e.key === "ArrowRight") moveArt(1, 0);
      if (e.key === "ArrowUp") moveArt(0, -1); if (e.key === "ArrowDown") moveArt(0, 1);
    });
    document.addEventListener("keyup", (e) => { if (e.key === " ") ed.space = false; });
  }

  return { wire, open, close, state: ed, _paint: paint };
})();
if (typeof window !== "undefined") window.Editor = Editor;
