extends SceneTree
## Writes res://arenas/rictus_borderlands/courtyard.tscn — the Rictus · Borderlands courtyard as an ordinary, editable
## Godot scene. Every tile, wall and prop is its own node (an instance of its .glb), so the map is finished by hand in
## the editor from here on. Run once:  godot --headless --path . -s tools/build_courtyard.gd
##
## Conventions the game reads (main.gd):
##   Board/Tile_q_r   one stone block per hex; the block's TOP is the tile's height. Move it up/down to change height.
##   Spawns/<team>_<kind>_q_r   Marker3D where a unit starts (team: player / enemy).
##   Camera rig, sun, environment and the painted backdrop live in the scene too, so look is edited where it is seen.

const R := 1.0
const OUT := "res://arenas/rictus_borderlands/courtyard.tscn"
var scene: Node3D
var tile_h := 0.0
var floor_y := 0.0

func hexp(q: int, r: int) -> Vector3:
	return Vector3(1.5 * R * q, 0, sqrt(3.0) * R * (r + 0.5 * float(q & 1)))

func aabb(n: Node) -> AABB:
	var box := AABB(); var first := true
	for c in n.find_children("*", "MeshInstance3D", true, false):
		var b: AABB = (c as MeshInstance3D).global_transform * (c as MeshInstance3D).get_aabb()
		box = b if first else box.merge(b); first = false
	return box

func group(name: String) -> Node3D:
	var g := Node3D.new(); g.name = name; scene.add_child(g); g.owner = scene
	return g

## Instance a model under `parent`, scaled so its width is `width` (height × squash), base on y = `base`.
## The instance node itself carries the transform, so moving it in the editor moves the whole piece.
func put(parent: Node3D, model: String, name: String, pos: Vector3, width: float, yaw: float = 0.0,
		base: float = 0.0, squash: float = 1.0) -> Node3D:
	var n: Node3D = (load("res://models/%s.glb" % model) as PackedScene).instantiate()
	n.name = name
	parent.add_child(n); n.owner = scene
	n.scale = Vector3.ONE; n.position = Vector3.ZERO; n.rotation = Vector3.ZERO
	var b := aabb(n)
	var k: float = width / maxf(b.size.x, 0.001)
	var centre := Vector3(b.position.x + b.size.x / 2, b.position.y, b.position.z + b.size.z / 2)
	n.scale = Vector3(k, k * squash, k)
	n.rotation_degrees.y = yaw
	# put the footprint centre at pos, the bottom at base
	var off := n.transform.basis * centre
	n.position = pos + Vector3(0, base, 0) - off
	return n

## One wall run from a to b, built of `model` pieces sized so they stand `ratio` hex-widths tall on screen
## (or, with a negative ratio, that many world units tall),
## turned so their face looks toward `inside`.
func run(parent: Node3D, model: String, label: String, a: Vector3, b: Vector3, ratio: float, cam: Camera3D,
		W: float, inside: Vector3, base: float) -> void:
	var probe: Node3D = (load("res://models/%s.glb" % model) as PackedScene).instantiate(); root.add_child(probe)
	var pb := aabb(probe)
	var mid := (a + b) / 2 + Vector3(0, base, 0)
	var ph := cam.unproject_position(mid).distance_to(cam.unproject_position(mid + Vector3(0, pb.size.y, 0)))
	var k: float = ratio * W / maxf(ph, 1.0) if ratio > 0 else -ratio / pb.size.y   # ratio < 0: a world height
	probe.queue_free()
	var length := pb.size.x * k
	var span := b - a; span.y = 0
	var n := maxi(1, int(round(span.length() / (length * 0.97))))
	var yaw := rad_to_deg(-atan2(span.z, span.x))
	var face := Vector3(sin(deg_to_rad(yaw)), 0, cos(deg_to_rad(yaw)))      # the piece's +z after turning
	if face.dot(inside - mid) < 0: yaw += 180.0
	for i in n:
		var p := a + span * ((i + 0.5) / n)
		put(parent, model, "%s%d" % [label, i + 1], p, length, yaw, base)

## The front wall: a diagonal across the hex rows, as in the concept, clear of every tile.
const FRONT_A := Vector3(3.2, 0, 11.9)
const FRONT_B := Vector3(11.8, 0, 8.0)
const FRONT_MID := (FRONT_A + FRONT_B) / 2
const FRONT_YAW := 24.4      # degrees; atan of the wall's run, so the floors meet under it
const LOW := 3.0      # how far the forecourt sits below the courtyard floor

func build_walls(walls: Node3D, cam: Camera3D, W: float, tops: Dictionary) -> void:
	var inside := hexp(3, 2)
	var back_z := hexp(0, 0).z - 1.7
	run(walls, "wall_banner", "WallBack", Vector3(-1.4, 0, back_z - 0.2), Vector3(6.6, 0, back_z - 1.0), 2.0, cam, W, inside, floor_y)
	put(walls, "wall_corner", "CornerBackLeft", Vector3(-2.4, 0, back_z - 0.1), 3.0, 0.0, floor_y)
	run(walls, "wall_banner", "WallLeft", Vector3(-1.9, 0, back_z + 1.0), Vector3(-1.6, 0, 9.4), 2.6, cam, W, inside, floor_y)
	run(walls, "arch", "Arch", Vector3(7.0, 0, back_z - 0.6), Vector3(10.6, 0, back_z + 1.4), 2.6, cam, W, inside, floor_y)
	run(walls, "column", "Column", Vector3(11.0, 0, back_z + 2.4), Vector3(11.4, 0, back_z + 2.6), 1.55, cam, W, inside, floor_y)
	run(walls, "wall_banner", "WallRight", Vector3(12.0, 0, back_z + 3.4), Vector3(12.6, 0, 8.8), 1.6, cam, W, inside, floor_y)
	# the way in: stairs off the front-left edge, low walls either side; the low front wall with its banner
	var low := floor_y - LOW
	var lip := 1.8                        # how far the front wall stands proud of the paving
	var stair := FRONT_A + Vector3(-1.5, 0, 0.7)                   # stairs climb in at the wall's near end
	run(walls, "stairs", "Stairs", stair + Vector3(-0.1, 0, 0), stair + Vector3(0.1, 0, 0), -(LOW - floor_y), cam, W, stair + Vector3(0, 0, 5), low)
	run(walls, "wall_banner", "StairWallL", stair + Vector3(-1.5, 0, -1.8), stair + Vector3(-1.6, 0, 1.8), -(LOW - floor_y + lip), cam, W, stair, low)
	run(walls, "wall_banner", "WallFront", FRONT_A, FRONT_B, -(LOW - floor_y + lip), cam, W, inside, low)

func spawn(parent: Node3D, label: String, q: int, r: int, top: float, yaw: float) -> void:
	var m := Marker3D.new(); m.name = "%s_%d_%d" % [label, q, r]
	parent.add_child(m); m.owner = scene
	m.position = hexp(q, r) + Vector3(0, top, 0); m.rotation_degrees.y = yaw

func _process(_d: float) -> bool:
	scene = Node3D.new(); scene.name = "Courtyard"; root.add_child(scene)
	var probe: Node3D = (load("res://models/hex_tile.glb") as PackedScene).instantiate(); root.add_child(probe)
	tile_h = aabb(probe).size.y * (2.0 * R * 1.03) / aabb(probe).size.x
	probe.queue_free()
	floor_y = -1.1 * tile_h
	# ---------------------------------------------------------------- the board (heights in tile-heights)
	var rows := {
		0: [-1.0, 0.9,  1.2,  0.9,  1.2,  0.9, -1.0],
		1: [ 0.6, 0.35, 0.35, 0.2,  0.35, 0.5,  0.9],
		2: [ 0.0, 0.0,  0.0,  0.0,  0.0,  0.2,  0.6],
		3: [ 0.3, 0.0,  0.0,  0.0,  0.0,  0.0,  0.3],
		4: [ 0.0, 0.0,  0.0,  0.0,  0.0,  0.0,  0.0],
		5: [-1.0,-1.0,  0.0,  0.0,  0.0,  0.3, -1.0],
	}
	var board := group("Board")
	var tops := {}
	for r in rows:
		for q in 7:
			var h: float = rows[r][q]
			if h < 0.0: continue
			tops[Vector2i(q, r)] = h * tile_h
			var span := h * tile_h - floor_y
			put(board, "hex_tile", "Tile_%d_%d" % [q, r], hexp(q, r), 2.0 * R * 1.03,
					[0.0, 60.0, 120.0][(q * 7 + r * 3) % 3], floor_y, span / tile_h)
	# ---------------------------------------------------------------- the floor beneath it
	var ground := MeshInstance3D.new(); ground.name = "Ground"
	var pm := PlaneMesh.new(); pm.size = Vector2(30, 17); ground.mesh = pm
	var gm := StandardMaterial3D.new(); gm.albedo_color = Color("8d7b62"); gm.roughness = 1.0
	ground.material_override = gm; scene.add_child(ground); ground.owner = scene
	# the courtyard floor and the low forecourt meet under the diagonal front wall
	var out := Vector3(sin(deg_to_rad(FRONT_YAW)), 0, cos(deg_to_rad(FRONT_YAW)))   # the wall's outward normal
	pm.size = Vector2(40, 26)
	ground.rotation_degrees.y = FRONT_YAW
	ground.position = FRONT_MID + Vector3(0, floor_y, 0) - out * 13.0
	var fore := ground.duplicate() as MeshInstance3D; fore.name = "Forecourt"     # the low yard the stairs come up from
	scene.add_child(fore); fore.owner = scene
	fore.mesh = PlaneMesh.new(); (fore.mesh as PlaneMesh).size = Vector2(40, 12)
	fore.rotation_degrees.y = FRONT_YAW
	fore.position = FRONT_MID + Vector3(0, floor_y - LOW, 0) + out * 6.0
	# ---------------------------------------------------------------- walls hugging the board
	# Laid as RUNS after the camera exists (see build_walls), so every piece is sized against the concept.
	var walls := group("Walls")
	# ---------------------------------------------------------------- props
	var props := group("Props")
	var back_z := hexp(0, 0).z - 1.6
	put(props, "barrels", "Barrels1", Vector3(-0.6, 0, back_z + 1.2), 1.4, 25.0, floor_y)
	put(props, "barrels", "Barrels2", Vector3(10.4, 0, back_z + 2.0), 1.3, -40.0, floor_y)
	var rng := RandomNumberGenerator.new(); rng.seed = 7
	var n := 0
	for key in tops.keys():
		for d in [Vector2i(1, 0), Vector2i(-1, 0), Vector2i(0, 1), Vector2i(0, -1), Vector2i(1, -1), Vector2i(-1, 1)]:
			var nb: Vector2i = key + d
			if tops.has(nb) or rng.randf() > 0.7: continue
			var off := hexp(nb.x, nb.y) - FRONT_MID
			if off.dot(Vector3(sin(deg_to_rad(FRONT_YAW)), 0, cos(deg_to_rad(FRONT_YAW)))) > -0.9: continue   # keep rubble inside the front wall
			n += 1
			put(props, "rubble", "Rubble%d" % n, hexp(nb.x, nb.y) + Vector3(rng.randf_range(-0.3, 0.3), 0, rng.randf_range(-0.3, 0.3)),
					rng.randf_range(1.3, 2.0), rng.randf_range(0, 360), floor_y)
	for i in 5:
		put(props, "cypress", "Cypress%d" % i, Vector3(-1.5 + i * 3.4, 0, back_z - 3.0 - rng.randf() * 1.5),
				rng.randf_range(1.1, 1.5), 0.0, floor_y)
	# the blurred foreground: bushes and tumbled blocks on the forecourt, right under the camera
	put(props, "bush", "BushFrontL", Vector3(0.2, 0, 14.4), 3.4, 30.0, floor_y - LOW)
	put(props, "bush", "BushFrontR", Vector3(9.6, 0, 12.8), 3.6, 120.0, floor_y - LOW)
	put(props, "rubble", "RubbleFrontA", Vector3(4.2, 0, 13.8), 2.6, 15.0, floor_y - LOW)
	put(props, "rubble", "RubbleFrontB", Vector3(7.4, 0, 13.6), 2.8, 200.0, floor_y - LOW)
	# grass in the joints of the paving
	for i in 18:
		var keys := tops.keys(); var k: Vector2i = keys[rng.randi() % keys.size()]
		var ang := deg_to_rad(60.0 * rng.randi_range(0, 5))
		var p := hexp(k.x, k.y) + Vector3(cos(ang), 0, sin(ang)) * R * 0.86
		put(props, "grass_tuft", "Grass%d" % i, p, rng.randf_range(0.35, 0.6), rng.randf_range(0, 360), tops[k] - 0.02)
	# ---------------------------------------------------------------- spawns (move these to re-stage the fight)
	var spawns := group("Spawns")
	spawn(spawns, "enemy_golem", 2, 0, tops[Vector2i(2, 0)], 8)
	spawn(spawns, "enemy_golem", 4, 0, tops[Vector2i(4, 0)], -10)
	for s in [[0, 4, 172], [1, 4, 182], [2, 4, 178], [4, 4, 190]]:
		spawn(spawns, "player_soldier", s[0], s[1], tops[Vector2i(s[0], s[1])], s[2])
	# ---------------------------------------------------------------- light, backdrop, camera
	var env := Environment.new()
	env.background_mode = Environment.BG_COLOR; env.background_color = Color("c9b8c8")
	env.ambient_light_source = Environment.AMBIENT_SOURCE_COLOR; env.ambient_light_color = Color("d9b494"); env.ambient_light_energy = 0.6
	env.tonemap_mode = Environment.TONE_MAPPER_AGX; env.tonemap_exposure = 1.0
	env.ssao_enabled = true; env.ssao_radius = 0.8; env.ssao_intensity = 1.6
	env.glow_enabled = true; env.glow_intensity = 0.5; env.glow_bloom = 0.05
	env.fog_enabled = true; env.fog_light_color = Color("f0d2aa"); env.fog_density = 0.002
	env.adjustment_enabled = true; env.adjustment_saturation = 1.2; env.adjustment_contrast = 1.08
	var we := WorldEnvironment.new(); we.name = "Environment"; we.environment = env
	scene.add_child(we); we.owner = scene
	var sun := DirectionalLight3D.new(); sun.name = "Sun"
	sun.light_color = Color("ffbf7f"); sun.light_energy = 3.0
	sun.shadow_enabled = true; sun.shadow_blur = 3.0; sun.shadow_opacity = 0.75; sun.directional_shadow_max_distance = 45
	scene.add_child(sun); sun.owner = scene
	sun.look_at_from_position(Vector3(19, 12, 9), Vector3(4.5, 0, 4.5), Vector3.UP)
	var card := MeshInstance3D.new(); card.name = "Backdrop"
	var qm := QuadMesh.new(); qm.size = Vector2(44, 24.75); card.mesh = qm
	var cm := StandardMaterial3D.new(); cm.albedo_texture = load("res://arenas/rictus_borderlands/backdrop.png")
	cm.shading_mode = BaseMaterial3D.SHADING_MODE_UNSHADED; cm.disable_fog = true
	card.material_override = cm; card.cast_shadow = GeometryInstance3D.SHADOW_CASTING_SETTING_OFF
	scene.add_child(card); card.owner = scene; card.position = Vector3(4.6, 3.0, -12.5)
	var pivot := Node3D.new(); pivot.name = "CameraPivot"; scene.add_child(pivot); pivot.owner = scene
	pivot.position = Vector3(4.3, 0.4, 5.0)
	var cam := Camera3D.new(); cam.name = "Camera"; cam.keep_aspect = Camera3D.KEEP_WIDTH; cam.fov = 26.5
	pivot.add_child(cam); cam.owner = scene
	cam.position = Vector3(0, 25.0 * sin(deg_to_rad(50.0)), 25.0 * cos(deg_to_rad(50.0)))
	cam.look_at_from_position(pivot.position + cam.position, pivot.position, Vector3.UP)
	var at := CameraAttributesPractical.new()
	at.dof_blur_far_enabled = true; at.dof_blur_far_distance = 28.0; at.dof_blur_far_transition = 5.0
	at.dof_blur_near_enabled = true; at.dof_blur_near_distance = 21.5; at.dof_blur_near_transition = 3.0
	at.dof_blur_amount = 0.09
	cam.attributes = at
	# ---------------------------------------------------------------- calibrate against the concept
	# Measured on art/concept_courtyard.png: on-screen height of each kind of object, in on-screen hex widths.
	var target := {"wall_banner": 1.5, "wall_corner": 2.6, "arch": 1.95, "column": 1.2, "barrels": 0.45,
			"stairs": 0.75, "cypress": 1.6, "bush": 0.6, "rubble": 0.3, "grass_tuft": 0.12}
	root.size = Vector2i(1080, 1920)
	var ref := hexp(3, 3) + Vector3(0, tops.get(Vector2i(3, 3), 0.0), 0)
	var W := cam.unproject_position(ref + Vector3(-R * 1.03, 0, 0)).distance_to(cam.unproject_position(ref + Vector3(R * 1.03, 0, 0)))
	print("hex on screen: ", W, " px wide")
	build_walls(walls, cam, W, tops)
	for holder in [props]:
		for piece in holder.get_children():
			var model := String((piece as Node).scene_file_path).get_file().get_basename()
			if not target.has(model) or String(piece.name).contains("Front"): continue
			var b := aabb(piece)
			var foot := Vector3(b.position.x + b.size.x / 2, b.position.y, b.position.z + b.size.z / 2)
			var h := cam.unproject_position(foot).distance_to(cam.unproject_position(foot + Vector3(0, b.size.y, 0)))
			var k: float = target[model] * W / maxf(h, 1.0)
			piece.scale *= k
			var b2 := aabb(piece)
			piece.position += foot - Vector3(b2.position.x + b2.size.x / 2, b2.position.y, b2.position.z + b2.size.z / 2)
	# units: their on-screen height in hex widths — soldier 0.85, golem 1.21 (body, blade excluded)
	var unit_target := {"soldier": 0.88, "golem": 1.3}
	var native := {"soldier": 1.6, "golem": 2.4}
	for kind in unit_target:
		var nh: float = native[kind]
		var h := cam.unproject_position(ref).distance_to(cam.unproject_position(ref + Vector3(0, nh, 0)))
		var size: float = nh * float(unit_target[kind]) * W / maxf(h, 1.0)
		for m in spawns.get_children():
			if String(m.name).contains(kind): m.set_meta("height", size)
		print(kind, " height ", size)
	# ---------------------------------------------------------------- save
	DirAccess.make_dir_recursive_absolute(ProjectSettings.globalize_path("res://arenas/rictus_borderlands"))
	var packed := PackedScene.new()
	var err := packed.pack(scene)
	print("pack ", err, " save ", ResourceSaver.save(packed, OUT))
	return true
