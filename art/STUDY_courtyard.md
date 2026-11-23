# Last Omen — art direction study: "the courtyard"

Reference: `art/concept_courtyard.png` (the chosen concept). Sister concepts: `concept_floating.png`,
`concept_desert_night.png`. Style rule for the whole game: **chunky low-poly shapes with bevelled edges and soft
hand-painted textures for everything that is played on; painted, atmospheric depth for everything behind it.**

## 1. The board is not on a flat surface — it IS the ground

- Every hex is its own **stone block**: a flat-top hexagonal prism, bevelled edges, worn pale top, darker
  weathered sides. Blocks never quite touch — a thin dark seam reads the grid without any drawn lines.
- **Three height tiers.** Floor tiles; tiles one step up (≈⅓ of a hex width); and a high back tier where the
  golems stand, rising toward the wall. The steps are whole blocks, so units always stand on a flat top.
- **No board edge.** The outline is irregular. At the rim, tiles give way to loose blocks, rubble, grass tufts and
  wall footings, so the grid dissolves into the courtyard instead of ending.
- **The world continues**: the stairs leave the board at the front, the arch opens to the mountains. The arena is
  a place, not a table.

## 2. How it is framed (four layers, front to back)

1. **Foreground** — big out-of-focus blocks and bushes at the bottom edge (tilt-shift blur). Frames the phone.
2. **The playfield** — sharp, highest contrast, warmest light.
3. **The walls** — back and right side walls with crenellations, ivy, two navy banners, the arch and a column;
   barrels and crates along their foot. Low wall in front. They *contain* the fight.
4. **The distance** — soft painted mountains and cypress trees in haze. This is a painted backdrop, not geometry.

## 3. Camera and light

- High three-quarter view, ~50–55° down, mild perspective (not orthographic), portrait.
- Strong tilt-shift depth of field: sharp middle, blurred top and bottom — the "miniature" read.
- Golden hour: warm sun from back-right, long soft shadows toward the camera, cool sky fill, deep ambient
  occlusion in seams and under ivy, gentle bloom on runes and on the selection glow.

## 4. Units

- Same chunky low-poly language as the arena. Soldiers ≈ 0.7 hex tall; golems ≈ 1.3.
- **Team colours carry the read**: the player in navy and bronze with a gold emblem (matches the banners);
  the enemy literally made of the arena's sandstone, lit by gold runes. Every faction needs that rule.
- Units stand on their own tile's top, so they sit at different heights. Everything that follows a unit — health
  bars, damage numbers, intent markers — must follow that height too.

## 5. On-board UI

- Selected tile: a crisp glowing white-cyan hex outline. Move range: translucent cool-blue fill with a soft rim.
- Both sit on each tile's own top, at its height — never one flat overlay over the board.
- Nothing else drawn on the board: no grid lines, no hard frames.

## 6. Screen UI (to design)

Today's slate-grey rectangles will clash with this world. Direction:
- Palette from the scene: sandstone `#C9A97E`, banner navy `#2E3B57`, emblem gold `#E3B85C`, ivy `#5E7A3A`,
  ink `#2A2118`.
- Top bar as hanging banners (navy cloth, gold trim); bottom hand as illustrated parchment cards in stone frames;
  a serif display face for names and numbers; thin bronze dividers. Keep it light — the diorama is the star.

## 7. What it means for the game (spec before any code)

- **Map data** gains per-hex height tier (0–2), tile kind, and rim dressing; boards may be irregular with holes.
- **Arenas**: ~20 scenes (courtyard, floating island, desert ruin, forest…), each = walls/props kit + backdrop +
  light + camera, with the board placed into it. Tiles and props reused across arenas.
- **Units** become 3D models with animations; weapons attached to the hand bone; placed at tile-top height.
- **Overlays and HUD-in-world** follow tile height. Camera gets depth of field.
- **UI** reskin through one Godot Theme plus card frames.

## 8. Open questions for Korbi

1. Is height **tactical** (high ground: range, defence, line of sight) or **cosmetic**?
2. Target platform: phone, PC, or both? (Sets the polygon and effects budget.)
