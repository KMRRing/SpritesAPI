"""From a diffusion model's picture to a game sprite, in the standard library.

The model is asked to draw the character on a flat bright green; this file keys that green out, crops to
the figure, averages it down to the target height on a pixel grid, snaps every pixel to a small palette,
draws a one-pixel outline, and hands back RGBA rows. Every step is a plain function over rows, so all of it
runs and is tested without a GPU — the model only has to produce the picture.

Sizes are what a sprite needs, not what a photo needs: a 1024×1024 input takes a second or two here.
"""
from __future__ import annotations

KEY = (255, 0, 255)                                            # the background the model is asked for: magenta, the
                                                               # sprite-sheet transparency colour pixel art knows


def border_colour(rows: list, w: int, h: int) -> tuple:
    """The colour the model actually painted the background: the most common colour in the outer ring of
    the picture, coarsely binned. The first real self-test asked for bright green and got a muted grey-green
    that a fixed key missed by a mile; the border is background in almost every generation."""
    ring = max(2, min(w, h) // 40)
    bins = {}
    for y in range(h):
        row = rows[y]
        if y < ring or y >= h - ring:
            xs = range(w)
        else:
            xs = list(range(ring)) + list(range(w - ring, w))
        for x in xs:
            i = 4 * x
            key = (row[i] >> 3, row[i + 1] >> 3, row[i + 2] >> 3)
            bins[key] = bins.get(key, 0) + 1
    r, g, b = max(bins, key=bins.get)
    return (r << 3) + 4, (g << 3) + 4, (b << 3) + 4


def dist2(a: tuple, r: int, g: int, b: int) -> int:
    return (a[0] - r) ** 2 + (a[1] - g) ** 2 + (a[2] - b) ** 2


def chroma_key(rows: list, w: int, h: int, key: tuple | None = None, tolerance: int = 0) -> tuple:
    """Alpha to 0 for the background. In place; returns the key colour used.

    The key is what the border says it is unless one is given. Two passes: a flood from the border over
    everything near the key (so a figure that happens to contain the key colour is not hollowed out from
    the inside), then a global pass at a tighter tolerance for pockets enclosed by the figure (between an
    arm and the body). Then a one-pixel fringe pass takes the tinted rim off the figure's edge."""
    if key is None:
        key = border_colour(rows, w, h)
    kr, kg, kb = key
    if not tolerance:
        # how far the border wanders from its own colour decides the tolerance: a flat screen keys tight,
        # a dithered one keys loose — clamped so armour greys never count as background
        ring = max(2, min(w, h) // 40)
        spread = []
        for y in list(range(ring)) + list(range(h - ring, h)):
            row = rows[y]
            for x in range(0, w, 4):
                spread.append(dist2(key, row[4 * x], row[4 * x + 1], row[4 * x + 2]))
        spread.sort()
        tolerance = max(40, min(120, int(spread[len(spread) * 9 // 10] ** 0.5) + 25))
    loose, tight = tolerance * tolerance, (tolerance * 2 // 3) ** 2
    near = bytearray(w * h)                                    # 1 where the pixel is background-coloured (loose)
    for y in range(h):
        row = rows[y]
        base = y * w
        for x in range(w):
            i = 4 * x
            if dist2(key, row[i], row[i + 1], row[i + 2]) <= loose:
                near[base + x] = 1
    gone = bytearray(w * h)
    stack = [p for p in range(w)] + [(h - 1) * w + p for p in range(w)] + \
            [y * w for y in range(h)] + [y * w + w - 1 for y in range(h)]
    while stack:
        p = stack.pop()
        if gone[p] or not near[p]:
            continue
        gone[p] = 1
        x, y = p % w, p // w
        if x > 0: stack.append(p - 1)
        if x < w - 1: stack.append(p + 1)
        if y > 0: stack.append(p - w)
        if y < h - 1: stack.append(p + w)
    for y in range(h):
        row = rows[y]
        base = y * w
        for x in range(w):
            i = 4 * x
            if gone[base + x] or dist2(key, row[i], row[i + 1], row[i + 2]) <= tight:
                row[i + 3] = 0
    # the fringe: an opaque pixel touching transparency and near the key is the key's halo on the figure's
    # edge. Decided against the alpha as it stands, then cleared, so one cleared pixel cannot take the row.
    halo = (tolerance * 5 // 4) ** 2
    fringe = []
    for y in range(h):
        row = rows[y]
        for x in range(w):
            i = 4 * x
            if not row[i + 3] or dist2(key, row[i], row[i + 1], row[i + 2]) > halo:
                continue
            if (x > 0 and not row[i - 1]) or (x < w - 1 and not row[i + 7]) or \
                    (y > 0 and not rows[y - 1][i + 3]) or (y < h - 1 and not rows[y + 1][i + 3]):
                fringe.append((y, i))
    for y, i in fringe:
        rows[y][i + 3] = 0
    return key


def bounds(rows: list, w: int, h: int) -> tuple | None:
    left, top, right, bottom = w, h, -1, -1
    for y, row in enumerate(rows):
        alpha = row[3::4]
        if not any(alpha):
            continue
        xs = [x for x in range(w) if alpha[x]]
        top = min(top, y)
        bottom = y
        left = min(left, xs[0])
        right = max(right, xs[-1])
    return None if right < 0 else (left, top, right, bottom)


def crop(rows: list, w: int, h: int, box: tuple) -> tuple:
    left, top, right, bottom = box
    out = [bytearray(row[4 * left:4 * (right + 1)]) for row in rows[top:bottom + 1]]
    return out, right - left + 1, bottom - top + 1


def downscale(rows: list, w: int, h: int, target_h: int) -> tuple:
    """Box-filter to `target_h` tall on a square-pixel grid: every output pixel is the average of the opaque
    source pixels under it, opaque when at least half the source is. Width follows the aspect ratio."""
    factor = h / target_h
    target_w = max(1, round(w / factor))
    out = []
    for oy in range(target_h):
        y0, y1 = int(oy * factor), max(int(oy * factor) + 1, int((oy + 1) * factor))
        row = bytearray(4 * target_w)
        for ox in range(target_w):
            x0, x1 = int(ox * factor), max(int(ox * factor) + 1, int((ox + 1) * factor))
            r = g = b = n = total = 0
            for y in range(y0, min(y1, h)):
                src = rows[y]
                for x in range(x0, min(x1, w)):
                    i = 4 * x
                    total += 1
                    if src[i + 3]:
                        r += src[i]; g += src[i + 1]; b += src[i + 2]; n += 1
            if total and n * 2 >= total:
                row[4 * ox:4 * ox + 4] = (r // n, g // n, b // n, 255)
        out.append(row)
    return out, target_w, target_h


def median_cut(colours: list, count: int) -> list:
    """`count` representative colours for a list of (r, g, b): split the box with the widest channel at its
    median, repeatedly, then average each box."""
    if not colours:
        return []
    boxes = [colours]
    while len(boxes) < count:
        candidates = []                                        # the boxes that can still be split, widest first
        for box in boxes:
            if len(box) < 2:
                continue
            spans = [max(c[k] for c in box) - min(c[k] for c in box) for k in range(3)]
            if max(spans) > 0:
                candidates.append((len(box), spans.index(max(spans)), box))
        if not candidates:
            break
        _, k, big = max(candidates, key=lambda t: t[0])
        big.sort(key=lambda c: c[k])
        mid = len(big) // 2
        boxes.remove(big)
        boxes += [big[:mid], big[mid:]]
    means = [tuple(sum(c[k] for c in box) // len(box) for k in range(3)) for box in boxes if box]
    return list(dict.fromkeys(means))                          # two pure boxes of one colour are one colour


def refine(colours: list, palette: list, rounds: int = 4) -> list:
    """A few rounds of k-means on the median-cut result: median cut splits at counts, so three clean clusters
    of equal size come out mixed; moving each centre to the mean of what it owns puts them right."""
    nearest = lambda c: min(range(len(palette)), key=lambda i: (palette[i][0] - c[0]) ** 2 + (palette[i][1] - c[1]) ** 2 + (palette[i][2] - c[2]) ** 2)
    for _ in range(rounds):
        owned = [[] for _ in palette]
        for c in colours:
            owned[nearest(c)].append(c)
        moved = [tuple(sum(c[k] for c in box) // len(box) for k in range(3)) if box else p for box, p in zip(owned, palette)]
        if moved == palette:
            break
        palette = moved
    return [p for p, box in zip(palette, owned) if box] or palette


def quantise(rows: list, w: int, h: int, count: int) -> list:
    """Every opaque pixel to its nearest palette colour. In place; returns the palette."""
    seen = [(row[i], row[i + 1], row[i + 2]) for row in rows for i in range(0, 4 * w, 4) if row[i + 3]]
    palette = median_cut(list(seen), count)
    if not palette:
        return []
    palette = refine(list(dict.fromkeys(seen)) if len(seen) > 4096 else seen, palette)
    cache = {}
    for row in rows:
        for i in range(0, 4 * w, 4):
            if not row[i + 3]:
                continue
            c = (row[i], row[i + 1], row[i + 2])
            best = cache.get(c)
            if best is None:
                best = min(palette, key=lambda p: (p[0] - c[0]) ** 2 + (p[1] - c[1]) ** 2 + (p[2] - c[2]) ** 2)
                cache[c] = best
            row[i:i + 3] = best
    return palette


def outline(rows: list, w: int, h: int, thickness: int = 1, colour: tuple = (20, 16, 24)) -> tuple:
    """A dark line around the figure, drawn on the transparent side so nothing inside is lost. The canvas
    grows by `thickness` on every side."""
    if thickness <= 0:
        return rows, w, h
    nw, nh = w + 2 * thickness, h + 2 * thickness
    out = [bytearray(4 * nw) for _ in range(nh)]
    for y in range(h):
        out[y + thickness][4 * thickness:4 * (thickness + w)] = rows[y]
    solid = [[bool(out[y][4 * x + 3]) for x in range(nw)] for y in range(nh)]
    for y in range(nh):
        for x in range(nw):
            if solid[y][x]:
                continue
            near = False
            for dy in range(-thickness, thickness + 1):
                for dx in range(-thickness, thickness + 1):
                    yy, xx = y + dy, x + dx
                    if 0 <= yy < nh and 0 <= xx < nw and solid[yy][xx] and abs(dx) + abs(dy) <= thickness:
                        near = True
                        break
                if near:
                    break
            if near:
                out[y][4 * x:4 * x + 4] = (*colour, 255)
    return out, nw, nh


def sprite_from(rows: list, w: int, h: int, height: int = 128, max_colours: int = 24,
                outline_thickness: int = 1, key: tuple | None = None) -> tuple:
    """The whole pipeline. Returns (rows, w, h, palette), or (None, 0, 0, reason) when nothing was drawn.
    The key is read off the picture's border unless given."""
    used = chroma_key(rows, w, h, key)
    box = bounds(rows, w, h)
    if box is None:
        return None, 0, 0, f"nothing but background (keyed on {used})"
    if (box[2] - box[0] + 1) * (box[3] - box[1] + 1) > 0.9 * w * h:
        return None, 0, 0, f"the background did not key out (keyed on {used}); the figure fills the frame"
    rows, w, h = crop(rows, w, h, box)
    inner = max(4, height - 2 * outline_thickness)
    rows, w, h = downscale(rows, w, h, inner)
    palette = quantise(rows, w, h, max_colours)
    rows, w, h = outline(rows, w, h, outline_thickness)
    return rows, w, h, palette
