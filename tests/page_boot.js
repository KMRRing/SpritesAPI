// Boots templates/index.html + static/app.js in jsdom against a running app, exactly as a browser would,
// and prints a JSON report of what the page ended up showing. Any uncaught error fails the boot.
//   node page_boot.js http://127.0.0.1:PORT
const { JSDOM } = require("jsdom");

const base = process.argv[2];
if (!base) { console.error("usage: node page_boot.js http://127.0.0.1:PORT"); process.exit(2); }

process.on("unhandledRejection", (e) => { console.log(JSON.stringify({ errors: [`unhandled: ${e && e.message}`] })); process.exit(1); });
(async () => {
  const html = await (await fetch(`${base}/`)).text();
  const errors = [];
  const dom = new JSDOM(html, {
    url: `${base}/`,
    runScripts: "outside-only",
    pretendToBeVisual: true,
    beforeParse(window) {
      window.fetch = (path, opts) => fetch(path.startsWith("http") ? path : base + path, opts);
      window.addEventListener("error", (e) => errors.push(`error: ${e.message}`));
      window.HTMLCanvasElement.prototype.getContext = () => null;      // no drawing here; the model is what is tested
      window.addEventListener("unhandledrejection", (e) => errors.push(`rejection: ${e.reason && e.reason.message}`));
    },
  });
  const { window } = dom;
  window.confirm = () => true;
  window.prompt = (_, d) => d;
  // every <script src> in the page, in order, in one scope — as a browser shares top-level consts between them
  const srcs = [...html.matchAll(/<script src="([^"]+)"><\/script>/g)].map((m) => m[1]);
  const js = (await Promise.all(srcs.map((s) => fetch(base + s).then((r) => r.text())))).join("\n;\n");
  try {
    window.eval(js);
  } catch (e) {
    errors.push(`eval: ${e.message}`);
  }
  await new Promise((r) => setTimeout(r, 1500));               // let the startup fetches land
  const $ = (s) => window.document.querySelector(s);
  const text = (s) => ($(s) ? $(s).textContent.trim() : null);
  const settle = () => new Promise((r) => setTimeout(r, 400));
  const click = (s) => { const el = $(s); if (!el) { errors.push(`no element ${s}`); return; } el.click(); };
  const walk = {};
  if (process.argv.includes("--walk")) {
    for (const mode of ["micro", "pack", "unit", "preset", "sprite"]) {
      click(`.mode[data-mode="${mode}"]`); await settle();
      walk[`${mode}_draw`] = text("#draw");
      if (mode === "preset") walk.preset_says = text("#presetsays");
      if (mode === "unit") walk.unit_states = window.document.querySelectorAll(".staterow").length;
    }
    click(".ribbon[data-ribbon='view']"); await settle();
    walk.view_visible = !$("#view").hidden && $("#create").hidden;
    const tile = $(".tile");
    if (tile) { tile.click(); await settle(); walk.sheet_open = !$("#sheet").hidden; walk.sheet_prompt = text("#sheetprompt"); click("#close"); await settle(); walk.sheet_closed = $("#sheet").hidden; }
    click(".ribbon[data-ribbon='spritelab']"); await settle();
    click(`.mode[data-mode="sprite"]`); await settle();
    $("#prompt").value = "a goblin"; $("#colours").value = 16; $("#colours").dispatchEvent(new window.Event("input"));
    click("#savepreset"); await settle();
    $("#presetnamein").value = "Goblins"; click("#presetnamesave"); await settle(); await settle();
    walk.after_save_says = text("#says");
    click(`.mode[data-mode="preset"]`); await settle();
    walk.presets = [...$("#presetpick").options].map((o) => o.textContent.trim());
    $("#presetpick").value = "goblins"; $("#presetpick").dispatchEvent(new window.Event("change")); await settle();
    walk.goblins_says = text("#presetsays");
    walk.goblins_draw = text("#draw");
    $("#presetpick").value = "omen"; $("#presetpick").dispatchEvent(new window.Event("change")); await settle();
    walk.omen_rows = window.document.querySelectorAll(".staterow").length;
    walk.omen_colours = $("#colours").value;
    $("#pastebox").value = "Base description:\nA huge ogre with a club — big, and mean.\nPer state:\nfront_idle — \"Standing.\"\nback_attack — \"Swinging away.\"\n";
    click("#extract"); await settle();
    walk.extracted = { says: text("#extractsays"), prompt: $("#prompt").value,
      rows: [...window.document.querySelectorAll(".staterow")].map((r) => `${r.querySelector(".sname").value}:${r.querySelector(".sdir").value}`) };
    $("#refid").value = "sl-ref"; $("#refid").dispatchEvent(new window.Event("input")); await settle();
    walk.ref_draw = text("#draw");
    $("#prompt").value = "x".repeat(495); $("#prompt").dispatchEvent(new window.Event("input")); await settle();
    walk.rotation_no_cap = { count: text("#count"), draw_disabled: $("#draw").disabled };
    click(".mode[data-mode='sprite']"); await settle();
    $("#prompt").value = "x".repeat(520); $("#prompt").dispatchEvent(new window.Event("input")); await settle();
    walk.over = { count: text("#count"), draw_disabled: $("#draw").disabled };
    click(".mode[data-mode='preset']"); await settle();
    $("#prompt").value = "A huge ogre with a club."; $("#prompt").dispatchEvent(new window.Event("input")); await settle();
    walk.under = { count: text("#count"), draw_disabled: $("#draw").disabled };
    click(".ribbon[data-ribbon='view']"); await settle();
    $(".tile").click(); await settle(); click("#usepreset"); await settle(); await settle();
    walk.from_sprite = { mode: $(".mode.on").dataset.mode, picked: $("#presetpick").value, says: text("#says") };
    // the editor: open from the sheet, crop to a cell, undo, flip, overlay, save
    click(".ribbon[data-ribbon='view']"); await settle();
    walk.rows = [...window.document.querySelectorAll(".unitrow h3")].map((h) => h.firstChild.textContent.trim());
    $("#search").value = "goblin"; $("#search").dispatchEvent(new window.Event("input")); await settle();
    walk.search_tiles = window.document.querySelectorAll(".tile").length;
    $("#search").value = ""; $("#search").dispatchEvent(new window.Event("input")); await settle();
    $(".tile").click(); await settle(); click("#editone"); await settle(); await settle();
    const st = window.Editor.state;
    walk.editor_open = !$("#e-root").hidden && !!st.doc;
    $("#e-cell").value = 8; click("#e-feet"); await settle();
    walk.editor_cell = st.doc ? [st.doc.w, st.doc.h] : null;
    click("#e-undoBtn"); walk.editor_undo = st.doc ? [st.doc.w, st.doc.h] : null;
    click("#e-redoBtn"); click("#e-flipH"); click("#e-saveBtn"); await settle(); await settle();
    walk.editor_saved = text("#e-says");
    // pick returns to the tool in use; a double-clicked tool takes the next key as its binding
    const st2 = window.Editor.state;
    const stage = $("#e-stage"); $("#e-canvas").getBoundingClientRect = () => ({ left: 0, top: 0 });
    const z = st2.zoom, key = (k) => window.document.dispatchEvent(new window.KeyboardEvent("keydown", { key: k, bubbles: true }));
    const tap = (x, y) => stage.dispatchEvent(new window.MouseEvent("pointerdown", { clientX: x * z + z / 2, clientY: y * z + z / 2, button: 0, bubbles: true }));
    $(".etool[data-tool='pick']").dispatchEvent(new window.MouseEvent("dblclick", { bubbles: true })); key("q");
    const art = window.Pix.placement(st2.doc);
    key("e"); key("q"); const during = st2.tool; tap(art.ox, art.oy);
    walk.pick_returns = { bound: st2.keys.q, during, after: st2.tool, colour: st2.colour };
    click("#e-closeBtn"); await settle();
    walk.editor_closed = $("#e-root").hidden;
    // the bookmarklet's hand-off: cards in the URL hash land in the import list
    const cards = [{ id: "1ff65ced070a4c24b2638bf588274f63", kind: "rotation", prompt: "Ash-black imp", time: "7 Sept" },
                   { id: "c159c230d3674ca5ba48c318421d9923", kind: "animation", prompt: "idle", time: "24 Jul" }];
    window.location.hash = "#import=" + encodeURIComponent(Buffer.from(JSON.stringify(cards), "utf8").toString("base64"));
    await settle(); await settle(); await settle();
    walk.hash_import = { rows: window.document.querySelectorAll("#histcards .histcard").length,
                         view_open: !$("#view").hidden, box_open: !$("#histrow").hidden,
                         ticked: [...window.document.querySelectorAll("#histcards .hpick")].map((c) => c.checked) };
    // the rotation flow: pick built-in Omen, paste a soldier, the rows carry rotation sources
    click(".ribbon[data-ribbon='spritelab']"); await settle();
    click(".mode[data-mode='preset']"); await settle();
    $("#presetpick").value = "omen"; $("#presetpick").dispatchEvent(new window.Event("change")); await settle();
    $("#pastebox").value = "Unit: Grunt\nBase description:\nA goblin grunt.\nPer state:\nattack_S — \"swinging low\"\nfront_idle — \"standing\"\nback_idle — \"standing, from behind\"\n";
    click("#extract"); await settle();
    walk.rotation_rows = [...window.document.querySelectorAll(".staterow")].map((r) => `${r.querySelector(".sname").value}<-${r.querySelector(".ssource").value}`);
    walk.rotation_draw = text("#draw");
    walk.rotation_count = text("#count");
    // a panel opens under the version it concerns, not at the foot of the page
    click(".ribbon[data-ribbon='view']"); await settle();
    const firstRegen = window.document.querySelector(".version .regen");
    if (firstRegen) { firstRegen.click(); await settle(); await settle(); }
    walk.panel_docked = !!window.document.querySelector(".version #regen") && !$("#regen").hidden;
    click(".ribbon[data-ribbon='spritelab']"); await settle();
    click(".mode[data-mode='sprite']"); await settle();
  }
  const report = {
    errors,
    title: window.document.title,
    draw_label: text("#draw"),
    tiles: window.document.querySelectorAll(".tile").length,
    empty_shown: $("#empty") ? !$("#empty").hidden : null,
    key_button: text("#keybtn"),
    credits: text("#credits"),
    where: text("#where"),
    ribbons: [...window.document.querySelectorAll("[data-ribbon]")].map((b) => b.dataset.ribbon),
    tabs: [...window.document.querySelectorAll(".mode")].map((b) => b.dataset.mode),
    says: text("#says"),
    ...walk,
  };
  console.log(JSON.stringify(report));
  process.exit(errors.length ? 1 : 0);
})().catch((e) => { console.log(JSON.stringify({ errors: [`harness: ${e.message}`] })); process.exit(1); });
