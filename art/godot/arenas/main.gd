extends Node3D
## Last Omen — arena preview. A playable look at the art direction, not the game:
##   left-click a soldier to select it, left-click a lit tile to walk there (A = attack pose)
##   right-drag to turn the camera, mouse wheel to zoom, D toggles depth of field, N = next board.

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
	return float(board.get(c, 0.0))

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
				if board.has(n) and not seen.has(n) and not units.has(n):   # height is visual only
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

## Hang a prop on a bone. `rot` = null stands the prop's long axis upright in the world (spears, blades held
## vertically, as in the concept); otherwise it is a fixed rotation in bone space.
func attach(skel: Skeleton3D, bone: String, item: String, length: float, rot: Variant, offset: Vector3) -> void:
	var probe := glb(item); add_child(probe)
	var b := aabb(probe)
	var k: float = length / maxf(b.get_longest_axis_size(), 0.001)
	var long := Vector3.ZERO; long[b.get_longest_axis_index()] = 1.0
	probe.queue_free()
	var ba := BoneAttachment3D.new(); ba.bone_name = bone
	skel.add_child(ba)
	var n := glb(item); ba.add_child(n)
	if rot == null:
		n.visible = false
		await get_tree().process_frame                    # let the bone take its pose first
		n.visible = true
		var gb := Basis(Quaternion(long, Vector3.UP)).scaled(Vector3.ONE * k)
		n.global_transform = Transform3D(gb, ba.global_position)
		n.global_position -= gb * b.get_center()           # centre the prop on the grip
	else:
		n.scale = Vector3.ONE * k / maxf(ba.global_transform.basis.get_scale().x, 0.0001)
		n.rotation_degrees = rot
		n.position = offset

const NATIVE_H := {"soldier": 1.93, "golem": 3.8}      # height of each rigged model at scale 1, measured on screen

## A unit = the idle model, with the walk and attack clips borrowed from their own files (same rig).
func unit(kind: String, c: Vector2i, height: float, yaw_deg: float, team: int) -> void:
	var holder := Node3D.new(); add_child(holder)
	var n := glb(kind + "_idle"); holder.add_child(n)
	n.scale = Vector3.ONE * (height / NATIVE_H[kind])      # skinned AABBs lie; the rig's own height doesn't
	if not FileAccess.file_exists(M + kind + "_idle.glb"): return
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
	if kind == "golem" and FileAccess.file_exists(M + "golem_blade.glb"):
		var gsk: Skeleton3D = n.find_children("*", "Skeleton3D", true, false)[0]
		attach(gsk, "RightHand", "golem_blade", height * 0.95, null, Vector3.ZERO)   # concept: blade ≈ golem
		for mi in n.find_children("*", "MeshInstance3D", true, false):    # the concept's golems are the walls' warm stone
			var mat := (mi as MeshInstance3D).get_active_material(0)
			if mat is BaseMaterial3D:
				var warm := (mat as BaseMaterial3D).duplicate() as BaseMaterial3D
				warm.albedo_color = Color(0.86, 0.66, 0.46)
				warm.metallic = 0.0; warm.roughness = 1.0           # Meshy bakes stone as metal; it reads chrome
				if mi.name == "Mesh": warm.albedo_color = Color(0.8, 0.78, 0.76)   # the blade: grey stone, not wood
				(mi as MeshInstance3D).material_override = warm
	if kind == "soldier":
		var sk: Skeleton3D = n.find_children("*", "Skeleton3D", true, false)[0]
		attach(sk, "RightHand", "spear", height * 1.1, null, Vector3.ZERO)          # concept: spear just tops the helmet
		attach(sk, "LeftForeArm", "shield", height * 0.33, Vector3(0, 90, 0), Vector3(0, 0.12, 0.08))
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
		if e.keycode == KEY_N:                                    # next board
			board_index = (board_index + 1) % BOARDS.size(); get_tree().reload_current_scene(); return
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
## Give one placed stone its own matte, tinted material.
func _shade(piece: Node, tint: Color) -> void:
	for mi in piece.find_children("*", "MeshInstance3D", true, false):
		var mat := (mi as MeshInstance3D).get_active_material(0)
		if mat is BaseMaterial3D:
			var own := (mat as BaseMaterial3D).duplicate() as BaseMaterial3D
			own.metallic = 0.0; own.roughness = 1.0; own.albedo_color = tint
			(mi as MeshInstance3D).material_override = own

## A start-zone tile: a thin coloured rim inset on the stone (the live control overlay will reuse this).
func rim(at: Vector3, colour: Color) -> void:
	var mesh := TorusMesh.new(); mesh.inner_radius = R * 0.80; mesh.outer_radius = R * 0.88; mesh.rings = 6; mesh.ring_segments = 4
	var m := StandardMaterial3D.new(); m.albedo_color = Color(colour, 0.55)
	m.transparency = BaseMaterial3D.TRANSPARENCY_ALPHA; m.shading_mode = BaseMaterial3D.SHADING_MODE_UNSHADED
	var mi := MeshInstance3D.new(); mi.mesh = mesh; mi.material_override = m
	mi.scale = Vector3(1, 0.05, 1); mi.rotation_degrees.y = 30.0; mi.position = at
	mi.cast_shadow = GeometryInstance3D.SHADOW_CASTING_SETTING_OFF
	add_child(mi)

## Every act-1 board, generated (tools/build_arenas.gd). N cycles through them; PREVIEW_BOARD=<file stem> picks one.
const BIOME := "res://arenas/rictus_borderlands/"
const BOARDS := ["TheVale", "OpenField", "TheWaist", "BroadFront", "TheCorridor", "SteppedHeights", "TheBluff"]
static var board_index := 0
const RIM := {"friendly": Color(0.25, 0.75, 0.70), "enemy": Color(0.85, 0.25, 0.25)}

func _ready() -> void:
	if OS.has_environment("PREVIEW_BOARD"): board_index = BOARDS.find(OS.get_environment("PREVIEW_BOARD"))
	var arena: Node3D = (load(BIOME + BOARDS[board_index] + ".tscn") as PackedScene).instantiate()
	add_child(arena)
	# the board is read from the scene: every Board/Tile_q_r, its height = the top of its block
	for mi in arena.find_children("*", "MeshInstance3D", true, false):   # Meshy bakes stone as metal; it reads chrome
		var am := (mi as MeshInstance3D).get_active_material(0)
		if am is BaseMaterial3D and (am as BaseMaterial3D).metallic > 0.0:
			var matte := (am as BaseMaterial3D).duplicate() as BaseMaterial3D
			matte.metallic = 0.0; matte.roughness = 1.0
			(mi as MeshInstance3D).material_override = matte
	for st in arena.get_node("Apron").get_children():          # the courtyard's loose stones: darker, worn
		_shade(st, st.get_meta("tint", Color.WHITE))
	for t in arena.get_node("Board").get_children():
		if not String(t.name).begins_with("Tile_"): continue
		var parts := String(t.name).split("_")
		var c := Vector2i(int(parts[1]), int(parts[2]))
		var kind := String(t.get_meta("terrain", "open"))
		_shade(t, t.get_meta("tint", Color.WHITE))               # each stone its own shade
		if kind == "mountain": continue                         # blocked: drawn, never walkable
		board[c] = aabb(t).end.y
		if RIM.has(kind): rim(hexp(c) + Vector3(0, board[c] + 0.02, 0), RIM[kind])   # start zones
	tile_h = 1.0
	for m in arena.get_node("Spawns").get_children():
		var parts := String(m.name).split("_")             # team_kind_q_r
		var c := Vector2i(int(parts[2]), int(parts[3]))
		unit(parts[1], c, float(m.get_meta("height", 2.5 if parts[1] == "golem" else 1.55)), (m as Node3D).rotation_degrees.y, 0 if parts[0] == "player" else 1)
	pivot = arena.get_node("CameraPivot")
	cam = pivot.get_node("Camera")
	base_cam = cam.position
	yaw = pivot.rotation.y
	for c in units:
		if units[c]["team"] == 0: select(c); break

var base_cam := Vector3.ZERO

func _process(_d: float) -> void:
	pivot.rotation.y = lerp_angle(pivot.rotation.y, yaw, 0.15)
	cam.position = base_cam * dist
	cam.look_at(pivot.global_position, Vector3.UP)

# test hook: PREVIEW_SHOT=path makes the preview select a soldier, walk it, photograph, and quit
var _t := 0.0
func _physics_process(d: float) -> void:
	if not OS.has_environment("PREVIEW_SHOT"): return
	_t += d
	if _t > 1.0 and _t < 1.1 and not busy and not OS.has_environment("PREVIEW_STILL"): walk(Vector2i(2, 4), Vector2i(2, 2))
	if _t > 4.0:
		get_viewport().get_texture().get_image().save_png(OS.get_environment("PREVIEW_SHOT")); get_tree().quit()
