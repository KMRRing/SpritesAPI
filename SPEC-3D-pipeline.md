# SpritesAPI v0.56+ — 3D → sprite pipeline (Meshy)  ·  SPEC FOR SIGN-OFF

Status: draft, not built. Every number marked **[S]** needs your yes/no.

## Goal
Replace SpriteLab as the unit source. One rigged 3D model per unit → rendered by the app
into pixel sprite sheets for all 6 hex facings and every animation. The same character
from every angle, by construction.

## Where it lives
A fourth ribbon in SpritesAPI: **SpriteLab / Forge / 3D / View**. Nothing existing is removed.
Runs on the GPU PC (no work proxy). Meshy is cloud — the PC only renders.

## Stage 1 — Meshy client (Keys + credits)
- Keys panel gets a **Meshy key** row with Test (calls Meshy's balance check).
- Every Meshy call goes through one queue that shows **credits before it spends** and a
  running total. Hard stop at a per-session budget **[S] default 500 credits**, editable.
- Steps per unit, each a button, each resumable if the app closes:
  concept images (front + side) → multi-image to 3D (2K texture) → remesh → rig →
  animate. Results saved under `repo-data/3d/<Unit>/` (.glb + the images + a log).
- Animation set per unit **[S]: idle, walk, attack, hit, death, cast** (cast = casters only).

## Stage 2 — Renderer (in the app's page, three.js bundled — no internet needed)
- Fixed tactics camera, orthographic (no perspective shrink), **[S] 30° down-tilt**.
- **6 facings, flat-top hex directions: n, ne, se, s, sw, nw** (the game's grid is flat-top).
  All 6 rendered — no mirroring, so a shield stays on the correct arm.
- Rendered small, then pixel post: nearest-neighbour downscale, palette lock, outline.
- Output: one PNG sheet per facing × animation, named `<facing>_<anim>.png`
  (e.g. `s_attack.png`), square cells **[S] 128 px, figure ~96 px tall**, frames left→right,
  **[S] 8 fps, 6 frames** per animation (death holds its last frame).
- Old names keep working: `s_* ` also written as `front_*`, `n_*` as `back_*`, so the current
  game build loads them before the 6-facing game change lands.

## Stage 3 — Look bake-off (the "5–10 attempts")
- One test scene: a 7-hex patch + **[S] 3 units (humanoid melee, humanoid caster, one aeon)
  + 5 props (rock, ruin, banner, tree, brazier)**. Generated once: ~400 credits.
- **[S] 8 look presets**, rendered from the SAME models (free, instant). Each varies
  sprite size / palette / outline / light / shading on purpose:
  1. Octopath Dusk — 96 px, 32 warm colours, 1 px dark outline, low gold sun, soft
  2. Woodcut — 64 px, 12 colours, heavy outline, hard light, flat bands
  3. Tabletop — 96 px, 32 saturated, no outline, bright top light, smooth
  4. Grave Cold — 64 px, 16 cold colours, coloured outline, moonlight, flat
  5. Ember — 64 px, 16 colours, dark outline, firelight from below, flat
  6. Illuminated — 96 px, 24 colours, gold outline, even light, smooth
  7. Ash — 48 px, 8 colours, no outline, overcast, flat
  8. Chronicle — 96 px, 32 colours, 1 px dark outline, hard noon sun, 3 bands
- **Compare screen**: all 8 side by side at in-game size, units animating, facing slider.
  Pick one, or mix ("A's palette + D's outline") → saved as **the locked look**.
- Every later unit renders through the locked look. Changing it later = one click re-render.

## Stage 4 — To the game
- "→ game" pushes the sheets as today; an extra **"→ Last Omen zip"** writes them into a
  `sprite_assets/<Unit>/` folder you can drop into the project.
- Game side (`Sprites.gd`, 2 → 6 facings) = a separate Last Omen build, spec'd separately.

## Pass / fail for the pilot
- PASS: all 3 units render cleanly in 6 facings, idle + attack read clearly at in-game size,
  you pick a look. AEON: rig holds through attack without visible tearing at 96 px.
- FAIL on aeon rig → non-humanoid body types need another route (re-spec, don't spend more).

## Not in this spec
Batch roster runs (300 units), body-type sorting, self-hosted props (Hunyuan3D) — after the pilot.
