extends Node3D
## Last Omen — courtyard preview. A playable look at the art direction, not the game:
##   left-click a soldier to select it, left-click a lit tile to walk there (A = attack pose)
##   right-drag to turn the camera, mouse wheel to zoom, D toggles depth of field.

const R := 1.0
const M := "res://models/"
var tile_h := 0.0
var cache := {}
var board := {}                       # Vector2i -> height tier
var units := {}                       # Vector2i -> unit dict {node, ap, team}
var selected := Vector2i(-99, -99)
var overlays: Array = []
var cam: Camera3D
var pivot: Node3D
var yaw := 0.0
var dist := 1.0
var dragging := false
var busy := false

# ------------------------------------------------------------------- geometry
func hexp(c: Vector2i) -> Vector3:
	return Vector3(1.5 * R * c.x, 0, sqrt(3.0) * R * (c.y + 0.5 * float(c.x & 1)))

func top(c: Vector2i) -> float:
	return float(board.get(c, 0.0)) * tile_h

func neighbours(c: Vector2i) -> Array:
	var odd := c.x & 1
	var d := [Vector2i(0, -1), Vector2i(0, 1), Vector2i(-1, -1 + odd), Vector2i(-1, odd), Vector2i(1, -1 + odd), Vector2i(1, odd)]
	var out := []
	for v in d: out.append(c + v)
	return out

func reach(from: Vector2i, steps: int) -> Array:
	var seen := {from: 0}; var frontier := [from]
	for s in steps:
		var next := []
		for c in frontier:
			for n in neighbours(c):
				if board.has(n) and not seen.has(n) and not units.has(n) \
						and absf(float(board[n]) - float(board[c])) <= 1.0:
					seen[n] = s + 1; next.append(n)
		frontier = next
	seen.erase(from)
	return seen.keys()

# ------------------------------------------------------------------- loading
func glb(name: String) -> Node3D:
	if not cache.has(name):
		var doc := GLTFDocument.new(); var st := GLTFState.new()
		doc.append_from_file(M + name + ".glb", st)
		cache[name] = [doc, st]
	var n: Node3D = (cache[name][0] as GLTFDocument).generate_scene(cache[name][1])
	for mi in n.find_children("*", "MeshInstance3D", true, false):
		(mi as MeshInstance3D).cast_shadow = GeometryInstance3D.SHADOW_CASTING_SETTING_ON
	return n

func aabb(n: Node) -> AABB:
	var box := AABB(); var first := true
	for c in n.find_children("*", "MeshInstance3D", true, false):
		var b: AABB = (c as MeshInstance3D).global_transform * (c as MeshInstance3D).get_aabb()
		box = b if first else box.merge(b); first = false
	return box

func prop(name: String, pos: Vector3, width: float, yaw_deg: float = 0.0, base: float = 0.0, squash: float = 1.0) -> Node3D:
	var holder := Node3D.new(); add_child(holder)
	var n := glb(name); holder.add_child(n)
	var b := aabb(n)
	var k: float = width / maxf(b.size.x, 0.001)
	n.scale = Vector3(k, k * squash, k)
	b = aabb(n)
	n.position = Vector3(-(b.position.x + b.size.x / 2), -b.position.y, -(b.position.z + b.size.z / 2))
	holder.position = pos + Vector3(0, base, 0)
	holder.rotation_degrees.y = yaw_deg
	return holder

func attach(skel: Skeleton3D, bone: String, item: String, length: float, rot: Vector3, offset: Vector3) -> void:
	var probe := glb(item); add_child(probe)
	var b := aabb(probe)
	var k: float = length / maxf(maxf(b.size.x, b.size.y), 0.001)
	probe.queue_free()
	var ba := BoneAttachment3D.new(); ba.bone_name = bone
	skel.add_child(ba)
	var n := glb(item); ba.add_child(n)
	n.scale = Vector3.ONE * k / maxf(ba.global_transform.basis.get_scale().x, 0.0001)
	n.rotation_degrees = rot
	n.position = offset

## A unit = the idle model, with the walk and attack clips borrowed from their own files (same rig).
func unit(kind: String, c: Vector2i, height: float, yaw_deg: float, team: int) -> void:
	var holder := Node3D.new(); add_child(holder)
	var n := glb(kind + "_idle"); holder.add_child(n)
	n.scale = Vector3.ONE * (height / (1.6 if kind == "soldier" else 2.4))
	holder.position = hexp(c) + Vector3(0, top(c), 0)
	holder.rotation_degrees.y = yaw_deg
	var ap: AnimationPlayer = n.find_children("*", "AnimationPlayer", true, false)[0]
	var lib := AnimationLibrary.new()
	lib.add_animation("idle", ap.get_animation(ap.get_animation_list()[0]))
	for extra in ["walk", "attack"]:
		if ResourceLoader.exists(M + kind + "_" + extra + ".glb") or FileAccess.file_exists(M + kind + "_" + extra + ".glb"):
			var other := glb(kind + "_" + extra)
			var oap: AnimationPlayer = other.find_children("*", "AnimationPlayer", true, false)[0]
			lib.add_animation(extra, oap.get_animation(oap.get_animation_list()[0]))
			other.free()
	ap.add_animation_library("u", lib)
	for a in lib.get_animation_list():
		lib.get_animation(a).loop_mode = Animation.LOOP_LINEAR
	ap.play("u/idle"); ap.seek(randf() * 2.0, true)
	if kind == "soldier":
		var sk: Skeleton3D = n.find_children("*", "Skeleton3D", true, false)[0]
		attach(sk, "RightHand", "spear", 2.4, Vector3(0, 0, 90), Vector3.ZERO)
		attach(sk, "LeftForeArm", "shield", 0.75, Vector3(0, 90, 0), Vector3(0, 0.12, 0.08))
	units[c] = {"node": holder, "ap": ap, "team": team}

# ------------------------------------------------------------------- overlays
func clear_overlays() -> void:
	for o in overlays: o.queue_free()
	overlays.clear()

func overlay(c: Vector2i, colour: Color, ring: bool) -> void:
	var y := top(c) + 0.015
	var mesh := CylinderMesh.new(); mesh.top_radius = R * 0.9; mesh.bottom_radius = R * 0.9
	mesh.height = 0.01; mesh.radial_segments = 6
	var m := StandardMaterial3D.new(); m.albedo_color = Color(colour, 0.22 if not ring else 0.10)
	m.transparency = BaseMaterial3D.TRANSPARENCY_ALPHA
	m.emission_enabled = true; m.emission = colour; m.emission_energy_multiplier = 0.5
	m.shading_mode = BaseMaterial3D.SHADING_MODE_UNSHADED
	var mi := MeshInstance3D.new(); mi.mesh = mesh; mi.material_override = m
	add_child(mi); mi.position = hexp(c) + Vector3(0, y, 0); mi.rotation_degrees.y = 30
	overlays.append(mi)
	if ring:
		for i in 6:
			var a0 := deg_to_rad(60.0 * i); var a1 := deg_to_rad(60.0 * (i + 1))
			var p0 := Vector3(cos(a0), 0, sin(a0)) * R * 0.9; var p1 := Vector3(cos(a1), 0, sin(a1)) * R * 0.9
			var seg := MeshInstance3D.new(); var bm := BoxMesh.new()
			bm.size = Vector3(p0.distance_to(p1), 0.03, 0.06); seg.mesh = bm
			var sm := StandardMaterial3D.new(); sm.albedo_color = colour
			sm.emission_enabled = true; sm.emission = colour; sm.emission_energy_multiplier = 4.0
			sm.shading_mode = BaseMaterial3D.SHADING_MODE_UNSHADED
			seg.material_override = sm; add_child(seg)
			seg.position = hexp(c) + (p0 + p1) / 2 + Vector3(0, y, 0)
			seg.rotation.y = -atan2(p1.z - p0.z, p1.x - p0.x)
			overlays.append(seg)

func select(c: Vector2i) -> void:
	clear_overlays(); selected = c
	if not units.has(c): return
	overlay(c, Color("d8f2ff"), true)
	if units[c]["team"] == 0:
		for t in reach(c, 2): overlay(t, Color("7cc4ff"), false)

# ------------------------------------------------------------------- input
func pick(screen: Vector2) -> Vector2i:
	var from := cam.project_ray_origin(screen); var dir := cam.project_ray_normal(screen)
	var best := Vector2i(-99, -99); var best_d := 1e9
	for c in board.keys():
		var y := top(c)
		if absf(dir.y) < 1e-4: continue
		var t := (y - from.y) / dir.y
		if t < 0: continue
		var p := from + dir * t
		var d := Vector2(p.x - hexp(c).x, p.z - hexp(c).z).length()
		if d < R * 0.95 and t < best_d:
			best = c; best_d = t
	return best

func _unhandled_input(e: InputEvent) -> void:
	if e is InputEventMouseButton:
		var mb := e as InputEventMouseButton
		if mb.button_index == MOUSE_BUTTON_RIGHT: dragging = mb.pressed
		if mb.pressed and mb.button_index == MOUSE_BUTTON_WHEEL_UP: dist = clampf(dist * 0.9, 0.45, 1.6)
		if mb.pressed and mb.button_index == MOUSE_BUTTON_WHEEL_DOWN: dist = clampf(dist * 1.1, 0.45, 1.6)
		if mb.pressed and mb.button_index == MOUSE_BUTTON_LEFT and not busy:
			var c := pick(mb.position)
			if units.has(c): select(c)
			elif units.has(selected) and units[selected]["team"] == 0 and c in reach(selected, 2):
				walk(selected, c)
	elif e is InputEventMouseMotion and dragging:
		yaw = clampf(yaw - (e as InputEventMouseMotion).relative.x * 0.006, -1.2, 1.2)
	elif e is InputEventKey and e.pressed:
		if e.keycode == KEY_D:
			var at := cam.attributes as CameraAttributesPractical
			at.dof_blur_far_enabled = not at.dof_blur_far_enabled; at.dof_blur_near_enabled = at.dof_blur_far_enabled
		if e.keycode == KEY_A and units.has(selected):
			var ap: AnimationPlayer = units[selected]["ap"]
			if ap.has_animation("u/attack"):
				ap.play("u/attack")
				get_tree().create_timer(1.6).timeout.connect(func() -> void: ap.play("u/idle"))

func walk(from: Vector2i, to: Vector2i) -> void:
	busy = true
	var u: Dictionary = units[from]; units.erase(from); units[to] = u
	clear_overlays()
	var node: Node3D = u["node"]; var ap: AnimationPlayer = u["ap"]
	var target := hexp(to) + Vector3(0, top(to), 0)
	var flat := target - node.position; flat.y = 0
	node.rotation.y = atan2(flat.x, flat.z)
	if ap.has_animation("u/walk"): ap.play("u/walk")
	var tw := create_tween()
	tw.tween_property(node, "position", target, 0.45 * flat.length() / (1.6 * R))
	tw.finished.connect(func() -> void:
		ap.play("u/idle"); busy = false; select(to))

# ------------------------------------------------------------------- the arena
func _ready() -> void:
	# ---- the board, read off the concept: height is per tile, in tile-heights (one block, never a stack)
	var rows := {
		# q:    0     1     2     3     4     5     6
		0: [-1.0, 0.9,  1.2,  0.9,  1.2,  0.9, -1.0],
		1: [ 0.6, 0.35, 0.35, 0.2,  0.35, 0.5,  0.9],
		2: [ 0.0, 0.0,  0.0,  0.0,  0.0,  0.2,  0.6],
		3: [ 0.3, 0.0,  0.0,  0.0,  0.0,  0.0,  0.3],
		4: [ 0.0, 0.0,  0.0,  0.0,  0.0,  0.0,  0.0],
		5: [-1.0,-1.0,  0.0,  0.0,  0.0,  0.3, -1.0],
	}
	for r in rows:
		for q in 7:
			var h: float = rows[r][q]
			if h >= 0.0: board[Vector2i(q, r)] = h
	var probe := prop("hex_tile", Vector3(0, -50, 0), 2.0 * R * 0.985)
	tile_h = aabb(probe).size.y
	probe.queue_free()
	var floor_y := -1.1 * tile_h                                      # the courtyard floor, below the board
	for key in board.keys():
		var h: float = board[key]
		var span := h * tile_h - floor_y                              # one block from the floor to its top
		var tile := prop("hex_tile", hexp(key), 2.0 * R * 1.03, [0.0, 60.0, 120.0][(key.x * 7 + key.y * 3) % 3],
				floor_y, span / tile_h)
	var ground := MeshInstance3D.new(); var pm := PlaneMesh.new(); pm.size = Vector2(30, 24); ground.mesh = pm
	var gm := StandardMaterial3D.new(); gm.albedo_color = Color("9a8466"); gm.roughness = 1.0
	ground.material_override = gm; add_child(ground); ground.position = Vector3(4.5, floor_y, 5.0)
	var rng := RandomNumberGenerator.new(); rng.seed = 5
	# ---- the walls: diagonal, following the hex directions, as in the concept
	var bl := hexp(Vector2i(0, -1)) + Vector3(-0.6, 0, 0.2)        # back-left corner
	for i in range(0, 3):                                             # left wall, running back-left to front-left
		var p := bl + Vector3(-0.15 * i, 0, 3.4 * i + 1.6)
		prop("wall_banner" if i != 2 else "wall_corner", p, 4.2, 70.0, floor_y)
	for i in range(0, 3):                                             # back wall, behind the golems, angled
		prop("wall_banner", bl + Vector3(1.9 + i * 3.8, 0, -0.5 - i * 0.6), 4.2, 9.0, floor_y)
	prop("arch", hexp(Vector2i(6, -1)) + Vector3(0.4, 0, 0.0), 4.8, -32.0, floor_y)
	prop("column", hexp(Vector2i(5, -1)) + Vector3(0.0, 0, 0.6), 1.0, 0.0, floor_y)
	for i in range(0, 3):                                             # right wall, angled toward the camera
		prop("wall_banner", hexp(Vector2i(7, 1)) + Vector3(1.0 + 0.6 * i, 0, 0.6 + 3.3 * i), 3.6, -70.0, floor_y)
	prop("barrels", hexp(Vector2i(6, 0)) + Vector3(0.2, 0, -0.2), 1.4, -30.0, floor_y)
	prop("barrels", bl + Vector3(1.0, 0, 0.6), 1.3, 30.0, floor_y)
	for x in [-1.5, 1.5, 4.8, 8.2, 11.0]:
		prop("cypress", Vector3(x, 0, bl.z - 3.2 - rng.randf() * 1.6), rng.randf_range(1.1, 1.5), 0.0, floor_y)
	# ---- the way in: stairs climbing from the courtyard floor to the board, walls either side
	var foot := hexp(Vector2i(1, 5)) + Vector3(0.0, 0, 0.3)
	prop("stairs", foot, 2.4, 0.0, floor_y - 0.6 * tile_h)
	prop("wall_banner", foot + Vector3(-1.9, 0, 0.6), 2.6, 90.0, floor_y - 0.6 * tile_h, 0.8)
	prop("wall_banner", foot + Vector3(1.9, 0, 0.6), 2.6, -90.0, floor_y - 0.6 * tile_h, 0.8)
	prop("wall_banner", hexp(Vector2i(4, 6)) + Vector3(0.4, 0, 0.5), 4.2, 168.0, floor_y - 0.6 * tile_h, 0.85)
	prop("wall_corner", hexp(Vector2i(6, 6)) + Vector3(0.4, 0, 0.3), 2.4, -90.0, floor_y - 0.6 * tile_h)
	# rim: fallen blocks where the board meets the walls and the floor
	for key in board.keys():
		for nb in neighbours(key):
			if board.has(nb) or rng.randf() > 0.75: continue
			prop("rubble", hexp(nb) + Vector3(rng.randf_range(-0.3, 0.3), 0, rng.randf_range(-0.3, 0.3)),
					rng.randf_range(1.2, 1.9), rng.randf_range(0, 360), floor_y)
	for b in [[-1.6, 2.8, 8.6], [11.2, 3.0, 8.2], [7.6, 2.2, 10.4]]:
		prop("bush", Vector3(b[0], 0, b[2]), b[1], rng.randf_range(0, 360), floor_y)
	# ---- the cast: golems sized to their tile, soldiers as in the concept
	unit("golem", Vector2i(2, 0), 2.5, 8, 1)
	unit("golem", Vector2i(4, 0), 2.5, -10, 1)
	unit("soldier", Vector2i(0, 4), 1.55, 172, 0)
	unit("soldier", Vector2i(1, 4), 1.55, 182, 0)
	unit("soldier", Vector2i(2, 4), 1.55, 178, 0)
	unit("soldier", Vector2i(4, 4), 1.55, 190, 0)
	world()
	select(Vector2i(2, 4))

func world() -> void:
	var env := Environment.new()
	env.background_mode = Environment.BG_COLOR; env.background_color = Color("c9b8c8")
	env.ambient_light_source = Environment.AMBIENT_SOURCE_COLOR; env.ambient_light_color = Color("b4b0cc"); env.ambient_light_energy = 0.55
	env.tonemap_mode = Environment.TONE_MAPPER_AGX; env.tonemap_exposure = 0.92
	env.ssao_enabled = true; env.ssao_radius = 0.8; env.ssao_intensity = 2.5
	env.glow_enabled = true; env.glow_intensity = 0.5; env.glow_bloom = 0.05
	env.fog_enabled = true; env.fog_light_color = Color("f0d2aa"); env.fog_density = 0.006
	env.adjustment_enabled = true; env.adjustment_saturation = 1.2; env.adjustment_contrast = 1.12
	var we := WorldEnvironment.new(); we.environment = env; add_child(we)
	var sun := DirectionalLight3D.new()
	sun.light_color = Color("ffcf96"); sun.light_energy = 2.8
	sun.shadow_enabled = true; sun.shadow_blur = 2.0; sun.directional_shadow_max_distance = 45
	add_child(sun); sun.look_at_from_position(Vector3(15, 11, -9), Vector3(4.5, 0, 4.5), Vector3.UP)
	var card := MeshInstance3D.new(); var qm := QuadMesh.new(); qm.size = Vector2(44, 24.75); card.mesh = qm
	var cm := StandardMaterial3D.new()
	cm.albedo_texture = ImageTexture.create_from_image(Image.load_from_file("res://backdrop.png"))
	cm.shading_mode = BaseMaterial3D.SHADING_MODE_UNSHADED; cm.disable_fog = true
	card.material_override = cm; card.cast_shadow = GeometryInstance3D.SHADOW_CASTING_SETTING_OFF
	add_child(card); card.position = Vector3(4.6, 3.0, -12.5)
	pivot = Node3D.new(); add_child(pivot); pivot.position = Vector3(4.2, 0.4, 4.6)
	cam = Camera3D.new(); cam.keep_aspect = Camera3D.KEEP_WIDTH; cam.fov = 27
	pivot.add_child(cam)
	var at := CameraAttributesPractical.new()
	at.dof_blur_far_enabled = true; at.dof_blur_far_distance = 23.5; at.dof_blur_far_transition = 5.0
	at.dof_blur_near_enabled = true; at.dof_blur_near_distance = 18.5; at.dof_blur_near_transition = 3.0
	at.dof_blur_amount = 0.09
	cam.attributes = at; cam.current = true

func _process(_d: float) -> void:
	pivot.rotation.y = lerp_angle(pivot.rotation.y, yaw, 0.15)
	cam.position = Vector3(0, 14.2, 15.4) * dist
	cam.look_at(pivot.global_position, Vector3.UP)

# test hook: PREVIEW_SHOT=path makes the preview select a soldier, walk it, photograph, and quit
var _t := 0.0
func _physics_process(d: float) -> void:
	if not OS.has_environment("PREVIEW_SHOT"): return
	_t += d
	if _t > 1.0 and _t < 1.1 and not busy and not OS.has_environment("PREVIEW_STILL"): walk(Vector2i(2, 4), Vector2i(2, 2))
	if _t > 4.0:
		get_viewport().get_texture().get_image().save_png(OS.get_environment("PREVIEW_SHOT")); get_tree().quit()
