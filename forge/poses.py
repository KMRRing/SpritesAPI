"""Pose templates for ControlNet OpenPose — the same six the game reads, front and back, drawn once here so
every unit of the army shares the same silhouettes.

A pose is 18 COCO keypoints in normalised coordinates (x to the right, y down, 0..1), any of them None
when the model should not see it. A back view is the same body with the face keypoints absent — that is
how OpenPose conditioning says "seen from behind" — and left and right swapped, because the viewer's left
is the character's right when it faces away.

render() draws the skeleton in OpenPose's own limb colours on black, which is what the ControlNet model was
trained on. Standard library only, so it runs (and is tested) anywhere.
"""
from __future__ import annotations

import math

from pngio import png_encode

KEYPOINTS = ("nose", "neck", "r_shoulder", "r_elbow", "r_wrist", "l_shoulder", "l_elbow", "l_wrist",
             "r_hip", "r_knee", "r_ankle", "l_hip", "l_knee", "l_ankle", "r_eye", "l_eye", "r_ear", "l_ear")

# controlnet_aux's draw_bodypose: limb pairs (0-indexed into KEYPOINTS) and the colour each is drawn in.
LIMBS = [(1, 2), (1, 5), (2, 3), (3, 4), (5, 6), (6, 7), (1, 8), (8, 9), (9, 10), (1, 11), (11, 12), (12, 13),
         (1, 0), (0, 14), (14, 16), (0, 15), (15, 17)]
COLOURS = [(255, 0, 0), (255, 85, 0), (255, 170, 0), (255, 255, 0), (170, 255, 0), (85, 255, 0), (0, 255, 0),
           (0, 255, 85), (0, 255, 170), (0, 255, 255), (0, 170, 255), (0, 85, 255), (0, 0, 255), (85, 0, 255),
           (170, 0, 255), (255, 0, 255), (255, 0, 170), (255, 0, 85)]

FACE = ("nose", "r_eye", "l_eye", "r_ear", "l_ear")
MIRROR = {"r_shoulder": "l_shoulder", "r_elbow": "l_elbow", "r_wrist": "l_wrist", "r_hip": "l_hip",
          "r_knee": "l_knee", "r_ankle": "l_ankle", "r_eye": "l_eye", "r_ear": "l_ear"}
MIRROR.update({v: k for k, v in MIRROR.items()})


def _front(**kp) -> dict:
    return {k: kp.get(k) for k in KEYPOINTS}


# A stocky standing figure, feet planted, occupying most of the cell; the head about a tenth of the height.
FRONT_IDLE = _front(
    nose=(0.50, 0.14), neck=(0.50, 0.24), r_eye=(0.48, 0.13), l_eye=(0.52, 0.13), r_ear=(0.46, 0.14), l_ear=(0.54, 0.14),
    r_shoulder=(0.38, 0.26), r_elbow=(0.32, 0.40), r_wrist=(0.31, 0.54),         # sword arm, lowered
    l_shoulder=(0.62, 0.26), l_elbow=(0.68, 0.38), l_wrist=(0.66, 0.50),         # shield arm, up a little
    r_hip=(0.43, 0.54), r_knee=(0.41, 0.72), r_ankle=(0.40, 0.90),
    l_hip=(0.57, 0.54), l_knee=(0.60, 0.72), l_ankle=(0.61, 0.90),
)

# Weight thrown forward, sword arm extended across the body, the off hand swung wide.
FRONT_ATTACK = _front(
    nose=(0.53, 0.16), neck=(0.52, 0.26), r_eye=(0.51, 0.15), l_eye=(0.55, 0.15), r_ear=(0.49, 0.16), l_ear=(0.57, 0.16),
    r_shoulder=(0.40, 0.28), r_elbow=(0.28, 0.34), r_wrist=(0.14, 0.38),         # extended
    l_shoulder=(0.64, 0.27), l_elbow=(0.76, 0.36), l_wrist=(0.84, 0.30),         # swung wide
    r_hip=(0.45, 0.55), r_knee=(0.34, 0.70), r_ankle=(0.28, 0.90),               # lunging leg
    l_hip=(0.58, 0.55), l_knee=(0.66, 0.72), l_ankle=(0.72, 0.90),
)

# On the ground: body horizontal near the bottom of the cell, head to the left.
FRONT_DEATH = _front(
    nose=(0.16, 0.78), neck=(0.24, 0.80), r_eye=(0.15, 0.76), l_eye=(0.17, 0.76), r_ear=(0.14, 0.78), l_ear=(0.18, 0.78),
    r_shoulder=(0.26, 0.74), r_elbow=(0.22, 0.62), r_wrist=(0.12, 0.60),
    l_shoulder=(0.26, 0.86), l_elbow=(0.36, 0.92), l_wrist=(0.46, 0.94),
    r_hip=(0.52, 0.78), r_knee=(0.68, 0.72), r_ankle=(0.84, 0.74),
    l_hip=(0.52, 0.84), l_knee=(0.68, 0.88), l_ankle=(0.86, 0.90),
)


# Three-quarter view, turned toward the viewer's right, lunging that way: shoulders and hips foreshortened,
# the nose shifted to the facing side, the far ear out of sight. The game mirrors it for the left.
FRONT_ATTACK_DIAG = _front(
    nose=(0.54, 0.16), neck=(0.51, 0.26), r_eye=(0.515, 0.15), l_eye=(0.555, 0.15), r_ear=None, l_ear=(0.575, 0.16),
    r_shoulder=(0.42, 0.28), r_elbow=(0.36, 0.40), r_wrist=(0.40, 0.50),         # the far arm, tucked
    l_shoulder=(0.60, 0.27), l_elbow=(0.72, 0.33), l_wrist=(0.86, 0.36),         # the near arm, out and forward
    r_hip=(0.46, 0.55), r_knee=(0.40, 0.72), r_ankle=(0.38, 0.90),
    l_hip=(0.57, 0.55), l_knee=(0.66, 0.71), l_ankle=(0.74, 0.88),               # the lunging leg
)


def mirror_x(pose: dict) -> dict:
    """The same pose facing the other way: x reflected, left and right kept as they are."""
    return {k: ((round(1 - v[0], 3), v[1]) if v else None) for k, v in pose.items()}


def back_of(pose: dict) -> dict:
    """The same body seen from behind: no face, sides swapped."""
    out = {}
    for name in KEYPOINTS:
        if name in FACE:
            out[name] = None
            continue
        source = MIRROR.get(name, name)
        p = pose.get(source)
        out[name] = (round(1 - p[0], 3), p[1]) if p else None
    return out


POSES = {
    "front_idle": FRONT_IDLE,
    "front_attack": FRONT_ATTACK,
    "front_attack_diag": FRONT_ATTACK_DIAG,
    "front_death": FRONT_DEATH,
    "back_idle": back_of(FRONT_IDLE),
    "back_attack": back_of(FRONT_ATTACK),
    "back_attack_diag": mirror_x(back_of(FRONT_ATTACK_DIAG)),  # turned away, still toward the viewer's right
    "back_death": back_of(FRONT_DEATH),
}


def pose_for(state: str) -> dict | None:
    """The template a state name maps to — exact, or by its facing and action words."""
    if state in POSES:
        return POSES[state]
    low = (state or "").lower()
    facings = [w for w in ("front", "back") if w in low]
    actions = [a for a, words in (("attack", ("attack", "strike", "swing", "hit")), ("death", ("death", "dead", "die", "down")),
                                  ("idle", ("idle", "stand", "ready"))) if any(w in low for w in words)]
    if not facings and not actions:
        return None                                            # nothing in the name says what it is
    action = actions[0] if actions else "idle"
    if action == "attack" and any(w in low for w in ("diag", "side", "quarter", "angle")):
        action = "attack_diag"
    return POSES.get(f"{facings[0] if facings else 'front'}_{action}")


# --------------------------------------------------------------------------------- drawing
def _disc(rows: list, size: int, cx: float, cy: float, r: float, colour: tuple) -> None:
    x0, x1 = max(0, int(cx - r - 1)), min(size - 1, int(cx + r + 1))
    y0, y1 = max(0, int(cy - r - 1)), min(size - 1, int(cy + r + 1))
    for y in range(y0, y1 + 1):
        row = rows[y]
        for x in range(x0, x1 + 1):
            if (x + 0.5 - cx) ** 2 + (y + 0.5 - cy) ** 2 <= r * r:
                row[4 * x:4 * x + 4] = (*colour, 255)


def _limb(rows: list, size: int, a: tuple, b: tuple, width: float, colour: tuple) -> None:
    """A thick line as a run of discs: what OpenPose draws as a rotated ellipse, near enough."""
    (ax, ay), (bx, by) = a, b
    steps = max(1, int(math.hypot(bx - ax, by - ay) / max(1.0, width / 3)))
    for i in range(steps + 1):
        t = i / steps
        _disc(rows, size, ax + (bx - ax) * t, ay + (by - ay) * t, width / 2, colour)


def render(pose: dict, size: int = 1024, scale: float = 1.0) -> list:
    """RGBA rows: the skeleton in OpenPose colours on opaque black. `scale` shrinks the figure towards the
    bottom-centre, for a pose that should sit smaller in the frame."""
    rows = [bytearray(b"\x00\x00\x00\xff" * size) for _ in range(size)]
    px = {}
    for name in KEYPOINTS:
        p = pose.get(name)
        if p:
            x = 0.5 + (p[0] - 0.5) * scale
            y = 1.0 - (1.0 - p[1]) * scale
            px[name] = (x * size, y * size)
    width = size * 0.012
    for (i, j), colour in zip(LIMBS, COLOURS):
        a, b = px.get(KEYPOINTS[i]), px.get(KEYPOINTS[j])
        if a and b:
            _limb(rows, size, a, b, width, colour)
    for name, colour in zip(KEYPOINTS, COLOURS):
        if name in px:
            _disc(rows, size, px[name][0], px[name][1], size * 0.008, colour)
    return rows


def render_png(pose: dict, size: int = 1024, scale: float = 1.0) -> bytes:
    return png_encode(size, size, render(pose, size, scale))


def as_json(pose: dict) -> dict:
    return {k: (list(v) if v else None) for k, v in pose.items()}


def from_json(doc: dict) -> dict:
    """A pose the client sent: any subset of keypoints, values checked to be a pair in 0..1."""
    out = {}
    for name in KEYPOINTS:
        v = doc.get(name)
        if isinstance(v, (list, tuple)) and len(v) == 2 and all(isinstance(c, (int, float)) for c in v) \
                and 0 <= v[0] <= 1 and 0 <= v[1] <= 1:
            out[name] = (float(v[0]), float(v[1]))
        else:
            out[name] = None
    return out


# --------------------------------------------------------------------------------- several on one canvas
def layout(count: int, size: int) -> tuple:
    """(width, height, cells) for `count` figures drawn together: two or three side by side on a wide
    canvas, four in a 2×2 grid. Each cell is (x, y, w, h). Dimensions stay multiples of 64 for the model."""
    if count <= 1:
        return size, size, [(0, 0, size, size)]
    if count == 2:
        w, h = size, size // 2
        return w, h, [(0, 0, w // 2, h), (w // 2, 0, w // 2, h)]
    if count == 3:                                             # a row, one floor line, the cells as big as 2x2's
        cell = size // 2
        return cell * 3, cell, [(0, 0, cell, cell), (cell, 0, cell, cell), (2 * cell, 0, cell, cell)]
    half = size // 2
    cells = [(0, 0, half, half), (half, 0, half, half), (0, half, half, half), (half, half, half, half)]
    return size, size, cells[:count]


def render_sheet(names: list, size: int = 1024, scale: float = 0.82) -> tuple:
    """The skeletons of `names`, each in its own cell of one canvas, in OpenPose colours on black. Returns
    (rows, width, height, cells). `scale` keeps each figure inside its cell with a margin, so a swung
    weapon has somewhere to go without crossing into the neighbour."""
    width, height, cells = layout(len(names), size)
    rows = [bytearray(b"\x00\x00\x00\xff" * width) for _ in range(height)]
    for name, (cx, cy, cw, ch) in zip(names, cells):
        pose = POSES[name] if name in POSES else pose_for(name)
        if pose is None:
            raise ValueError(f"no pose called {name!r}")
        cell = render(pose, cw, scale) if cw == ch else None
        if cell is None:                                       # a non-square cell: draw square, then crop rows
            cell = render(pose, cw, scale)[:ch] if cw > ch else render(pose, ch, scale)
        for y in range(ch):
            src = cell[y] if y < len(cell) else None
            if src is None:
                continue
            rows[cy + y][4 * cx:4 * (cx + cw)] = src[:4 * cw]
    return rows, width, height, cells
