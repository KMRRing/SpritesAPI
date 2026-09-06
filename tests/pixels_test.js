// node tests/pixels_test.js — every editor operation, checked on tiny documents.
const assert = require("assert");
const Pix = require("../app/static/pixels.js");

const RED = [255, 0, 0, 255], BLUE = [0, 0, 255, 255], T = Pix.TRANSPARENT;
const opaque = (d) => { let n = 0; for (let i = 3; i < d.data.length; i += 4) if (d.data[i]) n++; return n; };

// pencil and brush size
{
  const d = Pix.make(8, 8);
  Pix.stamp(d, 3, 3, RED, 1);
  assert.deepStrictEqual(Pix.get(d, 3, 3), RED);
  assert.strictEqual(opaque(d), 1);
  Pix.stamp(d, 3, 3, RED, 3);
  assert.strictEqual(opaque(d), 9, "a 3-brush is a 3x3 square");
  Pix.stamp(d, 0, 0, RED, 2);
  assert.deepStrictEqual(Pix.get(d, -1, -1), T, "off the edge is nothing, never a crash");
}

// mirror mode paints both halves
{
  const d = Pix.make(8, 4);
  Pix.stamp(d, 1, 1, RED, 1, true);
  assert.deepStrictEqual(Pix.get(d, 1, 1), RED);
  assert.deepStrictEqual(Pix.get(d, 6, 1), RED);
  assert.strictEqual(opaque(d), 2);
}

// a dragged line has no gaps
{
  const d = Pix.make(10, 10);
  Pix.line(d, 0, 0, 9, 4, RED);
  assert.strictEqual(opaque(d), 10, "one pixel per column on a shallow line");
  assert.deepStrictEqual(Pix.get(d, 0, 0), RED);
  assert.deepStrictEqual(Pix.get(d, 9, 4), RED);
}

// rectangle: outline and filled
{
  const d = Pix.make(6, 6);
  Pix.rect(d, 1, 1, 4, 4, RED, false);
  assert.strictEqual(opaque(d), 12);
  Pix.rect(d, 1, 1, 4, 4, RED, true);
  assert.strictEqual(opaque(d), 16);
}

// flood fill stays inside the region; filling transparency fills the background only
{
  const d = Pix.make(6, 6);
  Pix.rect(d, 1, 1, 4, 4, RED, false);                          // a red ring
  assert.strictEqual(Pix.fill(d, 2, 2, BLUE), 4, "the 2x2 inside");
  assert.deepStrictEqual(Pix.get(d, 2, 2), BLUE);
  assert.deepStrictEqual(Pix.get(d, 0, 0), T, "outside untouched");
  assert.strictEqual(Pix.fill(d, 0, 0, BLUE), 20, "the outer transparent ring");
  assert.strictEqual(Pix.fill(d, 0, 0, BLUE), 0, "same colour: nothing to do");
}

// replace colour everywhere
{
  const d = Pix.make(4, 1);
  Pix.set(d, 0, 0, RED); Pix.set(d, 2, 0, RED); Pix.set(d, 3, 0, BLUE);
  assert.strictEqual(Pix.replaceColour(d, RED, BLUE), 2);
  assert.deepStrictEqual(Pix.get(d, 2, 0), BLUE);
  assert.deepStrictEqual(Pix.get(d, 1, 0), T);
}

// flips, rotation, nudge
{
  const d = Pix.make(3, 2);
  Pix.set(d, 0, 0, RED);                                         // top-left
  assert.deepStrictEqual(Pix.get(Pix.flipH(d), 2, 0), RED);
  assert.deepStrictEqual(Pix.get(Pix.flipV(d), 0, 1), RED);
  const r = Pix.rotate(d);
  assert.strictEqual(r.w, 2); assert.strictEqual(r.h, 3);
  assert.deepStrictEqual(Pix.get(r, 1, 0), RED, "clockwise: top-left goes to top-right");
  const n = Pix.nudge(d, 1, 1);
  assert.deepStrictEqual(Pix.get(n, 1, 1), RED);
  assert.deepStrictEqual(Pix.get(n, 0, 0), T);
  assert.deepStrictEqual(Pix.get(Pix.nudge(d, -1, 0), 0, 0), T, "nudged off the edge is gone");
}

// bounds, placement, feet on the floor, recanvas
{
  const d = Pix.make(10, 10);
  Pix.rect(d, 2, 1, 5, 6, RED, true);                            // 4 wide, 6 tall, top-left at (2,1)
  assert.deepStrictEqual(Pix.bounds(d), { left: 2, top: 1, right: 5, bottom: 6, w: 4, h: 6 });
  assert.deepStrictEqual(Pix.placement(d), { ox: 2, oy: 1, w: 4, h: 6 });
  assert.deepStrictEqual(Pix.feetOnFloor(d, 8), { side: 8, ox: 2, oy: 2 });
  assert.deepStrictEqual(Pix.feetOnFloor(d, 3), { side: 6, ox: 1, oy: 0 }, "never smaller than the art");
  const c = Pix.recanvas(d, 8, 2, 2);
  assert.strictEqual(c.w, 8);
  assert.deepStrictEqual(Pix.bounds(c), { left: 2, top: 2, right: 5, bottom: 7, w: 4, h: 6 }, "feet on row 7, the bottom");
  assert.strictEqual(opaque(c), 24);
  assert.strictEqual(Pix.bounds(Pix.make(3, 3)), null);
}

// palette, hex
{
  const d = Pix.make(4, 1);
  Pix.set(d, 0, 0, RED); Pix.set(d, 1, 0, RED); Pix.set(d, 2, 0, BLUE);
  assert.deepStrictEqual(Pix.palette(d), [RED, BLUE], "most used first, transparent left out");
  assert.strictEqual(Pix.hex(RED), "#ff0000");
  assert.deepStrictEqual(Pix.fromHex("#00FF00"), [0, 255, 0, 255]);
  assert.strictEqual(Pix.fromHex("nope"), null);
}

// base64 round trip, including lengths that need padding
{
  for (const n of [0, 1, 2, 3, 4, 5, 6, 7, 64 * 64 * 4]) {
    const bytes = new Uint8ClampedArray(n).map((_, i) => (i * 37 + 11) & 255);
    const back = Pix.fromB64(Pix.toB64(bytes));
    assert.deepStrictEqual([...back], [...bytes], `round trip of ${n} bytes`);
  }
  assert.strictEqual(Pix.toB64(new Uint8ClampedArray([77, 97, 110])), "TWFu");
  assert.strictEqual(Pix.toB64(new Uint8ClampedArray([77, 97])), "TWE=");
}

console.log("pixels: ok");
