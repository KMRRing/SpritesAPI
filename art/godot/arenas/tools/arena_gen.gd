class_name ArenaGen
extends RefCounted
## Builds a battle arena for ANY Last Omen board from its map text and a biome recipe (recipe.json).
##   board  — the map rows exactly as BattleMaps.gd has them (f/P friendly, e/E enemy, . open, ^ mountain, " " void)
##   recipe — the biome kit: which model is tile / wall / gate / stairs / props, sizes, palette, light
## Height is VISUAL ONLY (ruling 24 Nov 2026): it never touches the rules.
##
## Layout: the board sits on a raised courtyard. Its outline is the convex hull of the tiles, pushed out by a
## margin, so walls follow the board's shape (diagonal where the board steps in) and never cross a tile. Walls
## stand on the low ground outside; the back gets the gate, the front edge nearest the player's hero gets the
## stairs. The camera frames each board for a portrait screen.
##
## Scene conventions the game reads: Board/Tile_q_r (meta: terrain, tint), Spawns/<team>_<kind>_q_r, CameraPivot/Camera.

const R := 1.0
const TILE_W := 2.0 * R * 1.03
const STONE_W := 2.0 * R * 0.95    # a laid stone is a little smaller than its hex: the joints show, as in the concept
const ELEVATION := 50.0            # camera pitch, measured on the concept
const CAM_DIST := 40.0             # long lens: far away, narrow fov → the concept's near-orthographic look
## World height of something that stands `ratio` hex widths tall on screen at the concept's camera pitch.
const K := TILE_W * 1.6
const LOW := 3.0                   # the land outside the courtyard sits this far below its floor
const MARGIN := 0.75               # courtyard floor showing between the outermost tiles and the walls
const MIN_EDGE := 2.6              # shorter outline edges are folded into their neighbours

var tree: SceneTree
var scene: Node3D
var recipe: Dictionary
var rng := RandomNumberGenerator.new()
var tile_h := 0.0
var floor_y := 0.0
var low := 0.0
var cells := {}                    # Vector2i(col,row) -> glyph
var tops := {}                     # Vector2i -> top of its block (world y)
var hull: Array = []               # PackedVector2 outline (x,z), clockwise on screen, expanded by MARGIN
var keep_clear: Array = []         # [centre: Vector3, radius] — no props here (the stairs)

func _init(t: SceneTree) -> void:
	tree = t

# ================================================================ helpers
static func hexp(c: Vector2i) -> Vector3:
	return Vector3(1.5 * R * c.x, 0, sqrt(3.0) * R * (c.y + 0.5 * float(c.x & 1)))

static func aabb(n: Node) -> AABB:
	var box := AABB(); var first := true
	for c in n.find_children("*", "MeshInstance3D", true, false):
		var b: AABB = (c as MeshInstance3D).global_transform * (c as MeshInstance3D).get_aabb()
		box = b if first else box.merge(b); first = false
	return box

func group(name: String, parent: Node3D = null) -> Node3D:
	var g := Node3D.new(); g.name = name
	(parent if parent else scene).add_child(g); g.owner = scene
	return g

func _model(model: String) -> Node3D:
	return (load("res://models/%s.glb" % model) as PackedScene).instantiate()

## Instance `model` under `parent`: footprint centre at pos, bottom at y = base, scaled so it is `height` tall
## (or `width` wide when height <= 0). The instance node carries the whole transform, so it edits as one piece.
func put(parent: Node3D, model: String, label: String, pos: Vector3, height: float, yaw: float = 0.0,
		base: float = 0.0, width: float = 0.0) -> Node3D:
	var n := _model(model); n.name = label
	parent.add_child(n); n.owner = scene
	var b := aabb(n)
	var k: float = height / maxf(b.size.y, 0.001) if height > 0.0 else width / maxf(b.size.x, 0.001)
	var centre := Vector3(b.position.x + b.size.x / 2, b.position.y, b.position.z + b.size.z / 2)
	n.scale = Vector3.ONE * k
	n.rotation_degrees.y = yaw
	n.position = pos + Vector3(0, base, 0) - n.transform.basis * centre
	return n

## Size of `model` (x = width along its face, y = height, z = depth) once scaled to `height`.
func measure(model: String, height: float) -> Vector3:
	var n := _model(model); tree.root.add_child(n)
	var b := aabb(n); n.free()
	return b.size * (height / maxf(b.size.y, 0.001))

## A run of `model` pieces from a to b. `height_at(t)` gives each piece's height (t = 0..1 along the run);
## the pieces' +z face (the banner side) points along `face`. `banner_every` > 1 turns all but every n-th piece
## round so the banner hangs on the hidden side; `ruin` is the share of pieces knocked down to a rubble heap.
func run(parent: Node3D, model: String, label: String, a: Vector3, b: Vector3, height_at: Callable,
		base: float, face: Vector3, banner_every: int = 1, ruin: float = 0.0) -> void:
	var span := b - a; span.y = 0
	if span.length() < 0.3: return
	var piece := measure(model, height_at.call(0.5)).x
	if span.length() < piece * 0.35:                              # too short for a wall piece: a heap of fallen stone
		put(parent, "rubble", label + "Stub", a + span * 0.5, 0.35 * K, rng.randf_range(0, 360), floor_y)
		return
	var n := maxi(1, int(round(span.length() / maxf(piece * 0.96, 0.3))))
	var yaw := rad_to_deg(atan2(face.x, face.z))
	var first_banner := rng.randi_range(0, maxi(banner_every - 1, 0))
	for i in n:
		var t := (i + 0.5) / n
		var at := a + span * t
		if i > 0 and i < n - 1 and rng.randf() < ruin:           # a breach: the wall lies in a heap
			put(parent, "rubble", "%sBreach%d" % [label, i + 1], at, 0.32 * K, rng.randf_range(0, 360), floor_y)
			continue
		var h: float = height_at.call(t)
		var w := measure(model, h).x
		var turn := 0.0 if banner_every <= 1 or (i - first_banner) % banner_every == 0 else 180.0
		var p := put(parent, model, "%s%d" % [label, i + 1], at, h, yaw + turn, base)
		p.scale.x *= (span.length() / n) / maxf(w, 0.01) * 1.02       # close the gaps: stretch along the run only

# ================================================================ build
func build(map_name: String, rows: Array, rec: Dictionary) -> Node3D:
	recipe = rec
	rng.seed = hash(map_name)
	scene = Node3D.new(); scene.name = map_name.replace(" ", "")
	tree.root.add_child(scene)
	var probe := _model(recipe["tile"]); tree.root.add_child(probe)
	tile_h = aabb(probe).size.y * STONE_W / aabb(probe).size.x
	probe.free()
	floor_y = -1.1 * tile_h
	low = floor_y - LOW
	for r in rows.size():
		var line: String = rows[r]
		for q in line.length():
			if line[q] != " ":
				cells[Vector2i(q, r)] = line[q]
	_board()
	_outline()
	_grounds()
	_walls()
	_debris()
	_border_stones()
	_props()
	_spawns()
	_light()
	_camera()
	return scene

# ---------------------------------------------------------------- the board
func terrain(g: String) -> String:
	match g:
		"f", "P": return "friendly"
		"e", "E": return "enemy"
		"^": return "mountain"
	return "open"

func _board() -> void:
	var board := group("Board")
	var noise := FastNoiseLite.new(); noise.seed = rng.randi(); noise.frequency = 0.22
	var tints: Array = recipe["tile_tints"]
	for c in cells:
		var w := hexp(c)
		var n := noise.get_noise_2d(w.x, w.z)                  # -1..1, smooth across the board
		var tier := 0.0                                        # in tile heights
		match terrain(cells[c]):
			"friendly": tier = 0.0
			"enemy": tier = 0.45 + 0.3 * absf(n)               # the enemy holds the raised ground, as in the concept
			"open": tier = maxf(0.0, n) * 0.4
			"mountain": tier = 1.9 + 0.5 * absf(n)
		tops[c] = tier * tile_h
		var kinds: Array = recipe.get("tiles", [recipe["tile"]])          # stone variants, picked per tile
		var kind: String = kinds[rng.randi() % kinds.size()]
		var pointy := _is_pointy(kind)                          # a pointy-top model is turned 30° to sit flat-top
		var t := put(board, kind, "Tile_%d_%d" % [c.x, c.y], w, 0.0,
				60.0 * rng.randi_range(0, 5) + (30.0 if pointy else 0.0), floor_y, STONE_W * (0.866 if pointy else 1.0))
		t.scale.y *= tile_h / (aabb(t).size.y)                    # variants share one block height before stretching
		t.scale.y *= (tier * tile_h - floor_y) / tile_h       # one block per tile, its top at the tile's height
		t.position.y += floor_y - aabb(t).position.y          # keep its foot on the floor whatever the model's origin
		if terrain(cells[c]) != "mountain" and rng.randf() < 0.25:   # a few worn, settled stones
			t.rotation_degrees.x = rng.randf_range(-1.2, 1.2); t.rotation_degrees.z = rng.randf_range(-1.2, 1.2)
		var tint: Array = tints[rng.randi() % tints.size()]
		t.set_meta("terrain", terrain(cells[c]))
		t.set_meta("tint", Color(tint[0], tint[1], tint[2]))
		if terrain(cells[c]) == "mountain":                    # blocked: crowned with ruin so it reads "no entry"
			var caps: Array = recipe["mountain_cap"]
			var cap: String = caps[rng.randi() % caps.size()]
			put(board, cap, "Cap_%d_%d" % [c.x, c.y], w, (0.9 if cap == "column" else 0.35) * K,
					rng.randf_range(0, 360), tops[c])
	# grass in the joints of the paving
	var keys := cells.keys()
	for i in int(keys.size() * float(recipe["grass_on_board"])):
		var c: Vector2i = keys[rng.randi() % keys.size()]
		if terrain(cells[c]) == "mountain": continue
		var ang := deg_to_rad(60.0 * rng.randi_range(0, 5))
		put(board, "grass_tuft", "Grass%d" % i, hexp(c) + Vector3(cos(ang), 0, sin(ang)) * R * 0.86,
				rng.randf_range(0.10, 0.16) * K, rng.randf_range(0, 360), tops[c] - 0.02)

var _pointy := {}
func _is_pointy(model: String) -> bool:
	if not _pointy.has(model):
		var n := _model(model); tree.root.add_child(n)
		var b := aabb(n); n.free()
		_pointy[model] = b.size.x < b.size.z                   # flat-top: wider (corner to corner) than deep
	return _pointy[model]

# ---------------------------------------------------------------- the outline (convex hull of every tile corner)
func _outline() -> void:
	var pts: Array = []
	for c in cells:
		var w := hexp(c)
		for i in 6:
			var a := deg_to_rad(60.0 * i)
			pts.append(Vector2(w.x + R * 1.03 * cos(a), w.z + R * 1.03 * sin(a)))
	var h: PackedVector2Array = Geometry2D.convex_hull(PackedVector2Array(pts))
	h.remove_at(h.size() - 1)                                    # Godot closes the loop; we don't
	hull = Array(Geometry2D.offset_polygon(h, MARGIN, Geometry2D.JOIN_MITER)[0])
	# fold short edges into their neighbours (meeting point of the two neighbouring lines lies OUTSIDE a convex
	# outline, so walls only move outward)
	var changed := true
	while changed and hull.size() > 4:
		changed = false
		for i in hull.size():
			var a: Vector2 = hull[i]; var b: Vector2 = hull[(i + 1) % hull.size()]
			if a.distance_to(b) >= MIN_EDGE: continue
			var p0: Vector2 = hull[(i - 1 + hull.size()) % hull.size()]; var p3: Vector2 = hull[(i + 2) % hull.size()]
			var x: Variant = Geometry2D.line_intersects_line(p0, a - p0, p3, b - p3)
			if x == null or (x as Vector2).distance_to((a + b) / 2) > 2.5: continue
			hull[i] = x
			hull.remove_at((i + 1) % hull.size())
			changed = true
			break

func centroid() -> Vector2:
	var s := Vector2.ZERO
	for p in hull: s += p
	return s / hull.size()

func outward(a: Vector2, b: Vector2) -> Vector3:
	var d := (b - a).normalized()
	var n := Vector2(d.y, -d.x)
	if n.dot((a + b) / 2 - centroid()) < 0: n = -n
	return Vector3(n.x, 0, n.y)

func inside_hull(p: Vector3, shrink: float = 0.0) -> bool:
	for i in hull.size():
		var a: Vector2 = hull[i]; var b: Vector2 = hull[(i + 1) % hull.size()]
		var n := outward(a, b)
		if (Vector2(p.x, p.z) - a).dot(Vector2(n.x, n.z)) > -shrink: return false
	return true

func dist_outside(p: Vector3) -> float:
	var best := -INF
	for i in hull.size():
		var a: Vector2 = hull[i]; var b: Vector2 = hull[(i + 1) % hull.size()]
		var n := outward(a, b)
		best = maxf(best, (Vector2(p.x, p.z) - a).dot(Vector2(n.x, n.z)))
	return best

func bounds() -> Rect2:
	var r := Rect2(hull[0], Vector2.ZERO)
	for p in hull: r = r.expand(p)
	return r

# ---------------------------------------------------------------- ground
func ground_material(scale: float, darken: float, palette: String = "ground") -> StandardMaterial3D:
	var g: Dictionary = recipe[palette]
	var grad := Gradient.new()
	var base: Array = g["base"]
	grad.set_color(0, Color(base[0], base[1], base[2]) * darken)
	grad.set_color(1, Color(base[0], base[1], base[2]) * darken * 1.15)
	var mix: Array = g["mix"]
	for i in mix.size():
		var m: Array = mix[i]
		grad.add_point(0.25 + 0.5 * i / maxf(mix.size() - 1, 1), Color(m[0], m[1], m[2]) * darken)
	var nz := FastNoiseLite.new(); nz.seed = rng.randi(); nz.frequency = 0.012
	nz.fractal_octaves = 5
	var tex := NoiseTexture2D.new(); tex.width = 512; tex.height = 512; tex.seamless = true
	tex.noise = nz; tex.color_ramp = grad
	var bump := NoiseTexture2D.new(); bump.width = 512; bump.height = 512; bump.seamless = true
	bump.noise = nz; bump.as_normal_map = true; bump.bump_strength = 6.0
	var m := StandardMaterial3D.new(); m.albedo_texture = tex; m.normal_enabled = true; m.normal_texture = bump
	m.roughness = 1.0; m.uv1_scale = Vector3(scale, scale, 1); m.uv1_triplanar = true; m.uv1_world_triplanar = true
	return m

func _grounds() -> void:
	# courtyard floor: the outline itself, at floor level
	var st := SurfaceTool.new(); st.begin(Mesh.PRIMITIVE_TRIANGLES)
	var c := centroid()
	for i in hull.size():
		var a: Vector2 = hull[i]; var b: Vector2 = hull[(i + 1) % hull.size()]
		for p in [c, b, a]:
			st.set_normal(Vector3.UP); st.add_vertex(Vector3(p.x, floor_y, p.y))
	var floor_mi := MeshInstance3D.new(); floor_mi.name = "CourtyardFloor"; floor_mi.mesh = st.commit()
	floor_mi.material_override = ground_material(0.35, 1.0, "courtyard_floor")   # stone setts between board and walls
	scene.add_child(floor_mi); floor_mi.owner = scene
	# the land around and below it: rolling, rising into mounds away from the walls
	var bb := bounds()
	var land_st := SurfaceTool.new(); land_st.begin(Mesh.PRIMITIVE_TRIANGLES)
	var x0 := bb.position.x - 26.0; var z0 := bb.position.y - 22.0
	var nx := int(bb.size.x + 52.0); var nz := int(bb.size.y + 44.0)
	for i in nx:
		for j in nz:
			var q := [Vector2(x0 + i, z0 + j), Vector2(x0 + i + 1, z0 + j), Vector2(x0 + i + 1, z0 + j + 1), Vector2(x0 + i, z0 + j + 1)]
			for k in [0, 1, 2, 0, 2, 3]:
				var v: Vector2 = q[k]
				land_st.set_uv(v * 0.1); land_st.add_vertex(Vector3(v.x, land_h(Vector3(v.x, 0, v.y)), v.y))
	land_st.generate_normals()
	var land := MeshInstance3D.new(); land.name = "Land"; land.mesh = land_st.commit()
	land.material_override = ground_material(0.12, 1.0)
	scene.add_child(land); land.owner = scene

## Height of the land outside the courtyard: flat at the foot of the walls, then mounds up to about floor level.
var _land_noise: FastNoiseLite
func land_h(p: Vector3) -> float:
	if _land_noise == null:
		_land_noise = FastNoiseLite.new(); _land_noise.seed = rng.randi(); _land_noise.frequency = 0.09
	var d := dist_outside(p)
	var ramp := smoothstep(1.2, 5.0, d)
	if _blocked(p): ramp = 0.0
	var n := clampf(_land_noise.get_noise_2d(p.x, p.z) * 0.5 + 0.5, 0.0, 1.0)
	return low + ramp * (0.6 + n * n * (LOW + 1.4))

# ---------------------------------------------------------------- walls, gate, stairs
func _walls() -> void:
	var walls := group("Walls")
	var hs: Dictionary = recipe["heights"]
	var b := bounds()
	var player_at := Vector3.ZERO
	for cc in cells:
		if cells[cc] == "P": player_at = hexp(cc)
	# the front edge nearest the player's hero gets the stairs; the longest back edge gets the gate
	var stair_edge := -1; var gate_edge := -1; var best_front := INF; var best_back := 0.0
	for i in hull.size():
		var a: Vector2 = hull[i]; var e: Vector2 = hull[(i + 1) % hull.size()]
		var n := outward(a, e)
		if n.z > 0.55:
			var d := Geometry2D.get_closest_point_to_segment(Vector2(player_at.x, player_at.z), a, e).distance_to(Vector2(player_at.x, player_at.z))
			if d < best_front: best_front = d; stair_edge = i
		elif n.z < -0.3 and a.distance_to(e) > best_back:
			best_back = a.distance_to(e); gate_edge = i
	var drop := floor_y - low
	for i in hull.size():
		var a2: Vector2 = hull[i]; var e2: Vector2 = hull[(i + 1) % hull.size()]
		var a := Vector3(a2.x, 0, a2.y); var e := Vector3(e2.x, 0, e2.y)
		var n := outward(a2, e2)
		var label := "Wall%d_" % i
		if n.z > 0.55:                                          # front: low parapet over the drop, banner outward
			var lip := drop + float(hs["front_lip"]) * K
			if i == stair_edge:
				var foot := Geometry2D.get_closest_point_to_segment(Vector2(player_at.x, player_at.z), a2, e2)
				var stair := measure(recipe["stairs"], drop)
				var half := stair.x * 0.5 - 0.15                 # the parapet overlaps the stair's own side walls
				var dir := (e - a).normalized()
				var mid := Vector3(foot.x, 0, foot.y)
				var ga := mid - dir * half; var gb := mid + dir * half
				if (ga - a).dot(dir) > 0.5: run(walls, recipe["wall"], label + "L", a, ga, func(_t): return lip, low, n, 3)
				if (e - gb).dot(dir) > 0.5: run(walls, recipe["wall"], label + "R", gb, e, func(_t): return lip, low, n, 3)
				put(walls, recipe["stairs"], "Stairs", mid + n * (stair.z * 0.5), drop, rad_to_deg(atan2(n.x, n.z)), low)
				keep_clear.append([mid + n * stair.z * 0.6, stair.x * 0.5 + stair.z * 0.6 + 0.8])
			else:
				run(walls, recipe["wall"], label, a, e, func(_t): return lip, low, n, 3)
			continue
		var inward := -n
		if n.z < -0.3 and i == gate_edge or n.z < -0.55:          # back
			var hb := drop + float(hs["back_wall"]) * K
			if i == gate_edge:
				var gh := float(hs["gate"]) * K
				var gw := measure(recipe["gate"], gh).x
				var len := a.distance_to(e)
				if len > gw + 1.5:
					var dir := (e - a) / len
					var g0 := clampf(len * 0.62 - gw * 0.5, 0.5, len - gw - 0.5)
					run(walls, recipe["wall"], label + "A", a, a + dir * g0, func(_t): return hb, low, inward, 3)
					put(walls, recipe["gate"], "Gate", a + dir * (g0 + gw * 0.5), gh, rad_to_deg(atan2(inward.x, inward.z)), floor_y)
					put(walls, recipe["gate_side"], "GateColumn", a + dir * minf(g0 + gw + 0.6, len - 0.3),
							float(hs["gate_side"]) * K, 0.0, floor_y)
					if len - (g0 + gw) > 1.2:
						run(walls, recipe["wall"], label + "B", a + dir * (g0 + gw + 1.2), e, func(_t): return hb, low, inward, 3)
					_landing(a + dir * (g0 + gw * 0.5), n, gw)
					continue
			run(walls, recipe["wall"], label, a, e, func(_t): return hb, low, inward, 3)
			continue
		# side: tall at the back, stepping down toward the camera so it never hides the front rows
		var zspan := maxf(b.size.y, 0.01)
		var hfun := func(t: float) -> float:
			var z := lerpf(a.z, e.z, t)
			var f := clampf((z - b.position.y) / zspan, 0.0, 1.0)
			return drop + lerpf(float(hs["side_wall_back"]), float(hs["side_wall_front"]), smoothstep(0.2, 0.6, f)) * K
		run(walls, recipe["wall"], label, a, e, hfun, low, inward, 4, float(hs["side_ruin"]))
	if not scene.has_node("Walls/Gate"):                       # board too narrow at the back for the gate in the wall:
		var gh := drop + float(hs["gate"]) * K                    # it stands as a ruin on the land behind instead
		var gp := Vector3(centroid().x + 1.5, 0, b.position.y - 3.5)
		put(walls, recipe["gate"], "Gate", gp, gh, 0.0, minf(land_h(gp), floor_y) - 0.2)
	# towers only where the back wall turns into the sides — the two back corners
	var back_pts: Array = hull.duplicate()
	back_pts.sort_custom(func(p, q): return p.y < q.y)
	for i in 2:
		var p: Vector2 = back_pts[i]
		put(walls, recipe["corner"], "Corner%d" % i, Vector3(p.x, 0, p.y),
				drop + float(hs["back_wall"]) * K * float(hs["corner"]), 0.0, low)

## The ground behind the gate: a raised landing at floor level, so the arch opens onto somewhere.
func _landing(at: Vector3, out: Vector3, width: float) -> void:
	var land := MeshInstance3D.new(); land.name = "GateLanding"
	var pm := PlaneMesh.new(); pm.size = Vector2(width + 1.0, 5.0); land.mesh = pm
	land.material_override = ground_material(0.18, 0.95)
	scene.add_child(land); land.owner = scene
	land.position = at + out * 2.5 + Vector3(0, floor_y + 0.01, 0)
	land.rotation_degrees.y = rad_to_deg(atan2(out.x, out.z))
	var props := group("Props") if not scene.has_node("Props") else scene.get_node("Props") as Node3D
	var side := Vector3(out.z, 0, -out.x)
	for i in 5:
		var p := at + out * rng.randf_range(1.2, 4.5) + side * rng.randf_range(-width * 0.5, width * 0.5)
		var pick: String = ["bush", "rubble", "grass_tuft", "bush", "barrels"][i]
		var size: float = {"bush": 0.5, "rubble": 0.35, "grass_tuft": 0.16, "barrels": 0.42}[pick]
		put(props, pick, "Landing%d" % i, p, size * K, rng.randf_range(0, 360), floor_y)

# ---------------------------------------------------------------- debris in the courtyard's empty corners
## The courtyard around the board: worn flagstones laid lower than the board, loosely and at odd angles so
## they never read as playable hexes; some missing, some under rubble.
func _debris() -> void:
	var props := group("Props") if not scene.has_node("Props") else scene.get_node("Props") as Node3D
	var apron := group("Apron")
	var kinds: Array = recipe.get("tiles", [recipe["tile"]])
	var b := bounds()
	var n := 0
	for q in range(int(b.position.x / 1.5) - 2, int(b.end.x / 1.5) + 3):
		for r in range(-3, 16):
			var c := Vector2i(q, r)
			if cells.has(c): continue
			var w := hexp(c)
			if not inside_hull(w, 0.3): continue                     # (the stairs' clear zone is outside the walls)
			if rng.randf() > 0.12:                                   # 1 in 8 is missing: bare earth shows
				var st := put(apron, kinds[rng.randi() % kinds.size()], "Apron_%d_%d" % [q, r],
						w + Vector3(rng.randf_range(-0.15, 0.15), 0, rng.randf_range(-0.15, 0.15)), 0.0,
						rng.randf_range(0, 360), floor_y, STONE_W * rng.randf_range(0.78, 0.92))
				st.scale.y *= (0.32 * tile_h) / maxf(aabb(st).size.y, 0.01)
				st.position.y += floor_y - aabb(st).position.y
				st.rotation_degrees.x = rng.randf_range(-3, 3); st.rotation_degrees.z = rng.randf_range(-3, 3)
				st.set_meta("tint", Color(0.72, 0.70, 0.70))
			if rng.randf() < 0.30 and inside_hull(w, 0.9):
				n += 1
				var debris: Array = recipe["inner_debris"]
				put(props, debris[rng.randi() % debris.size()], "Debris%d" % n,
						w + Vector3(rng.randf_range(-0.5, 0.5), 0, rng.randf_range(-0.5, 0.5)),
						rng.randf_range(0.18, 0.34) * K, rng.randf_range(0, 360), floor_y)

## Stone setts along the inside of the walls: the strip between the board's edge and the wall is paved too.
func _border_stones() -> void:
	var apron := scene.get_node("Apron") as Node3D
	var kinds: Array = recipe.get("tiles", [recipe["tile"]])
	var n := 0
	for i in hull.size():
		var a: Vector2 = hull[i]; var e: Vector2 = hull[(i + 1) % hull.size()]
		var out := outward(a, e)
		var steps := int(a.distance_to(e) / 1.05)
		for k in steps:
			var p2 := a.lerp(e, (k + 0.5) / steps)
			var p := Vector3(p2.x, 0, p2.y) - out * rng.randf_range(0.35, 0.6)
			if _near_tile(p, 1.15) or rng.randf() < 0.1: continue
			n += 1
			var st := put(apron, kinds[rng.randi() % kinds.size()], "Sett%d" % n, p, 0.0, rng.randf_range(0, 360),
					floor_y, STONE_W * rng.randf_range(0.42, 0.55))
			st.scale.y *= (0.22 * tile_h) / maxf(aabb(st).size.y, 0.01)
			st.position.y += floor_y - aabb(st).position.y
			st.set_meta("tint", Color(0.74, 0.72, 0.72))

func _near_tile(p: Vector3, r: float) -> bool:
	for c in cells:
		if Vector2(p.x, p.z).distance_to(Vector2(hexp(c).x, hexp(c).z)) < r: return true
	return false

func _blocked(p: Vector3) -> bool:
	for kc in keep_clear:
		if Vector2(p.x, p.z).distance_to(Vector2(kc[0].x, kc[0].z)) < float(kc[1]): return true
	return false

# ---------------------------------------------------------------- props on the low land around the courtyard
func _props() -> void:
	var props := group("Props") if not scene.has_node("Props") else scene.get_node("Props") as Node3D
	var ruins := group("Ruins")
	var b := bounds()
	var n := 0
	var spots: Array = []                                        # ruin sites, kept apart
	var tries := 0
	while spots.size() < int(recipe["ruin_sites"]) and tries < 600:
		tries += 1
		var p := Vector3(rng.randf_range(b.position.x - 7, b.end.x + 7), 0, rng.randf_range(b.position.y - 5, b.end.y + 8))
		var d := dist_outside(p)
		if d < 2.0 or d > 8.0 or _blocked(p): continue
		if spots.any(func(o): return (o as Vector3).distance_to(p) < 3.4): continue
		spots.append(p)
	for i in spots.size():
		_ruin(ruins, "Ruin%d" % i, spots[i])
	for i in int(recipe["outcrops"]):                             # heaped stone on the high ground
		tries = 0
		while tries < 200:
			tries += 1
			var p := Vector3(rng.randf_range(b.position.x - 8, b.end.x + 8), 0, rng.randf_range(b.position.y - 5, b.end.y + 9))
			if dist_outside(p) < 2.0 or _blocked(p) or land_h(p) < low + 1.2: continue
			for k in rng.randi_range(2, 4):
				var q := p + Vector3(rng.randf_range(-1.2, 1.2), 0, rng.randf_range(-1.2, 1.2))
				put(ruins, "rubble", "Outcrop%d_%d" % [i, k], q, rng.randf_range(0.45, 0.8) * K, rng.randf_range(0, 360), land_h(q) - 0.3)
			break
	for spec in recipe["outer_props"]:
		var placed := 0; tries = 0
		while placed < int(spec["count"]) and tries < 400:
			tries += 1
			var p := Vector3(rng.randf_range(b.position.x - 9, b.end.x + 9), 0, rng.randf_range(b.position.y - 4, b.end.y + 9))
			var d := dist_outside(p)
			if d < 1.3 or d > 10.0 or _blocked(p): continue
			n += 1; placed += 1
			put(props, spec["model"], "Out%d" % n, p, float(spec["size"]) * K * rng.randf_range(0.8, 1.25),
					rng.randf_range(0, 360), land_h(p) - 0.1)
	var sky: Dictionary = recipe["skyline"]
	for i in int(sky["count"]):
		var x := lerpf(b.position.x - 6, b.end.x + 6, (i + rng.randf_range(0.1, 0.9)) / int(sky["count"]))
		var tp := Vector3(x, 0, b.position.y - rng.randf_range(4.0, 9.0))
		put(props, sky["model"], "Skyline%d" % i, tp, float(sky["size"]) * K * rng.randf_range(0.85, 1.2), 0.0, land_h(tp) - 0.2)

## One ruin on the land: a broken run of wall, a stub of tower or a column (some toppled), rubble at its feet.
func _ruin(parent: Node3D, label: String, at: Vector3) -> void:
	var g := group(label, parent)
	var base := land_h(at) - 0.3
	var yaw := rng.randf_range(0, 360)
	var dir := Vector3(cos(deg_to_rad(yaw)), 0, -sin(deg_to_rad(yaw)))
	match rng.randi() % 4:
		0, 1:                                                    # a broken stretch of wall, stepping down
			for k in rng.randi_range(2, 3):
				var p := at + dir * (k - 1) * 2.2
				var w := put(g, recipe["wall"], "Wall%d" % k, p, rng.randf_range(0.5, 1.3) * K, yaw + 180.0 * (k % 2), land_h(p) - 0.4)
				w.scale.x *= rng.randf_range(0.6, 0.9)
		2:                                                       # a tower stub
			put(g, recipe["corner"], "Tower", at, rng.randf_range(0.8, 1.4) * K, yaw, base)
		3:                                                       # columns, one fallen
			put(g, recipe["gate_side"], "Column", at, rng.randf_range(0.9, 1.3) * K, yaw, base)
			var fallen := put(g, recipe["gate_side"], "Fallen", at + dir * 2.0, 1.1 * K, yaw, land_h(at + dir * 2.0) + 0.5)
			fallen.rotation_degrees.z = 88.0
	for k in rng.randi_range(2, 4):
		var p := at + Vector3(rng.randf_range(-2.2, 2.2), 0, rng.randf_range(-2.2, 2.2))
		put(g, "rubble", "Rubble%d" % k, p, rng.randf_range(0.25, 0.45) * K, rng.randf_range(0, 360), land_h(p) - 0.1)


# ---------------------------------------------------------------- preview spawns (the real fight places its own)
func _spawns() -> void:
	var spawns := group("Spawns")
	var hero := Vector2i.ZERO; var boss := Vector2i.ZERO
	for c in cells:
		if cells[c] == "P": hero = c
		if cells[c] == "E": boss = c
	var near := func(from: Vector2i, kind: String, n: int) -> Array:
		var pool: Array = cells.keys().filter(func(c): return terrain(cells[c]) == kind)
		pool.sort_custom(func(x, y): return hexp(x).distance_to(hexp(from)) < hexp(y).distance_to(hexp(from)))
		return pool.slice(0, n)
	for c in near.call(boss, "enemy", 2):
		_mark(spawns, "enemy_golem", c, rng.randf_range(-12, 12))
	for c in near.call(hero, "friendly", 4):
		_mark(spawns, "player_soldier", c, 180.0 + rng.randf_range(-10, 10))

func _mark(parent: Node3D, label: String, c: Vector2i, yaw: float) -> void:
	var m := Marker3D.new(); m.name = "%s_%d_%d" % [label, c.x, c.y]
	parent.add_child(m); m.owner = scene
	m.position = hexp(c) + Vector3(0, tops[c], 0); m.rotation_degrees.y = yaw
	m.set_meta("height", (0.88 if label.ends_with("soldier") else 1.3) * K)

# ---------------------------------------------------------------- light
func _light() -> void:
	var L: Dictionary = recipe["light"]
	var env := Environment.new()
	env.background_mode = Environment.BG_COLOR; env.background_color = Color(L["background"])
	env.ambient_light_source = Environment.AMBIENT_SOURCE_COLOR
	env.ambient_light_color = Color(L["ambient_color"]); env.ambient_light_energy = float(L["ambient_energy"])
	env.tonemap_mode = Environment.TONE_MAPPER_AGX; env.tonemap_exposure = float(L["exposure"])
	env.ssao_enabled = true; env.ssao_radius = 0.8; env.ssao_intensity = 1.8
	env.glow_enabled = true; env.glow_intensity = 0.35; env.glow_bloom = 0.03
	env.fog_enabled = true; env.fog_light_color = Color(L["fog_color"]); env.fog_density = float(L["fog_density"])
	env.adjustment_enabled = true; env.adjustment_saturation = float(L["saturation"]); env.adjustment_contrast = float(L["contrast"])
	var we := WorldEnvironment.new(); we.name = "Environment"; we.environment = env
	scene.add_child(we); we.owner = scene
	var sun := DirectionalLight3D.new(); sun.name = "Sun"
	sun.light_color = Color(L["sun_color"]); sun.light_energy = float(L["sun_energy"])
	sun.shadow_enabled = true; sun.shadow_blur = 2.5; sun.shadow_opacity = float(L["shadow_opacity"])
	sun.directional_shadow_max_distance = 80
	scene.add_child(sun); sun.owner = scene
	var c := centroid(); var f: Array = L["sun_from"]
	sun.look_at_from_position(Vector3(c.x + f[0], f[1], c.y + f[2]), Vector3(c.x, 0, c.y), Vector3.UP)

# ---------------------------------------------------------------- camera: frame the board on a portrait screen
func _camera() -> void:
	tree.root.size = Vector2i(1080, 1920)
	var c := centroid()
	var pivot := Node3D.new(); pivot.name = "CameraPivot"; scene.add_child(pivot); pivot.owner = scene
	var cam := Camera3D.new(); cam.name = "Camera"; cam.keep_aspect = Camera3D.KEEP_WIDTH
	pivot.add_child(cam); cam.owner = scene
	cam.position = Vector3(0, CAM_DIST * sin(deg_to_rad(ELEVATION)), CAM_DIST * cos(deg_to_rad(ELEVATION)))
	var tile_pts: Array = []
	for cc in cells:
		for i in 6:
			var a := deg_to_rad(60.0 * i)
			tile_pts.append(hexp(cc) + Vector3(R * cos(a), tops[cc], R * sin(a)))
	var box := func() -> Rect2:
		var r := Rect2(cam.unproject_position(tile_pts[0]), Vector2.ZERO)
		for p in tile_pts: r = r.expand(cam.unproject_position(p))
		return r
	pivot.position = Vector3(c.x, 0.4, c.y)
	# narrowest fov at which a hex is no bigger than in the concept (17.5% of the width) and the board fits:
	# board + one hex either side across, and ~62% of the height (walls and stairs need the rest)
	var fov := 18.0
	for step in 60:
		cam.fov = fov
		cam.look_at_from_position(pivot.position + cam.position, pivot.position, Vector3.UP)
		var r: Rect2 = box.call()
		var hex_px := r.size.x / maxf(_cols_span(), 1.0)
		if r.size.x + 2.0 * hex_px <= 1080.0 and r.size.y <= 1920.0 * 0.70 and hex_px <= 1080.0 * 0.175: break
		fov += 1.0
	# put the board's centre a touch below the middle (the back wall and gate need the headroom)
	for step in 8:
		var r: Rect2 = box.call()
		var dy := (r.get_center().y - 1920.0 * 0.54) / 1920.0
		pivot.position.z += dy * maxf(bounds().size.y, 6.0)
		var dx := (r.get_center().x - 540.0) / 1080.0
		pivot.position.x += dx * maxf(bounds().size.x, 4.0)
		cam.look_at_from_position(pivot.position + cam.position, pivot.position, Vector3.UP)
	cam.position = cam.global_position - pivot.global_position
	var at := CameraAttributesPractical.new()
	var back := Vector3(c.x, 0, bounds().position.y); var front := Vector3(c.x, 0, bounds().end.y)
	at.dof_blur_far_enabled = true; at.dof_blur_far_distance = cam.global_position.distance_to(back) + 4.0
	at.dof_blur_far_transition = 8.0
	at.dof_blur_near_enabled = true; at.dof_blur_near_distance = cam.global_position.distance_to(front) - 2.0
	at.dof_blur_near_transition = 4.0
	at.dof_blur_amount = 0.08
	cam.attributes = at
	# the painted backdrop stands upright beyond the far edge of the land
	var card := MeshInstance3D.new(); card.name = "Backdrop"
	var qm := QuadMesh.new(); qm.size = Vector2(150, 84.4); card.mesh = qm
	var cm := StandardMaterial3D.new(); cm.albedo_texture = load(recipe["backdrop"])
	cm.shading_mode = BaseMaterial3D.SHADING_MODE_UNSHADED; cm.disable_fog = true
	card.material_override = cm; card.cast_shadow = GeometryInstance3D.SHADOW_CASTING_SETTING_OFF
	scene.add_child(card); card.owner = scene
	card.position = Vector3(c.x, low - 30.0 + 84.4 * 0.5, bounds().position.y - 14.0)

func _cols_span() -> float:
	var lo := 999; var hi := -999
	for c in cells: lo = mini(lo, c.x); hi = maxi(hi, c.x)
	return (hi - lo) * 0.75 + 1.0                                    # flat-top: columns step 3/4 of a hex width
