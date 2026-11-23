# SPEC — Biome arenas that host every act-1 board

Status: for sign-off. Rules code is untouched: the map text stays the single source of truth.

## 1. What act 1 actually rolls (stage 1, from BattleMaps.gd)

| Board | Size (cols × rows) | Mountains | Holes / voids | When |
|---|---|---|---|---|
| The Vale | 7 × 11 | 6 (side columns) | cut corners | normal |
| Open Field | 7 × 9 | 0 | cut corners | normal |
| The Waist | 7 × 9 | 2 | pinched middle (void sides rows 3–5) | normal |
| Broad Front | 9 × 5 | 0 | none — wide, shallow | normal |
| The Corridor | 3 × 9 | 0 | none — narrow lane | normal |
| Stepped Heights | 7 × 9 | 12 | cut corners | normal |
| The Bluff | 7 × 11 | 6 | cut corners | normal |
| Last Stand | 9 × 6 | 0 | gap in the player's line | boss |
| The Ruins | 9 × 9 | 18, scattered inside | cut corners | boss |
| The Arena | 7 × 7 | 0 | open hex inside the enemy ring, cut corners | boss |

Excluded (event-only, `paused`): Ambush Hollow, The Breach. Act 2+: Central Ridge, Highground Basin.

The tile types to draw:
- Fixed by the map: open, friendly start, enemy start, mountain (blocked), and void.
- Live, changing mid-fight: control (NONE / TEMPORARY / FULL).
- Placed during play: built structures (wall, door edges, tower, barricade, citadel, trap, landmark, fog).

**The finding that matters:** the courtyard I built is a 7 × 6 board, but act-1 boards run from 3 × 9 to 9 × 11. A hand-placed scene can't host them. Each biome has to be a **kit plus a generator** that builds the arena from whichever board rolled.

## 2. Biome = kit + recipe

**Kit** (Meshy, ~400 credits per biome, as costed before):
- floor tile, with 2–3 variants
- mountain piece: must read as "can't enter" (a raised ruin block, boulder or column cluster)
- void fill: rubble, pit or water, depending on the biome
- wall set: straight, corner, gate/arch set piece, stairs
- 6–10 props
- painted backdrop
- light preset: sun, ambient, fog, grade

**Recipe** (data, one file per biome): which piece goes where, plus the palette and the backdrop. Borderlands = the courtyard recipe. Steppe, swamp, desert, canyon, temperate forest, alpine, plains, forest and rocky mountains each get their own recipe over the same generator.

## 3. The generator (runs at battle start, from the map text)

1. **Tiles:** one block per cell. Elevation is **visual only** (proposal):
   - the friendly and enemy start rows stay flat
   - open ground varies by ≤ 0.35 of a tile
   - mountains are the only tall blocks
   - heights are seeded by map name, so a board always looks the same
2. **Voids:** voids inside the board become rubble or pits. Voids at the corners merge into the surround.
3. **Walls:** a run is traced around the board's outline, offset clear of every tile. Runs are drawn diagonally where the outline steps, as in the concept, so nothing clips.
   - The enemy end gets the set piece (arch/gate).
   - The player end gets the stairs, placed under the P hero, with the forecourt below.
4. **Props:** scattered only off-board, sized by the same on-screen ratios measured from the concept (soldier 0.88 hex, golem 1.3, back wall 1.35, arch 1.95, …).
5. **Camera:** fits the board's bounds per map, at the concept's 50° view.
   - On portrait the tall boards fill the screen.
   - Broad Front (9 × 5) and The Corridor (3 × 9) are the hard cases. Broad Front zooms out; The Corridor gets walls pressed in close.

## 4. Ally / enemy / control

Control changes mid-fight, so it can't be baked into tile art. It's a **live overlay** on top of the biome tile:
- an inset glow rim plus a faint wash, in the existing colours (friendly teal, enemy crimson)
- FULL control is solid
- TEMPORARY control pulses or is dashed
- mountains get no rim

The same overlay works on every biome.

Built structures (wall, tower, barricade, citadel, trap, landmark) are class/structure art, not biome art. Proposal: one shared model set, tinted per biome. Each biome doesn't get its own set.

## 5. Open decisions (yours)

1. Is height visual only (as proposed), or tactical (e.g. ranged +1 from high ground)? Tactical means a rules change plus a height row in every map.
2. Phone (portrait) or PC (landscape)? This decides the camera fit and how The Corridor and Broad Front look.
3. One shared structure set tinted per biome, or bespoke per biome? Bespoke costs roughly 10 biomes × 6 models.

## 6. Order of work after sign-off

1. Generator plus the Borderlands recipe. Prove all 10 act-1 boards in renders.
2. Control overlay.
3. Port it into Last Omen. The 3D arena replaces the current flat board; rules are untouched.
4. Kits for the other 9 act-1 biomes.
