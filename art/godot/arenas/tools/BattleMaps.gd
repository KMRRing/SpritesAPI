class_name BattleMaps
extends RefCounted
## 16.51: the battle-map pool. COMMON boards roll on every normal battle; ENCOUNTER boards are
## the dramatic, side-biased ones reserved for boss fights. Rows are the HexGrid.from_map_text
## glyph format (f/P friendly, e/E enemy, . open, ^ mountain, space void). Static-only.

## 16.70: some boards only appear from a given act (and difficulty) onward.
const TIER_ORDER := ["trivial", "easy", "medium", "hard", "boss"]
const MAP_GATES := {
	"Central Ridge": {"stage": 2},
	"Highground Basin": {"stage": 2, "tier": "hard"},
	"Ambush Hollow": {"paused": true},   # 16.76: only via specifically-chosen events
	"The Breach": {"paused": true},
}

const COMMON := {
	"The Vale": ["  eEe  ", " eeeee ", "eeeeeee", "e.....e",
		"^.....^", "^.....^", "^.....^", "f.....f",
		"fffffff", " fffff ", "  fPf  "],
	"Open Field": [" eeEee ", "eeeeeee", "e.....e", ".......",
		".......", ".......", "f.....f", "fffffff",
		" ffPff "],
	"The Waist": ["eeeEeee", "eeeeeee", ".e...e.", " ..... ",
		" ^...^ ", " ..... ", ".f...f.", "fffffff",
		"fffPfff"],
	"Central Ridge": ["  eEe  ", " eeeee ", "eeeeeee", "e.....e",
		"^^^^^^^", "e.....e", "f.....f", "fffffff",
		" fPf   "],
	"Broad Front": ["eeeeEeeee", ".........", ".........", ".........", "ffffPffff"],
	"The Corridor": ["eEe", "eee", "...", "...",
		"...", "...", "...", "fff",
		"fPf"],
	"Stepped Heights": ["  eEe  ", " eeeee ", "^eeeee^", "^^...^^",
		"..^.^..", "^^...^^", "^fffff^", " fffff ",
		"  fPf  "],
	"Highground Basin": [" ^^^^^ ", "^eeEee^", "^.....^", "^..^..^",
		"^..^..^", "^..^..^", "^.....^", "^fffff^",
		" ^fPf^ "],
	"The Bluff": ["  eEe  ", " eeeee ", "eeeeeee", "e.....e",
		"^..^..^", "^..^..^", "^..^..^", "f.....f",
		"fffffff", " fffff ", "  fPf  "],
}

const ENCOUNTER := {
	"Ambush Hollow": ["^^^^^^^", "^eeEee^", "^.....^", ".fffff.",
		".ffPff.", "^.....^", "^eeeee^", "^^^^^^^"],
	"The Breach": ["eeEeeee", "eeeeeee", "^^^.^^^", "...^...",
		".......", "fff.fff", "fffPfff"],
	"Last Stand": ["eeeeEeeee", ".........", "e.......e", "..ff ff..",
		"..fffff..", "...fPf..."],
	"The Ruins": [" e^eEe^e ", "e.^...^.e", ".^..^..^.", "..^...^..",
		"^..^.^..^", "..^...^..", ".f..^..f.", "f.^...^.f",
		" f^fPf^f "],
	"The Arena": ["  eee  ", " ee.ee ", "e..E..e", "e.....e",
		"e.....e", " ff.ff ", "  fPf  "],
}

## Join a map's rows into the newline-separated text HexGrid.from_map_text expects.
static func _join(rows: Array) -> String:
	var s := ""
	for i in rows.size():
		if i > 0:
			s += "\n"
		s += String(rows[i])
	return s

## A random common board (normal battles).
static func random_common(rng: RandomNumberGenerator) -> String:
	var keys := COMMON.keys()
	return _join(COMMON[keys[rng.randi() % keys.size()]])

## A random encounter board (boss fights — dramatic, deliberately biased).
static func random_encounter(rng: RandomNumberGenerator) -> String:
	var keys := ENCOUNTER.keys()
	return _join(ENCOUNTER[keys[rng.randi() % keys.size()]])

## 16.56: any board from either pool — every battle can roll any map.
static func random_any(rng: RandomNumberGenerator, stage: int = 1,
		tier: String = "medium", boss: bool = false) -> String:
	var keys: Array = COMMON.keys()
	if boss:   # 20.20: the dramatic ENCOUNTER boards roll ONLY on boss nodes
		keys.append_array(ENCOUNTER.keys())
	var allowed: Array = []
	for k in keys:
		if _map_allowed(String(k), stage, tier):
			allowed.append(k)
	if allowed.is_empty():
		allowed = keys
	var pick: String = allowed[rng.randi() % allowed.size()]
	if COMMON.has(pick):
		return _join(COMMON[pick])
	return _join(ENCOUNTER[pick])

## 16.70: is this board unlocked at the given act/difficulty?
static func _map_allowed(map_name: String, stage: int, tier: String) -> bool:
	if not MAP_GATES.has(map_name):
		return true
	var g: Dictionary = MAP_GATES[map_name]
	if g.get("paused", false):   # 16.76: never rolled randomly, only chosen by an event
		return false
	if stage < int(g.get("stage", 1)):
		return false
	if g.has("tier") and TIER_ORDER.find(tier) < TIER_ORDER.find(String(g["tier"])):
		return false
	return true

## A specific board by name, from either pool (for future encounter-map pairing).
static func by_name(map_name: String) -> String:
	if COMMON.has(map_name):
		return _join(COMMON[map_name])
	if ENCOUNTER.has(map_name):
		return _join(ENCOUNTER[map_name])
	return ""
