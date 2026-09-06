// Pix — the editor's document and every operation on it, as plain functions over an RGBA array.
// Nothing here touches the DOM or a canvas, so all of it runs (and is tested) headless in node.
// A doc is { w, h, data: Uint8ClampedArray(w*h*4) }. Colours are [r, g, b, a] arrays.

const Pix = (() => {
  const make = (w, h, data) => ({ w, h, data: data ? new Uint8ClampedArray(data) : new Uint8ClampedArray(w * h * 4) });
  const clone = (d) => make(d.w, d.h, d.data);
  const inside = (d, x, y) => x >= 0 && y >= 0 && x < d.w && y < d.h;
  const idx = (d, x, y) => (y * d.w + x) * 4;

  function get(d, x, y) {
    if (!inside(d, x, y)) return [0, 0, 0, 0];
    const i = idx(d, x, y);
    return [d.data[i], d.data[i + 1], d.data[i + 2], d.data[i + 3]];
  }

  function set(d, x, y, c) {
    if (!inside(d, x, y)) return;
    const i = idx(d, x, y);
    d.data[i] = c[0]; d.data[i + 1] = c[1]; d.data[i + 2] = c[2]; d.data[i + 3] = c[3];
  }

  const same = (a, b) => a[0] === b[0] && a[1] === b[1] && a[2] === b[2] && a[3] === b[3];
  const TRANSPARENT = [0, 0, 0, 0];

  // A brush of `size` is a square centred on the pixel, biased up-left for even sizes — what people expect.
  function stamp(d, x, y, c, size, mirror) {
    const from = -Math.floor((size - 1) / 2), to = Math.ceil((size - 1) / 2);
    for (let dy = from; dy <= to; dy++) {
      for (let dx = from; dx <= to; dx++) {
        set(d, x + dx, y + dy, c);
        if (mirror) set(d, d.w - 1 - (x + dx), y + dy, c);
      }
    }
  }

  // Bresenham, so a dragged pencil leaves no gaps.
  function linePoints(x0, y0, x1, y1) {
    const pts = [];
    let dx = Math.abs(x1 - x0), sx = x0 < x1 ? 1 : -1;
    let dy = -Math.abs(y1 - y0), sy = y0 < y1 ? 1 : -1;
    let err = dx + dy;
    for (;;) {
      pts.push([x0, y0]);
      if (x0 === x1 && y0 === y1) break;
      const e2 = 2 * err;
      if (e2 >= dy) { err += dy; x0 += sx; }
      if (e2 <= dx) { err += dx; y0 += sy; }
    }
    return pts;
  }

  function line(d, x0, y0, x1, y1, c, size = 1, mirror = false) {
    for (const [x, y] of linePoints(x0, y0, x1, y1)) stamp(d, x, y, c, size, mirror);
  }

  function rect(d, x0, y0, x1, y1, c, filled = false, size = 1, mirror = false) {
    const [l, r] = [Math.min(x0, x1), Math.max(x0, x1)], [t, b] = [Math.min(y0, y1), Math.max(y0, y1)];
    for (let y = t; y <= b; y++) {
      for (let x = l; x <= r; x++) {
        if (filled || y === t || y === b || x === l || x === r) stamp(d, x, y, c, size, mirror);
      }
    }
  }

  // Flood fill of the contiguous region sharing the clicked colour (alpha included, so it fills transparency too).
  function fill(d, x, y, c) {
    if (!inside(d, x, y)) return 0;
    const target = get(d, x, y);
    if (same(target, c)) return 0;
    const seen = new Uint8Array(d.w * d.h);
    const stack = [[x, y]];
    let n = 0;
    while (stack.length) {
      const [px, py] = stack.pop();
      if (!inside(d, px, py) || seen[py * d.w + px]) continue;
      if (!same(get(d, px, py), target)) continue;
      seen[py * d.w + px] = 1;
      set(d, px, py, c);
      n++;
      stack.push([px + 1, py], [px - 1, py], [px, py + 1], [px, py - 1]);
    }
    return n;
  }

  function replaceColour(d, from, to) {
    let n = 0;
    for (let i = 0; i < d.data.length; i += 4) {
      if (d.data[i] === from[0] && d.data[i + 1] === from[1] && d.data[i + 2] === from[2] && d.data[i + 3] === from[3]) {
        d.data[i] = to[0]; d.data[i + 1] = to[1]; d.data[i + 2] = to[2]; d.data[i + 3] = to[3];
        n++;
      }
    }
    return n;
  }

  function map(d, fx) {                                          // a new doc from a (x, y) -> [sx, sy] mapping
    const out = make(fx.w || d.w, fx.h || d.h);
    for (let y = 0; y < out.h; y++) {
      for (let x = 0; x < out.w; x++) {
        const [sx, sy] = fx.at(x, y);
        set(out, x, y, get(d, sx, sy));
      }
    }
    return out;
  }
  const flipH = (d) => map(d, { at: (x, y) => [d.w - 1 - x, y] });
  const flipV = (d) => map(d, { at: (x, y) => [x, d.h - 1 - y] });
  const rotate = (d) => map(d, { w: d.h, h: d.w, at: (x, y) => [y, d.h - 1 - x] });   // clockwise
  const nudge = (d, dx, dy) => map(d, { at: (x, y) => [x - dx, y - dy] });

  // The opaque extent, or null for an empty document.
  function bounds(d) {
    let l = d.w, t = d.h, r = -1, b = -1;
    for (let y = 0; y < d.h; y++) {
      for (let x = 0; x < d.w; x++) {
        if (d.data[idx(d, x, y) + 3]) { if (x < l) l = x; if (x > r) r = x; if (y < t) t = y; if (y > b) b = y; }
      }
    }
    return r < 0 ? null : { left: l, top: t, right: r, bottom: b, w: r - l + 1, h: b - t + 1 };
  }

  // The art cut to its opaque extent and placed at (ox, oy) on a fresh side×side cell — "crop" in the editor.
  function recanvas(d, side, ox, oy) {
    const bx = bounds(d);
    const out = make(side, side);
    if (!bx) return out;
    for (let y = 0; y < bx.h; y++) {
      for (let x = 0; x < bx.w; x++) set(out, ox + x, oy + y, get(d, bx.left + x, bx.top + y));
    }
    return out;
  }
  // Where the art sits for the game: centred, lowest opaque pixel on the bottom edge.
  function feetOnFloor(d, side) {
    const bx = bounds(d);
    if (!bx) return { side, ox: 0, oy: 0 };
    const cell = Math.max(side, bx.w, bx.h);
    return { side: cell, ox: Math.floor((cell - bx.w) / 2), oy: cell - bx.h };
  }
  function placement(d) {                                        // where the art currently sits in its cell
    const bx = bounds(d);
    return bx ? { ox: bx.left, oy: bx.top, w: bx.w, h: bx.h } : null;
  }

  // The distinct colours, most used first, transparent excluded.
  function palette(d, limit = 64) {
    const counts = new Map();
    for (let i = 0; i < d.data.length; i += 4) {
      if (!d.data[i + 3]) continue;
      const k = (d.data[i] << 24 | d.data[i + 1] << 16 | d.data[i + 2] << 8 | d.data[i + 3]) >>> 0;
      counts.set(k, (counts.get(k) || 0) + 1);
    }
    return [...counts.entries()].sort((a, b) => b[1] - a[1]).slice(0, limit)
      .map(([k]) => [k >>> 24, (k >>> 16) & 255, (k >>> 8) & 255, k & 255]);
  }

  const hex = (c) => "#" + [c[0], c[1], c[2]].map((v) => v.toString(16).padStart(2, "0")).join("");
  function fromHex(s) {
    const m = /^#?([0-9a-f]{6})$/i.exec((s || "").trim());
    if (!m) return null;
    const v = parseInt(m[1], 16);
    return [(v >> 16) & 255, (v >> 8) & 255, v & 255, 255];
  }

  // base64 <-> bytes, without the DOM.
  const B64 = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
  function toB64(bytes) {
    let out = "";
    for (let i = 0; i < bytes.length; i += 3) {
      const a = bytes[i], b = bytes[i + 1], c = bytes[i + 2];
      const n = (a << 16) | ((b || 0) << 8) | (c || 0);
      out += B64[n >> 18] + B64[(n >> 12) & 63] + (b === undefined ? "=" : B64[(n >> 6) & 63]) + (c === undefined ? "=" : B64[n & 63]);
    }
    return out;
  }
  function fromB64(s) {
    const clean = s.replace(/[^A-Za-z0-9+/]/g, "");
    const out = new Uint8ClampedArray(Math.floor(clean.length * 3 / 4));
    let o = 0;
    for (let i = 0; i < clean.length; i += 4) {
      const n = (B64.indexOf(clean[i]) << 18) | (B64.indexOf(clean[i + 1]) << 12)
        | ((B64.indexOf(clean[i + 2]) & 63) << 6) | (B64.indexOf(clean[i + 3]) & 63);
      out[o++] = n >> 16; if (i + 2 < clean.length) out[o++] = (n >> 8) & 255; if (i + 3 < clean.length) out[o++] = n & 255;
    }
    return out.subarray(0, o);
  }

  return { make, clone, get, set, same, TRANSPARENT, stamp, linePoints, line, rect, fill, replaceColour,
           flipH, flipV, rotate, nudge, bounds, recanvas, feetOnFloor, placement, palette, hex, fromHex,
           toB64, fromB64 };
})();

if (typeof module !== "undefined") module.exports = Pix;
if (typeof window !== "undefined") window.Pix = Pix;
