# SPEC — Biome arenas that host every act-1 board

Status: for sign-off. Rules code is untouched: the map text stays the single source of truth.

## 1. What an act-1 fight is (Encounter.gd, BattleMaps.gd, EncounterMap.gd)

A fight = **an encounter** (who the enemy fields, turn by turn) **on a board** (rolled separately, at random).

- **Encounter:** act-1 battle and MAJOR THREAT (elite) nodes roll from the same 15 encounters (`stage_battles(1)`). The node's tier only sets how long the enemy keeps reinforcing. Trivial and easy fights skip the ones with fortifications. Elites are the same encounters with +15 leader HP.
- **Board:** non-boss fights roll from the 7 act-1 common boards. Spawn slots (FL/FC/FR, SL/SC/SR, WL/WR, BK) resolve onto whichever board rolled.

That's 15 encounters × 7 boards = 105 possible act-1 fights. Out of scope: boss fights (Rictus, Pale Centurion, Warden; their own boards) and event fights (Ambush Hollow, The Breach).

**The 7 boards:**

| Board | Size (cols × rows) | Mountains (blocked) | Shape |
|---|---|---|---|
| The Vale | 7 × 11 | 6, side columns | cut corners |
| Open Field | 7 × 9 | 0 | cut corners |
| The Waist | 7 × 9 | 2 | pinched middle |
| Broad Front | 9 × 5 | 0 | wide and shallow |
| The Corridor | 3 × 9 | 0 | narrow lane |
| Stepped Heights | 7 × 9 | 12 | cut corners, terraced |
| The Bluff | 7 × 11 | 6 | cut corners |

**What the 15 encounters put on the board:**
- **Leaders (5):** The Grey Reeve, Thorne, Ser Halden, Bombardier Krast, High Confessor Vael.
- **Units (18):** Grunt, Marksman, Reaver, Ghoul, Shieldbearer, Crossbowman, Outrider, Skirmisher, Halberdier, Standard Bearer, Executioner, Sapper, Ironclad, Zealot, Flamecaller, Warcaster, Revenant, Bonecaller.
- **Fortifications (6):** Palisade, Rampart, Bone Wall, Ballista Turret, Pyre, Charnel Pit.
- **Spells (5), visual effects only:** volley, bolt, immolate, death knell, corpse blight.

**Tiles to draw:**
- From the board: open, friendly start, enemy start, mountain, void.
- Live during the fight: control (none / temporary / full).
- Placed during play: player-built structures (wall, door edges, tower, barricade, citadel, trap, landmark), plus fog.

**The finding that matters:** the courtyard is a 7 × 6 board, but act-1 boards run from 3 × 9 to 9 × 11. A hand-placed scene can't host them. Each biome has to be a **kit plus a generator** that builds the arena from whichever board rolled. The units and fortifications are the enemy army's models, not the biome's: they're built once and appear in every act-1 biome.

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

Meshy cost for the army, built once: 5 leaders + 18 units + 6 fortifications = 29 models. With rigs and animations, about 30–60 credits each, so roughly 1,200 credits. The fortifications don't need rigs and are cheaper.

## 6. Order of work after sign-off

1. Generator plus the Borderlands recipe. Prove all 7 boards in renders, each with a fortification encounter staged on it.
2. Control overlay.
3. Port it into Last Omen. The 3D arena replaces the current flat board; rules are untouched.
4. Kits for the other 9 act-1 biomes.
