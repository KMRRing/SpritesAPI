extends SceneTree
## Writes one editable arena scene per act-1 board for a biome:  res://arenas/<biome>/<Board>.tscn
## Run:  godot --headless --path . -s tools/build_arenas.gd   (BIOME=rictus_borderlands, ONLY=<board name>)
## Boards come straight from BattleMaps.gd (copied from Last Omen), filtered to what act 1 can roll.

func _process(_d: float) -> bool:
	var biome := OS.get_environment("BIOME") if OS.has_environment("BIOME") else "rictus_borderlands"
	var recipe: Dictionary = JSON.parse_string(FileAccess.get_file_as_string("res://arenas/%s/recipe.json" % biome))
	for map_name in BattleMaps.COMMON:
		if not BattleMaps._map_allowed(map_name, 1, "hard"): continue          # act 1 only
		if OS.has_environment("ONLY") and OS.get_environment("ONLY") != map_name: continue
		var gen := ArenaGen.new(self)
		var scene := gen.build(map_name, BattleMaps.COMMON[map_name], recipe)
		var packed := PackedScene.new()
		var out := "res://arenas/%s/%s.tscn" % [biome, map_name.replace(" ", "")]
		print(map_name, ": pack ", packed.pack(scene), " save ", ResourceSaver.save(packed, out))
		scene.free()
	return true
