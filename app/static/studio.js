// The 3D ribbon: Meshy models in, pixel sprite sheets out. Everything visual happens here, in the page —
// three.js renders each model small, then a 2D pass locks the palette and draws the outline. The server
// (meshy.py) only talks to Meshy, keeps the files and counts the credits.
import * as THREE from "./three.module.js";
import { GLTFLoader } from "./GLTFLoader.js";
import { clone as cloneSkinned } from "./SkeletonUtils.js";

const $ = (s) => document.querySelector(s);
const get = (p) => fetch(p).then((r) => r.json());
const post = (p, b) => fetch(p, { method: "POST", headers: { "Content-Type": "application/json" },
  body: JSON.stringify(b || {}) }).then((r) => r.json());
const s3say = (t, kind) => { const el = $("#s3-says"); el.textContent = t || ""; el.className = "says" + (kind ? ` ${kind}` : ""); };

// ---------------------------------------------------------------- the geometry of the game
export const FACINGS = ["s", "se", "ne", "n", "nw", "sw"];         // flat-top hex: 60° apart, s = toward camera
const FACING_ANGLE = { s: 0, se: 60, ne: 120, n: 180, nw: 240, sw: 300 };
const TILT = 30 * Math.PI / 180;                                    // the tactics camera looks 30° down
const CELL = 128;                                                   // the game's square cell
const FRAMES = 6;
const UNIT_HEIGHT = 1.7;
const EXPOSURE = 1.8;                                               // Meshy's textures come in dark; lift the light
const PROP_HEIGHT = { "bake-rock": 0.6, "bake-ruin": 1.7, "bake-banner": 2.3, "bake-tree": 2.6, "bake-brazier": 0.9 };

// ---------------------------------------------------------------- the eight looks (spec stage 3)
export const PRESETS = [
  { name: "Octopath Dusk", px: 96, colours: 32, tint: [1.08, 0.98, 0.86], sat: 1.05, outline: "dark",
    sun: { dir: [-1, 0.6, 0.8], colour: "#ffc27a", intensity: 2.4 }, ambient: { colour: "#4a4a70", intensity: 0.7 }, bands: 0 },
  { name: "Woodcut", px: 64, colours: 12, tint: [1, 0.98, 0.94], sat: 0.8, outline: "heavy",
    sun: { dir: [1, 1.2, 0.6], colour: "#ffffff", intensity: 2.6 }, ambient: { colour: "#303030", intensity: 0.4 }, bands: 2 },
  { name: "Tabletop", px: 96, colours: 32, tint: [1.05, 1.05, 1.05], sat: 1.35, outline: "none",
    sun: { dir: [0.2, 1.5, 0.6], colour: "#ffffff", intensity: 2.0 }, ambient: { colour: "#8090a0", intensity: 1.0 }, bands: 0 },
  { name: "Grave Cold", px: 64, colours: 16, tint: [0.85, 0.95, 1.12], sat: 0.8, outline: "colour", outlineColour: "#2b3d5c",
    sun: { dir: [-0.6, 1, 0.4], colour: "#a8c4ff", intensity: 1.7 }, ambient: { colour: "#1c2433", intensity: 0.6 }, bands: 2 },
  { name: "Ember", px: 64, colours: 16, tint: [1.1, 0.9, 0.75], sat: 1.1, outline: "dark",
    sun: { dir: [0.3, -0.5, 1], colour: "#ff8a3c", intensity: 2.8 }, ambient: { colour: "#2a1810", intensity: 0.5 }, bands: 2 },
  { name: "Illuminated", px: 96, colours: 24, tint: [1.05, 1, 0.9], sat: 1.15, outline: "colour", outlineColour: "#c9a227",
    sun: { dir: [0, 1, 1], colour: "#fff4dc", intensity: 1.7 }, ambient: { colour: "#807060", intensity: 1.0 }, bands: 0 },
  { name: "Ash", px: 48, colours: 8, tint: [0.96, 0.96, 0.96], sat: 0.45, outline: "none",
    sun: { dir: [0, 1.5, 0.3], colour: "#dcdcdc", intensity: 1.3 }, ambient: { colour: "#707070", intensity: 1.0 }, bands: 2 },
  { name: "Chronicle", px: 96, colours: 32, tint: [1, 1, 1], sat: 1, outline: "dark",
    sun: { dir: [0.5, 2, 0.3], colour: "#fff8e8", intensity: 2.8 }, ambient: { colour: "#405060", intensity: 0.6 }, bands: 3 },
];

// ---------------------------------------------------------------- the pixel pass (pure: tested in node)
export function kmeans(samples, k, iterations = 10) {
  // samples: flat [r,g,b, r,g,b, ...]; returns k centres, sorted dark to light
  const n = samples.length / 3;
  if (!n) return [[0, 0, 0]];
  const order = [...Array(n).keys()].sort((a, b) => lum(samples, a) - lum(samples, b));
  let centres = [...Array(Math.min(k, n)).keys()].map((i) => {
    const j = order[Math.floor((i + 0.5) * n / Math.min(k, n))] * 3;
    return [samples[j], samples[j + 1], samples[j + 2]];
  });
  for (let it = 0; it < iterations; it++) {
    const sum = centres.map(() => [0, 0, 0, 0]);
    for (let i = 0; i < n; i++) {
      const c = nearest(centres, samples[i * 3], samples[i * 3 + 1], samples[i * 3 + 2]);
      sum[c][0] += samples[i * 3]; sum[c][1] += samples[i * 3 + 1]; sum[c][2] += samples[i * 3 + 2]; sum[c][3]++;
    }
    centres = centres.map((c, i) => (sum[i][3] ? [sum[i][0] / sum[i][3], sum[i][1] / sum[i][3], sum[i][2] / sum[i][3]] : c));
  }
  return centres.map((c) => c.map(Math.round)).sort((a, b) => a[0] * 0.3 + a[1] * 0.59 + a[2] * 0.11 - (b[0] * 0.3 + b[1] * 0.59 + b[2] * 0.11));
}
const lum = (s, i) => s[i * 3] * 0.3 + s[i * 3 + 1] * 0.59 + s[i * 3 + 2] * 0.11;
function nearest(centres, r, g, b) {
  let best = 0, bestD = Infinity;
  for (let c = 0; c < centres.length; c++) {
    const dr = r - centres[c][0], dg = g - centres[c][1], db = b - centres[c][2];
    const d = dr * dr * 0.3 + dg * dg * 0.59 + db * db * 0.11;
    if (d < bestD) { bestD = d; best = c; }
  }
  return best;
}

export function grade(look, r, g, b) {
  // tint, then saturation around the pixel's own grey
  r *= look.tint[0]; g *= look.tint[1]; b *= look.tint[2];
  const grey = r * 0.3 + g * 0.59 + b * 0.11, s = look.sat ?? 1;
  return [clamp(grey + (r - grey) * s), clamp(grey + (g - grey) * s), clamp(grey + (b - grey) * s)];
}
const clamp = (v) => (v < 0 ? 0 : v > 255 ? 255 : v);

export function samplesOf(data, every = 1) {
  const out = [];
  for (let i = 0; i < data.length; i += 4 * every) {
    if (data[i + 3] >= 128) out.push(data[i], data[i + 1], data[i + 2]);
  }
  return out;
}

export function makeLut(palette) {
  const lut = new Uint8Array(32768);
  for (let i = 0; i < 32768; i++) lut[i] = nearest(palette, ((i >> 10) & 31) * 8.2, ((i >> 5) & 31) * 8.2, (i & 31) * 8.2);
  return lut;
}

export function hexRgb(hex) {
  const v = parseInt(String(hex).replace("#", ""), 16);
  return [(v >> 16) & 255, (v >> 8) & 255, v & 255];
}

/** The whole 2D pass on one RGBA buffer, in place: grade, palette, hard alpha, outline. */
export function pixelPass(data, width, height, look, palette, lut, outline = true) {
  for (let i = 0; i < data.length; i += 4) {
    if (data[i + 3] < 128) { data[i + 3] = 0; continue; }
    const [r, g, b] = grade(look, data[i], data[i + 1], data[i + 2]);
    const c = palette[lut[((r >> 3) << 10) | ((g >> 3) << 5) | (b >> 3)]];
    data[i] = c[0]; data[i + 1] = c[1]; data[i + 2] = c[2]; data[i + 3] = 255;
  }
  if (!outline || look.outline === "none") return;
  const colour = look.outline === "colour" ? hexRgb(look.outlineColour || "#000000")
    : (() => { const d = palette[0]; return [Math.round(d[0] * 0.5), Math.round(d[1] * 0.5), Math.round(d[2] * 0.5)]; })();
  const passes = look.outline === "heavy" ? 2 : 1;
  for (let p = 0; p < passes; p++) {
    const solid = new Uint8Array(width * height);
    for (let i = 0; i < width * height; i++) solid[i] = data[i * 4 + 3] ? 1 : 0;
    for (let y = 0; y < height; y++) {
      for (let x = 0; x < width; x++) {
        const i = y * width + x;
        if (solid[i]) continue;
        if ((x > 0 && solid[i - 1]) || (x < width - 1 && solid[i + 1]) || (y > 0 && solid[i - width])
            || (y < height - 1 && solid[i + width])) {
          data[i * 4] = colour[0]; data[i * 4 + 1] = colour[1]; data[i * 4 + 2] = colour[2]; data[i * 4 + 3] = 255;
        }
      }
    }
  }
}

// ---------------------------------------------------------------- loading models (browser only below)
const loader = typeof window !== "undefined" ? new GLTFLoader() : null;
const loaded = new Map();
function loadGlb(slug, name) {
  const url = `/api/3d/file?slug=${encodeURIComponent(slug)}&name=${encodeURIComponent(name)}`;
  if (!loaded.has(url)) loaded.set(url, new Promise((ok, bad) => loader.load(url, ok, undefined, bad)));
  return loaded.get(url);
}

/** One placeable thing: a group holding the model, normalised to stand on y=0, facing +Z, at its height. */
async function figure(item, anim) {
  const files = item.files || [];
  const pick = anim && files.includes(`anim_${anim}.glb`) ? `anim_${anim}.glb`
    : files.includes("rigged.glb") ? "rigged.glb" : files.includes("model.glb") ? "model.glb" : null;
  if (!pick) return null;
  const gltf = await loadGlb(item.slug, pick);
  const model = cloneSkinned(gltf.scene);
  model.updateMatrixWorld(true);
  const box = new THREE.Box3().setFromObject(model);
  const size = box.getSize(new THREE.Vector3());
  const want = item.kind === "unit" ? UNIT_HEIGHT : (PROP_HEIGHT[item.slug] || 1);
  const scale = want / Math.max(size.y, 1e-3);
  model.scale.setScalar(scale);
  model.position.set(-(box.min.x + size.x / 2) * scale, -box.min.y * scale, -(box.min.z + size.z / 2) * scale);
  const holder = new THREE.Group();
  holder.add(model);
  let mixer = null, clip = null;
  if (gltf.animations && gltf.animations.length && anim) {
    mixer = new THREE.AnimationMixer(model);
    clip = gltf.animations[0];
    mixer.clipAction(clip).play();
  }
  model.traverse((o) => { if (o.isMesh) { o.userData.orig = o.material; o.frustumCulled = false; } });
  return { holder, mixer, clip, item };
}

function setTime(fig, t, once = false) {
  if (!fig || !fig.mixer) return;
  const d = fig.clip.duration || 1;
  fig.mixer.setTime(once ? Math.min(t * d, d - 1e-3) : (t % 1) * d);
}

// ---------------------------------------------------------------- materials and light, per look
const gradients = new Map();
function gradientMap(bands) {
  if (!gradients.has(bands)) {
    const data = new Uint8Array(bands * 4);
    for (let i = 0; i < bands; i++) { const v = Math.round(60 + (195 * i) / Math.max(bands - 1, 1)); data.set([v, v, v, 255], i * 4); }
    const tex = new THREE.DataTexture(data, bands, 1, THREE.RGBAFormat);
    tex.minFilter = tex.magFilter = THREE.NearestFilter; tex.needsUpdate = true;
    gradients.set(bands, tex);
  }
  return gradients.get(bands);
}
function dress(root, look) {
  const key = `${look.bands}`;
  root.traverse((o) => {
    if (!o.isMesh || !o.userData.orig) return;
    o.userData.dressed = o.userData.dressed || {};
    if (!o.userData.dressed[key]) {
      const orig = Array.isArray(o.userData.orig) ? o.userData.orig[0] : o.userData.orig;
      const base = { map: orig.map || null, color: orig.color ? orig.color.clone() : new THREE.Color(0xffffff),
        transparent: false, alphaTest: 0.5 };
      o.userData.dressed[key] = look.bands >= 2
        ? new THREE.MeshToonMaterial({ ...base, gradientMap: gradientMap(look.bands) })
        : new THREE.MeshLambertMaterial(base);
    }
    o.material = o.userData.dressed[key];
  });
}
function lights(scene, look) {
  scene.children.filter((c) => c.isLight).forEach((c) => scene.remove(c));
  const sun = new THREE.DirectionalLight(look.sun.colour, look.sun.intensity * EXPOSURE);
  sun.position.set(...look.sun.dir).multiplyScalar(10);
  const fill = new THREE.HemisphereLight(look.ambient.colour, "#202020", look.ambient.intensity * EXPOSURE * 1.6);
  scene.add(sun, fill, new THREE.AmbientLight(look.ambient.colour, look.ambient.intensity * EXPOSURE));
}

// ---------------------------------------------------------------- the camera and one render
let renderer = null;
function gl(width, height) {
  if (!renderer) {
    renderer = new THREE.WebGLRenderer({ antialias: false, alpha: true, preserveDrawingBuffer: true });
    renderer.setPixelRatio(1);
    renderer.setClearColor(0x000000, 0);
  }
  renderer.setSize(width, height, false);
  return renderer;
}
function camera(width, height, look, baselinePx) {
  const perPx = UNIT_HEIGHT * Math.cos(TILT) / look.px;              // world units per screen pixel
  const w = width * perPx, h = height * perPx;
  const cam = new THREE.OrthographicCamera(-w / 2, w / 2, h / 2, -h / 2, 0.1, 100);
  const lift = (height / 2 - baselinePx) * perPx / Math.cos(TILT);   // put y=0 at the baseline
  const target = new THREE.Vector3(0, lift, 0);
  cam.position.copy(target).add(new THREE.Vector3(0, Math.sin(TILT), Math.cos(TILT)).multiplyScalar(30));
  cam.lookAt(target);
  return cam;
}
function shoot(scene, cam, width, height) {
  const r = gl(width, height);
  r.render(scene, cam);
  const c = document.createElement("canvas");
  c.width = width; c.height = height;
  const ctx = c.getContext("2d", { willReadFrequently: true });
  ctx.drawImage(r.domElement, 0, 0);
  return ctx.getImageData(0, 0, width, height);
}

// ---------------------------------------------------------------- sprite sheets for one model
const palettes = new Map();
async function sheetsFor(item, look) {
  const anims = item.kind === "unit" ? item.anims.filter((a) => (item.files || []).includes(`anim_${a}.glb`)) : ["still"];
  if (!anims.length) throw new Error(`${item.name}: no animations downloaded yet`);
  const scene = new THREE.Scene();
  lights(scene, look);
  const cam = camera(CELL, CELL, look, 10);
  const out = {};
  let palette = null, lut = null;
  for (const anim of anims) {
    const fig = await figure(item, anim === "still" ? null : anim);
    if (!fig) continue;
    dress(fig.holder, look);
    scene.add(fig.holder);
    const count = anim === "still" ? 1 : FRAMES;
    for (const facing of FACINGS) {
      fig.holder.rotation.y = FACING_ANGLE[facing] * Math.PI / 180;
      const strip = document.createElement("canvas");
      strip.width = CELL * count; strip.height = CELL;
      const sctx = strip.getContext("2d");
      for (let f = 0; f < count; f++) {
        setTime(fig, anim === "death" ? f / (count - 1) : f / count, anim === "death");
        const img = shoot(scene, cam, CELL, CELL);
        if (!palette) {                                             // one palette per model, from its first frame
          palette = kmeans(gradeSamples(img.data, look), look.colours);
          lut = makeLut(palette);
        }
        pixelPass(img.data, CELL, CELL, look, palette, lut);
        sctx.putImageData(img, f * CELL, 0);
      }
      out[`${facing}_${anim}`] = strip.toDataURL("image/png");
    }
    scene.remove(fig.holder);
  }
  return out;
}
function gradeSamples(data, look) {
  const raw = samplesOf(data), out = [];
  for (let i = 0; i < raw.length; i += 3) out.push(...grade(look, raw[i], raw[i + 1], raw[i + 2]));
  return out;
}

// ---------------------------------------------------------------- the bake-off scene: 7 hexes
const HEX = 1.0;
const axial = (q, r) => new THREE.Vector3(1.5 * HEX * q, 0, Math.sqrt(3) * HEX * (r + q / 2));
const SPOTS = { "bake-soldier": [0, 0], "bake-mage": [-1, 1], "bake-aeon": [1, 0], "bake-rock": [0, 1],
  "bake-ruin": [0, -1], "bake-banner": [-1, 0], "bake-brazier": [1, -1], "bake-tree": [1.6, -2.2] };
let stage = null;                                                   // {ground, things, figs}
async function buildStage(items) {
  const ground = new THREE.Group(), things = new THREE.Group(), figs = [];
  const hexes = [[0, 0], [1, 0], [1, -1], [0, -1], [-1, 0], [-1, 1], [0, 1]];
  hexes.forEach(([q, r], i) => {
    const mesh = new THREE.Mesh(new THREE.CylinderGeometry(HEX * 0.97, HEX * 0.97, 0.25 + (i % 3) * 0.05, 6),
      new THREE.MeshLambertMaterial({ color: i % 2 ? 0x6b5a40 : 0x5c4d37 }));
    mesh.position.copy(axial(q, r)).setY(-0.13);
    mesh.userData.orig = mesh.material;
    ground.add(mesh);
  });
  for (const item of items) {
    const spot = SPOTS[item.slug];
    if (!spot) continue;
    const fig = await figure(item, item.kind === "unit" ? "idle" : null);
    if (!fig) continue;
    fig.holder.position.copy(axial(...spot));
    const blob = new THREE.Mesh(new THREE.CircleGeometry(item.kind === "unit" ? 0.45 : 0.55, 16),
      new THREE.MeshBasicMaterial({ color: 0x000000, transparent: true, opacity: 0.35 }));
    blob.rotation.x = -Math.PI / 2; blob.position.copy(fig.holder.position).setY(0.01);
    ground.add(blob);
    things.add(fig.holder);
    figs.push(fig);
  }
  return { ground, things, figs };
}

const lookCache = new Map();                                        // look name -> {palette, lut}
function renderLook(look, facing, t, canvas) {
  const width = Math.max(64, Math.round(5.6 / (UNIT_HEIGHT * Math.cos(TILT) / look.px)));   // the board, tight
  const height = Math.round(width * 0.68);
  const cam = camera(width, height, look, height * 0.36);
  for (const fig of stage.figs) {
    if (fig.item.kind === "unit") fig.holder.rotation.y = FACING_ANGLE[facing] * Math.PI / 180;
    setTime(fig, t);
  }
  const groundScene = new THREE.Scene(), thingScene = new THREE.Scene();
  lights(groundScene, look); lights(thingScene, look);
  dress(stage.ground, look); dress(stage.things, look);
  groundScene.add(stage.ground);
  const groundImg = shoot(groundScene, cam, width, height);
  groundScene.remove(stage.ground);
  thingScene.add(stage.things);
  const thingImg = shoot(thingScene, cam, width, height);
  thingScene.remove(stage.things);
  let cached = lookCache.get(look.name);
  if (!cached) {                                                    // figures get the full palette; the ground fewer
    const things = kmeans(gradeSamples(thingImg.data, look), look.colours);
    const ground = kmeans(gradeSamples(groundImg.data, look), Math.max(4, Math.round(look.colours / 3)));
    cached = { things, thingsLut: makeLut(things), ground, groundLut: makeLut(ground) };
    lookCache.set(look.name, cached);
  }
  pixelPass(groundImg.data, width, height, look, cached.ground, cached.groundLut, false);
  pixelPass(thingImg.data, width, height, look, cached.things, cached.thingsLut, true);
  for (let i = 0; i < thingImg.data.length; i += 4) {               // things over the ground
    if (thingImg.data[i + 3]) {
      groundImg.data[i] = thingImg.data[i]; groundImg.data[i + 1] = thingImg.data[i + 1];
      groundImg.data[i + 2] = thingImg.data[i + 2]; groundImg.data[i + 3] = 255;
    }
  }
  canvas.width = width; canvas.height = height;
  canvas.getContext("2d").putImageData(groundImg, 0, 0);
}

// ---------------------------------------------------------------- the page
const view = { items: [], looks: [], chosen: null, timer: null, t: 0, estimate: null, mix: null };

async function refresh() {
  const st = await get("/api/3d/state");
  view.items = st.items || []; view.looks = st.looks || [];
  $("#s3-key").textContent = st.key ? `Meshy: ${st.key}` : "Meshy: no key (Keys → 4)";
  $("#ks-meshy").textContent = st.key ? `Saved on this device: ${st.key}` : "Not set on this device.";
  if (document.activeElement !== $("#s3-budget")) $("#s3-budget").value = st.budget;
  $("#s3-spent").textContent = `${st.spent} spent`;
  paintItems();
  if (st.key && !view.balanceAsked) {                                // free call: show what is left at Meshy
    view.balanceAsked = true;
    post("/api/3d/key/test").then((r) => { if (!r.error) $("#s3-balance").textContent = `${r.balance} cr at Meshy`; });
  }
  const locked = view.looks.find((l) => l.locked);
  $("#s3-lookstate").textContent = locked ? `Locked look: ${locked.name}` : "No look locked yet.";
  return st;
}

function stepChips(item) {
  const steps = ["concept", "model", ...(item.kind === "unit" ? ["rig", ...item.anims.map((a) => `anim:${a}`)] : [])];
  return steps.map((s) => {
    const state = (item.steps || {})[s] || "todo";
    return `<span class="chip s3step ${state}" title="${s}: ${state}">${s.replace("anim:", "")}</span>`;
  }).join("");
}

function paintItems() {
  const box = $("#s3-items");
  if (!view.items.length) { box.innerHTML = '<p class="hint">No models yet — price the bake-off, or add one below.</p>'; return; }
  box.innerHTML = view.items.map((it) => `
    <div class="s3item" data-slug="${it.slug}">
      ${it.files.includes("thumb.png") ? `<img class="s3thumb" src="/api/3d/file?slug=${it.slug}&name=thumb.png" alt="">`
        : it.files.includes("concept_0.png") ? `<img class="s3thumb" src="/api/3d/file?slug=${it.slug}&name=concept_0.png" alt="">` : '<span class="s3thumb"></span>'}
      <div class="s3body">
        <b>${it.name}</b> <span class="hint">${it.kind}${it.kind === "unit" ? " · " + it.body : ""} · ${it.spent || 0} cr</span>
        <div>${stepChips(it)}</div>
        ${it.progress && it.running ? `<div class="hint">${it.progress.step}: ${it.progress.percent}%</div>` : ""}
        ${it.error ? `<div class="says bad">${it.error}</div>` : ""}
        <div class="row">
          <button type="button" class="ghost s3run">${it.running ? "running…" : "Run remaining"}</button>
          <button type="button" class="ghost s3sheets">Render sheets</button>
          <a class="link s3zip" href="#">Last Omen zip</a>
          <select class="s3redo"><option value="">redo…</option><option>concept</option><option>model</option>
            ${it.kind === "unit" ? "<option>rig</option>" + it.anims.map((a) => `<option>anim:${a}</option>`).join("") : ""}</select>
          <button type="button" class="link s3del">delete</button>
        </div>
      </div>
    </div>`).join("");
  box.querySelectorAll(".s3item").forEach((el) => {
    const slug = el.dataset.slug;
    el.querySelector(".s3run").onclick = () => priceAndRun([slug]);
    el.querySelector(".s3sheets").onclick = () => renderSheets(slug);
    el.querySelector(".s3zip").onclick = (e) => { e.preventDefault(); downloadZip(slug); };
    el.querySelector(".s3redo").onchange = async (e) => {
      if (!e.target.value || !confirm(`Forget ${e.target.value} (and what was made from it)? Re-running pays again.`)) return;
      await post("/api/3d/item/update", { slug, redo: e.target.value }); refresh();
    };
    el.querySelector(".s3del").onclick = async () => {
      if (!confirm("Delete this model and its files from this device?")) return;
      await post("/api/3d/delete", { slug }); refresh();
    };
  });
}

async function priceAndRun(slugs) {
  const est = await post("/api/3d/estimate", { slugs });
  if (est.error) return s3say(est.error, "bad");
  if (!est.total) { s3say("Nothing left to pay for — starting any unfinished downloads."); }
  else if (!confirm(`Spend ${est.total} Meshy credits? (${est.spent} of ${est.budget} budget used)`)) return;
  const run = await post("/api/3d/run", { slugs, confirm_total: est.total });
  if (run.error) return s3say(run.error, "bad");
  s3say(`Started: ${run.started.join(", ") || "already running"}. Models take a few minutes each.`);
  poll();
}

function poll() {
  clearTimeout(view.poller);
  view.poller = setTimeout(async () => {
    const st = await refresh();
    if ((st.items || []).some((i) => i.running)) poll();
  }, 4000);
}

function lockedLook() { return view.looks.find((l) => l.locked) || view.chosen || PRESETS[0]; }

async function renderSheets(slug) {
  const item = view.items.find((i) => i.slug === slug);
  const look = lockedLook();
  try {
    s3say(`Rendering ${item.name} in “${look.name}”…`);
    const sheets = await sheetsFor(item, look);
    const saved = await post("/api/3d/sheets", { slug, look: look.name, sheets });
    if (saved.error) throw new Error(saved.error);
    s3say(`${item.name}: ${saved.written.length} sheets rendered in “${look.name}”. Last Omen zip is ready.`, "good");
  } catch (e) { s3say(String(e.message || e), "bad"); }
}

function downloadZip(slug) {
  const look = lockedLook();
  location.href = `/api/3d/omen.zip?slug=${encodeURIComponent(slug)}&look=${encodeURIComponent(look.name)}`;
}

// ---- looks: the compare screen
async function startCompare() {
  const cast = view.items.filter((i) => SPOTS[i.slug] && (i.files || []).some((f) => f.endsWith(".glb")));
  if (!cast.length) return s3say("No bake-off models downloaded yet.", "bad");
  s3say("Loading models…");
  try {
    stage = await buildStage(cast);
  } catch (e) { return s3say(`Could not load a model: ${e.message || e}`, "bad"); }
  lookCache.clear();
  const looks = [...PRESETS, ...view.looks.filter((l) => !PRESETS.some((p) => p.name === l.name))];
  $("#s3-compare").innerHTML = looks.map((l, i) => `
    <figure class="s3look" data-i="${i}"><canvas></canvas>
      <figcaption><b>${l.name}</b> <span class="hint">${l.px}px · ${l.colours} col · ${l.outline}${l.bands ? " · " + l.bands + " bands" : ""}</span>
        <button type="button" class="link s3choose">choose</button></figcaption></figure>`).join("");
  view.shown = looks;
  $("#s3-compare").querySelectorAll(".s3look").forEach((fig) => {
    fig.querySelector(".s3choose").onclick = () => choose(view.shown[+fig.dataset.i]);
  });
  s3say(`${cast.length} models on the board, ${looks.length} looks.`);
  tick();
}

function tick() {
  clearTimeout(view.timer);
  if (!stage || $("#studio").hidden) return;
  const facing = $("#s3-facing").value;
  document.querySelectorAll("#s3-compare .s3look").forEach((fig) => {
    renderLook(view.shown[+fig.dataset.i], facing, view.t, fig.querySelector("canvas"));
  });
  if ($("#s3-animate").checked) { view.t = (view.t + 1 / 16) % 1; view.timer = setTimeout(tick, 125); }
}

// ---- the mix form: start from the chosen look, change anything, lock it
const FIELDS = [["px", "number"], ["colours", "number"], ["sat", "number"], ["tint", "triple"], ["outline", ["none", "dark", "heavy", "colour"]],
  ["outlineColour", "color"], ["bands", "number"], ["sun.colour", "color"], ["sun.intensity", "number"], ["sun.dir", "triple"],
  ["ambient.colour", "color"], ["ambient.intensity", "number"]];
const getPath = (o, p) => p.split(".").reduce((a, k) => (a ? a[k] : undefined), o);
const setPath = (o, p, v) => { const ks = p.split("."); const last = ks.pop(); ks.reduce((a, k) => (a[k] = a[k] || {}), o)[last] = v; };

function choose(look) {
  view.chosen = JSON.parse(JSON.stringify(look));
  $("#s3-mix").open = true;
  $("#s3-mixform").innerHTML = `<div class="row wide"><label>name</label><input data-f="name" type="text" value="${look.name}"></div>` +
    FIELDS.map(([f, kind]) => {
      const v = getPath(look, f);
      if (Array.isArray(kind)) return `<div class="row"><label>${f}</label><select data-f="${f}">${kind.map((k) => `<option ${k === v ? "selected" : ""}>${k}</option>`).join("")}</select></div>`;
      if (kind === "triple") return `<div class="row"><label>${f}</label><input data-f="${f}" data-kind="triple" type="text" value="${(v || [1, 1, 1]).join(", ")}"></div>`;
      return `<div class="row"><label>${f}</label><input data-f="${f}" type="${kind}" step="0.05" value="${v ?? (kind === "color" ? "#000000" : 0)}"></div>`;
    }).join("");
  s3say(`Chosen: ${look.name}. Change anything below, Preview, then Lock.`);
}

function mixed() {
  const look = JSON.parse(JSON.stringify(view.chosen || PRESETS[0]));
  document.querySelectorAll("#s3-mixform [data-f]").forEach((el) => {
    const f = el.dataset.f;
    let v = el.value;
    if (el.dataset.kind === "triple") v = v.split(",").map((x) => +x.trim() || 0).slice(0, 3);
    else if (el.type === "number") v = +v;
    setPath(look, f, v);
  });
  look.px = Math.max(24, Math.min(120, Math.round(look.px)));
  look.colours = Math.max(4, Math.min(64, Math.round(look.colours)));
  return look;
}

// ---- keys (Keys sheet, block 4)
async function meshyKey(action) {
  const out = $("#kr-meshy");
  if (action === "save") { const r = await post("/api/3d/key", { key: $("#in-meshy").value }); $("#in-meshy").value = ""; out.textContent = r.error || "Saved."; }
  if (action === "forget") { await post("/api/3d/key", { key: "" }); out.textContent = "Forgotten on this device."; }
  if (action === "test") {
    out.textContent = "Testing…";
    const r = await post("/api/3d/key/test");
    out.textContent = r.error ? `✗ ${r.error}` : `✓ Meshy answers: ${r.balance} credits (${r.monthly} monthly, ${r.permanent} permanent).`;
    if (!r.error) $("#s3-balance").textContent = `${r.balance} cr at Meshy`;
  }
  refresh();
}

function anyFormAnims() {
  return [...document.querySelectorAll("#s3-anims input:checked")].map((i) => i.value);
}

function wire() {
  if (!$("#studio")) return;
  $("#s3-anims").innerHTML = ["idle", "walk", "attack", "hit", "death", "cast"].map((a) =>
    `<label class="tick"><input type="checkbox" value="${a}" ${a !== "cast" ? "checked" : ""}> ${a}</label>`).join("");
  $("#meshysave").onclick = () => meshyKey("save");
  $("#meshytest").onclick = () => meshyKey("test");
  $("#meshyforget").onclick = () => meshyKey("forget");
  $("#s3-budgetsave").onclick = async () => { await post("/api/3d/budget", { budget: +$("#s3-budget").value }); refresh(); };
  $("#s3-budgetreset").onclick = async () => {
    if (confirm("Reset the spent counter to 0? (Meshy's own balance is unaffected.)")) { await post("/api/3d/budget", { budget: +$("#s3-budget").value, reset: true }); refresh(); }
  };
  $("#s3-bake").onclick = async () => {
    const r = await post("/api/3d/bakeoff");
    if (r.error) return s3say(r.error, "bad");
    view.estimate = r.estimate;
    $("#s3-bakeprice").textContent = `${r.estimate.total} credits for what is left (${r.estimate.spent} of ${r.estimate.budget} budget used)`
      + (r.estimate.fits ? "" : " — over budget: raise it first");
    $("#s3-bakego").hidden = !r.estimate.total || !r.estimate.fits;
    $("#s3-bakego").textContent = `Spend ${r.estimate.total} credits`;
    refresh();
  };
  $("#s3-bakego").onclick = () => priceAndRun(view.estimate.lines.map((l) => l.slug));
  $("#s3-create").onclick = async () => {
    const r = await post("/api/3d/item", { name: $("#s3-name").value, kind: $("#s3-kind").value, body: $("#s3-body").value,
      description: $("#s3-desc").value, anims: anyFormAnims() });
    if (r.error) return s3say(r.error, "bad");
    $("#s3-name").value = ""; $("#s3-desc").value = ""; s3say(`Added ${r.item.name}. Press “Run remaining” on its card.`); refresh();
  };
  $("#s3-render").onclick = startCompare;
  $("#s3-facing").onchange = () => { if (!$("#s3-animate").checked) tick(); };
  $("#s3-animate").onchange = tick;
  $("#s3-mixpreview").onclick = () => {
    const look = mixed();
    lookCache.delete(look.name);
    const i = view.shown ? view.shown.findIndex((l) => l.name === look.name) : -1;
    if (i >= 0) view.shown[i] = look; else if (view.shown) { view.shown.push(look); startCompare(); return; }
    tick();
  };
  $("#s3-mixlock").onclick = async () => {
    const r = await post("/api/3d/look", { look: { ...mixed(), locked: true } });
    if (r.error) return s3say(r.error, "bad");
    s3say(`Locked: ${r.look.name}. Every model now renders its sheets through it.`, "good"); refresh();
  };
  window.addEventListener("ribbon", (e) => { if (e.detail === "studio") { refresh(); poll(); if (stage) tick(); } });
  refresh();
}

if (typeof document !== "undefined") wire();

// ---------------------------------------------------------------- headless hooks (GitHub Actions renders)
// tools/render.mjs drives these in headless Chrome: the same renderer as the page, no clicking.
async function contactSheet(images, cols = 2, width = 480) {
  const loaded = await Promise.all(images.map(([name, url]) => new Promise((ok) => {
    const img = new Image(); img.onload = () => ok([name, img]); img.src = url;
  })));
  const cellH = Math.max(...loaded.map(([, i]) => Math.round(i.height * width / i.width))) + 22;
  const c = document.createElement("canvas");
  c.width = cols * width; c.height = Math.ceil(loaded.length / cols) * cellH;
  const ctx = c.getContext("2d");
  ctx.fillStyle = "#10131a"; ctx.fillRect(0, 0, c.width, c.height);
  ctx.imageSmoothingEnabled = false;
  loaded.forEach(([name, img], i) => {
    const x = (i % cols) * width, y = Math.floor(i / cols) * cellH;
    ctx.drawImage(img, x, y + 20, width, Math.round(img.height * width / img.width));
    ctx.fillStyle = "#e6b84a"; ctx.font = "14px monospace"; ctx.fillText(`${i + 1} · ${name}`, x + 6, y + 15);
  });
  return c.toDataURL("image/png");
}

if (typeof window !== "undefined") {
  window.__s3 = {
    async compare(facing = "s", t = 0.2) {
      await refresh();
      const cast = view.items.filter((i) => SPOTS[i.slug] && (i.files || []).some((f) => f.endsWith(".glb")));
      if (!cast.length) throw new Error("no models on disk");
      stage = await buildStage(cast);
      lookCache.clear();
      const out = {};
      for (const look of [...PRESETS, ...view.looks.filter((l) => !PRESETS.some((p) => p.name === l.name))]) {
        const c = document.createElement("canvas");
        renderLook(look, facing, t, c);
        out[look.name] = c.toDataURL("image/png");
      }
      out.__contact = await contactSheet(Object.entries(out));
      return out;
    },
    async sheets(slug, lookName) {
      await refresh();
      const item = view.items.find((i) => i.slug === slug);
      const look = view.looks.find((l) => l.name === lookName) || PRESETS.find((l) => l.name === lookName) || lockedLook();
      const sheets = await sheetsFor(item, look);
      await post("/api/3d/sheets", { slug, look: look.name, sheets });
      return Object.keys(sheets);
    },
  };
}
