extends SceneTree
## Last Omen — "the courtyard" arena, assembled from the concept-derived Meshy assets.
##   godot --path . -s arena.gd -- OUT.png [W H]

const R := 1.0
const M := "/home/claude/arena/models/"
var out := "/home/claude/arena/courtyard.png"
var size := Vector2i(1080, 1920)
var tick := 0
var tile_h := 0.0
var cache := {}

# the board: (q, r) -> height tier. Missing = no tile (irregular outline).
var board := {}

func _init() -> void:
	var a := OS.get_cmdline_user_args()
	if a.size() > 0: out = a[0]
	if a.size() > 2: size = Vector2i(int(a[1]), int(a[2]))
	root.size = size

func hexp(q: int, r: int) -> Vector3:
	return Vector3(1.5 * R * q, 0, sqrt(3.0) * R * (r + 0.5 * float(q & 1)))

func top(q: int, r: int) -> float:
	return (int(board.get(Vector2i(q, r), 0)) + 0) * tile_h

func glb(name: String) -> Node3D:
	if not cache.has(name):
		var doc := GLTFDocument.new(); var st := GLTFState.new()
		doc.append_from_file(M + name + ".glb", st)
		cache[name] = [doc, st]
	var pair: Array = cache[name]
	var n: Node3D = (pair[0] as GLTFDocument).generate_scene(pair[1])
	for mi in n.find_children("*", "MeshInstance3D", true, false):
		(mi as MeshInstance3D).cast_shadow = GeometryInstance3D.SHADOW_CASTING_SETTING_ON
	return n

func aabb(n: Node) -> AABB:
	var box := AABB(); var first := true
	for c in n.find_children("*", "MeshInstance3D", true, false):
		var mi := c as MeshInstance3D
		var b: AABB = mi.global_transform * mi.get_aabb()
		box = b if first else box.merge(b); first = false
	return box

## A static prop, scaled so its WIDTH (x) is `width`, standing on y = base at `pos`, turned `yaw`.
func prop(name: String, pos: Vector3, width: float, yaw: float = 0.0, base: float = 0.0, squash: float = 1.0) -> Node3D:
	var holder := Node3D.new(); root.add_child(holder)
	var n := glb(name); holder.add_child(n)
	var b := aabb(n)
	var k: float = width / maxf(b.size.x, 0.001)
	n.scale = Vector3(k, k * squash, k)
	b = aabb(n)
	n.position = Vector3(-(b.position.x + b.size.x / 2), -b.position.y, -(b.position.z + b.size.z / 2))
	holder.position = pos + Vector3(0, base, 0)
	holder.rotation_degrees.y = yaw
	return holder

func attach(skel: Skeleton3D, bone: String, item: String, length: float, rot: Vector3, offset: Vector3) -> void:
	var probe := glb(item); root.add_child(probe)                     # measure at world scale, then let go
	var b := aabb(probe)
	var k: float = length / maxf(maxf(b.size.x, b.size.y), 0.001)
	probe.queue_free()
	var ba := BoneAttachment3D.new(); ba.bone_name = bone
	skel.add_child(ba)
	var n := glb(item); ba.add_child(n)
	n.scale = Vector3.ONE * k / maxf(ba.global_transform.basis.get_scale().x, 0.0001)
	n.rotation_degrees = rot
	n.position = offset

func unit(anim: String, q: int, r: int, height: float, yaw: float, t: float, armed: bool) -> void:
	var holder := Node3D.new(); root.add_child(holder)
	var n := glb(anim); holder.add_child(n)
	var rig_h := 1.6 if anim.begins_with("soldier") else 2.4
	n.scale = Vector3.ONE * (height / rig_h)
	holder.position = hexp(q, r) + Vector3(0, top(q, r), 0)
	holder.rotation_degrees.y = yaw
	var aps := n.find_children("*", "AnimationPlayer", true, false)
	if aps.size():
		var ap := aps[0] as AnimationPlayer
		var names := ap.get_animation_list()
		ap.get_animation(names[0]).loop_mode = Animation.LOOP_LINEAR
		ap.play(names[0]); ap.seek(t, true)
	if armed:
		var sk: Skeleton3D = n.find_children("*", "Skeleton3D", true, false)[0]
		attach(sk, "RightHand", "spear", 2.4, Vector3(0, 0, 90), Vector3(0, 0.0, 0))
		attach(sk, "LeftForeArm", "shield", 0.75, Vector3(0, 90, 0), Vector3(0, 0.12, 0.08))

func tile_overlay(q: int, r: int, colour: Color, ring: bool) -> void:
	var y := top(q, r) + 0.012
	if ring:
		for i in 6:
			var a0 := deg_to_rad(60.0 * i); var a1 := deg_to_rad(60.0 * (i + 1))
			var p0 := Vector3(cos(a0), 0, sin(a0)) * R * 0.9; var p1 := Vector3(cos(a1), 0, sin(a1)) * R * 0.9
			var seg := MeshInstance3D.new(); var bm := BoxMesh.new()
			bm.size = Vector3(p0.distance_to(p1), 0.03, 0.06); seg.mesh = bm
			var m := StandardMaterial3D.new(); m.albedo_color = colour
			m.emission_enabled = true; m.emission = colour; m.emission_energy_multiplier = 4.0
			m.shading_mode = BaseMaterial3D.SHADING_MODE_UNSHADED
			seg.material_override = m
			root.add_child(seg)
			seg.position = hexp(q, r) + (p0 + p1) / 2 + Vector3(0, y, 0)
			seg.rotation.y = -atan2(p1.z - p0.z, p1.x - p0.x)
	var mesh := CylinderMesh.new(); mesh.top_radius = R * 0.9; mesh.bottom_radius = R * 0.9
	mesh.height = 0.01; mesh.radial_segments = 6
	var m2 := StandardMaterial3D.new(); m2.albedo_color = Color(colour, 0.32)
	m2.transparency = BaseMaterial3D.TRANSPARENCY_ALPHA
	m2.emission_enabled = true; m2.emission = colour; m2.emission_energy_multiplier = 0.8
	m2.shading_mode = BaseMaterial3D.SHADING_MODE_UNSHADED
	var mi := MeshInstance3D.new(); mi.mesh = mesh; mi.material_override = m2
	root.add_child(mi)
	mi.position = hexp(q, r) + Vector3(0, y, 0); mi.rotation_degrees.y = 30

func build() -> void:
	# ---- the board, after the concept: a raised back tier for the golems, scattered steps, ragged rim
	for q in range(0, 7):
		for r in range(0, 6):
			board[Vector2i(q, r)] = 0
	for gone in [Vector2i(0, 0), Vector2i(6, 0), Vector2i(0, 5), Vector2i(6, 5), Vector2i(1, 5)]:
		board.erase(gone)
	for raised in [Vector2i(1, 0), Vector2i(2, 0), Vector2i(3, 0), Vector2i(4, 0), Vector2i(5, 0), Vector2i(0, 1), Vector2i(6, 2), Vector2i(5, 1)]:
		board[raised] = 1
	board[Vector2i(2, 0)] = 1; board[Vector2i(4, 0)] = 1
	# a tile: measure it once
	var probe := prop("hex_tile", Vector3(0, -50, 0), 2.0 * R * 0.985)
	tile_h = aabb(probe).size.y
	probe.queue_free()
	for key in board.keys():
		var tier: int = board[key]
		for level in range(0, tier + 1):
			var tile := prop("hex_tile", hexp(key.x, key.y), 2.0 * R * 0.985, 0.0, (level - 1) * tile_h)
			tile.rotation_degrees.y = [0.0, 60.0, 120.0][(key.x * 7 + key.y * 3 + level) % 3]
	# the courtyard floor below the board: packed earth, one tier down, ending at the back wall
	var back_z := hexp(0, -1).z + 0.35
	var ground := MeshInstance3D.new(); var pm := PlaneMesh.new(); pm.size = Vector2(24, 18); ground.mesh = pm
	var gm := StandardMaterial3D.new(); gm.albedo_color = Color("8f7a5a"); gm.roughness = 1.0
	ground.material_override = gm; root.add_child(ground); ground.position = Vector3(4.5, -tile_h, back_z + 9.0)
	var rng := RandomNumberGenerator.new(); rng.seed = 5
	# fallen blocks where the board meets the floor
	for key in board.keys():
		for d in [Vector2i(1, 0), Vector2i(-1, 0), Vector2i(0, 1), Vector2i(1, -1), Vector2i(-1, 1)]:
			var nb: Vector2i = key + d
			if board.has(nb) or rng.randf() > 0.3: continue
			prop("rubble", hexp(nb.x, nb.y) + Vector3(rng.randf_range(-0.3, 0.3), 0, rng.randf_range(-0.3, 0.3)),
					rng.randf_range(1.2, 1.8), rng.randf_range(0, 360), -tile_h)
	# ---- the walls that contain it
	for i in range(0, 3):
		prop("wall_banner", Vector3(0.2 + i * 3.6, 0, back_z), 3.8, 0.0, -0.8 * tile_h)
	prop("arch", Vector3(10.0, 0, back_z + 0.1), 4.0, -6.0, -0.8 * tile_h)
	prop("column", Vector3(7.9, 0, back_z + 1.1), 1.0, 0.0, -0.8 * tile_h)
	prop("wall_corner", Vector3(-1.9, 0, back_z - 0.2), 2.6, 0.0, -0.8 * tile_h)
	prop("wall_corner", Vector3(12.4, 0, back_z - 0.2), 2.6, -90.0, -0.8 * tile_h)
	for i in range(0, 3):
		prop("wall_banner", Vector3(12.2, 0, 1.6 + i * 3.6), 3.8, -90.0, -0.8 * tile_h)
	for i in range(0, 3):
		prop("wall_banner", Vector3(-2.0, 0, 1.6 + i * 3.6), 3.8, 90.0, -0.8 * tile_h)
	prop("barrels", Vector3(-0.6, 0, back_z + 1.3), 1.6, 20.0, -tile_h)
	prop("barrels", Vector3(11.0, 0, 5.2), 1.5, -70.0, -tile_h)
	for x in [-0.5, 3.0, 6.4, 9.0, 12.5]:
		prop("cypress", Vector3(x, 0, back_z - 2.6 - rng.randf() * 1.5), rng.randf_range(1.1, 1.5), 0.0, -0.8 * tile_h)
	# foreground: the stairs leaving the board, a low broken wall, big soft bushes
	prop("stairs", hexp(1, 5) + Vector3(-0.2, 0, 0.7), 2.4, 180.0, -tile_h)
	for i in range(0, 2):
		prop("wall_banner", Vector3(5.4 + i * 3.6, 0, hexp(0, 6).z + 0.9), 3.8, 180.0, -tile_h, 0.5)
	for b in [[-0.8, 2.6], [10.4, 2.8], [3.4, 2.2]]:
		prop("bush", Vector3(b[0], 0, hexp(0, 6).z + 2.6), b[1], rng.randf_range(0, 360), -tile_h)
	# ---- the cast
	unit("golem_idle", 2, 0, 3.3, 8, 0.2, false)
	unit("golem_attack", 4, 0, 3.3, -10, 0.55, false)
	unit("soldier_idle", 1, 3, 1.9, 172, 0.1, true)
	unit("soldier_idle", 2, 4, 1.9, 182, 0.4, true)
	unit("soldier_attack", 3, 4, 1.9, 178, 0.3, true)
	unit("soldier_idle", 5, 4, 1.9, 190, 0.7, true)
	# ---- the game's overlays: selection ring + move range
	tile_overlay(3, 4, Color("d8f2ff"), true)
	for m in [Vector2i(3, 3), Vector2i(2, 2), Vector2i(3, 2), Vector2i(4, 3), Vector2i(4, 2), Vector2i(2, 3)]:
		tile_overlay(m.x, m.y, Color("7cc4ff"), false)

func world() -> void:
	var env := Environment.new()
	var sky := Sky.new(); var sm := ProceduralSkyMaterial.new()
	sm.sky_top_color = Color("9ab4cf"); sm.sky_horizon_color = Color("f2d2a8")
	sm.ground_horizon_color = Color("c9a97e"); sm.ground_bottom_color = Color("6b5a44")
	sky.sky_material = sm
	env.background_mode = Environment.BG_SKY; env.sky = sky
	env.ambient_light_source = Environment.AMBIENT_SOURCE_SKY; env.ambient_light_energy = 0.45
	env.tonemap_mode = Environment.TONE_MAPPER_AGX; env.tonemap_exposure = 0.92
	env.ssao_enabled = true; env.ssao_radius = 0.8; env.ssao_intensity = 2.5
	env.glow_enabled = true; env.glow_intensity = 0.5; env.glow_bloom = 0.05
	env.fog_enabled = true; env.fog_light_color = Color("f0d2aa"); env.fog_density = 0.006
	env.adjustment_enabled = true; env.adjustment_saturation = 1.2; env.adjustment_contrast = 1.12
	var we := WorldEnvironment.new(); we.environment = env; root.add_child(we)
	var sun := DirectionalLight3D.new()
	sun.light_color = Color("ffc98a"); sun.light_energy = 3.0
	sun.shadow_enabled = true; sun.shadow_blur = 2.0; sun.directional_shadow_max_distance = 45
	root.add_child(sun)
	sun.look_at_from_position(Vector3(16, 12, -12), Vector3(4.5, 0, 4.5), Vector3.UP)
	# the painted distance: one big card behind the walls, turned to the camera, untouched by light and fog
	var img := Image.load_from_file("/home/claude/arena/backdrop_courtyard.png")
	var card := MeshInstance3D.new(); var qm := QuadMesh.new(); qm.size = Vector2(44, 24.75); card.mesh = qm
	var cm := StandardMaterial3D.new(); cm.albedo_texture = ImageTexture.create_from_image(img)
	cm.shading_mode = BaseMaterial3D.SHADING_MODE_UNSHADED; cm.disable_fog = true
	card.material_override = cm; card.cast_shadow = GeometryInstance3D.SHADOW_CASTING_SETTING_OFF
	root.add_child(card)
	card.position = Vector3(4.6, 2.2, -11.5)
	card.rotation_degrees.x = 0
	env.background_mode = Environment.BG_COLOR; env.background_color = Color("c9b8c8")
	var cam := Camera3D.new()
	cam.keep_aspect = Camera3D.KEEP_WIDTH; cam.fov = 58
	root.add_child(cam)
	var c := Vector3(4.6, 0.6, 3.6)
	var eye := c + Vector3(0, 7.4, 7.6)
	if OS.get_cmdline_user_args().has("close"):
		c = hexp(3, 4) + Vector3(0, 1.0, 0); eye = c + Vector3(1.2, 1.2, 3.0)
	cam.look_at_from_position(eye, c, Vector3.UP)
	var at := CameraAttributesPractical.new()
	at.dof_blur_far_enabled = true; at.dof_blur_far_distance = 13.5; at.dof_blur_far_transition = 4.0
	at.dof_blur_near_enabled = true; at.dof_blur_near_distance = 8.0; at.dof_blur_near_transition = 2.0
	at.dof_blur_amount = 0.09
	cam.attributes = at
	cam.current = true

func _process(_d: float) -> bool:
	tick += 1
	if tick == 1:
		build(); world(); return false
	if tick == 24:
		root.get_texture().get_image().save_png(out); return true
	return false
