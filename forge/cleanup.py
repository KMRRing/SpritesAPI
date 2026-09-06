"""From a diffusion model's picture to a game sprite, in the standard library.

The model is asked to draw the character on a flat bright green; this file keys that green out, crops to
the figure, averages it down to the target height on a pixel grid, snaps every pixel to a small palette,
draws a one-pixel outline, and hands back RGBA rows. Every step is a plain function over rows, so all of it
runs and is tested without a GPU — the model only has to produce the picture.

Sizes are what a sprite needs, not what a photo needs: a 1024×1024 input takes a second or two here.
"""
from __future__ import annotations

KEY = (0, 255, 0)                                              # the background the model is asked for


def chroma_key(rows: list, w: int, h: int, key: tuple = KEY, tolerance: int = 110) -> None:
    """Alpha to 0 wherever the pixel is near the key colour. In place. Tolerance is a distance in RGB —
    generous, because the model never draws a perfectly flat field."""
    kr, kg, kb = key
    t2 = tolerance * tolerance
    for row in rows:
        for x in range(w):
            i = 4 * x
            r, g, b = row[i], row[i + 1], row[i + 2]
            if (r - kr) ** 2 + (g - kg) ** 2 + (b - kb) ** 2 <= t2:
                row[i + 3] = 0
            elif g > r + 40 and g > b + 40 and g > 120:        # green spill on an edge: pull the green down
                row[i + 1] = max(r, b)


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
                outline_thickness: int = 1, key: tuple = KEY) -> tuple:
    """The whole pipeline. Returns (rows, w, h, palette), or (None, 0, 0, reason) when nothing was drawn."""
    chroma_key(rows, w, h, key)
    box = bounds(rows, w, h)
    if box is None:
        return None, 0, 0, "nothing but background"
    rows, w, h = crop(rows, w, h, box)
    inner = max(4, height - 2 * outline_thickness)
    rows, w, h = downscale(rows, w, h, inner)
    palette = quantise(rows, w, h, max_colours)
    rows, w, h = outline(rows, w, h, outline_thickness)
    return rows, w, h, palette
