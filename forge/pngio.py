"""PNG in and out with the standard library only — the same codec SpritesAPI uses. Every non-interlaced
colour type and bit depth decodes to 8-bit RGBA rows; encoding writes 8-bit RGBA."""
from __future__ import annotations

import struct
import zlib

PNG_SIG = b"\x89PNG\r\n\x1a\n"
CHANNELS = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}


def _unfilter(kind: int, line: bytearray, prev: bytearray, bpp: int) -> None:
    """Undo one scanline's filter in place. `prev` is the previous unfiltered line (zeros on the first)."""
    if kind == 0:
        return
    if kind == 1:                                              # Sub
        for i in range(bpp, len(line)):
            line[i] = (line[i] + line[i - bpp]) & 255
    elif kind == 2:                                            # Up
        for i in range(len(line)):
            line[i] = (line[i] + prev[i]) & 255
    elif kind == 3:                                            # Average
        for i in range(len(line)):
            left = line[i - bpp] if i >= bpp else 0
            line[i] = (line[i] + ((left + prev[i]) >> 1)) & 255
    elif kind == 4:                                            # Paeth
        for i in range(len(line)):
            a = line[i - bpp] if i >= bpp else 0
            b = prev[i]
            c = prev[i - bpp] if i >= bpp else 0
            p = a + b - c
            pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
            line[i] = (line[i] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
    else:
        raise ValueError(f"PNG filter type {kind}")


def _samples(line: bytes, depth: int, count: int) -> list:
    """The first `count` samples of a scanline as integers, whatever the bit depth (16-bit keeps the high byte)."""
    if depth == 8:
        return list(line[:count])
    if depth == 16:
        return list(line[0:2 * count:2])
    out, per, mask = [], 8 // depth, (1 << depth) - 1
    for byte in line:
        for k in range(per):
            out.append((byte >> (8 - depth * (k + 1))) & mask)
            if len(out) == count:
                return out
    return out


def _to_rgba(line: bytes, width: int, ctype: int, depth: int, plte: bytes, trns: bytes) -> bytearray:
    out = bytearray(4 * width)
    if ctype == 6:
        return bytearray(line[:4 * width]) if depth == 8 else bytearray(line[0:8 * width:2][:4 * width])
    if ctype == 4:
        pairs = line[:2 * width] if depth == 8 else line[0:4 * width:2][:2 * width]
        for x in range(width):
            out[4 * x:4 * x + 4] = (pairs[2 * x], pairs[2 * x], pairs[2 * x], pairs[2 * x + 1])
        return out
    if ctype == 2:
        rgb = line[:3 * width] if depth == 8 else line[0:6 * width:2][:3 * width]
        key = (trns[1], trns[3], trns[5]) if len(trns) >= 6 and depth == 8 else \
              (trns[0], trns[2], trns[4]) if len(trns) >= 6 else None
        for x in range(width):
            r, g, b = rgb[3 * x:3 * x + 3]
            out[4 * x:4 * x + 4] = (r, g, b, 0 if (r, g, b) == key else 255)
        return out
    if ctype == 3:
        for x, index in enumerate(_samples(line, depth, width)):
            out[4 * x:4 * x + 3] = plte[3 * index:3 * index + 3] if 3 * index + 3 <= len(plte) else b"\0\0\0"
            out[4 * x + 3] = trns[index] if index < len(trns) else 255
        return out
    if ctype == 0:
        scale = 255 // ((1 << depth) - 1) if depth < 8 else 1
        key = (trns[1] if depth <= 8 else trns[0]) if len(trns) >= 2 else None
        for x, grey in enumerate(_samples(line, depth, width)):
            level = grey * scale
            out[4 * x:4 * x + 4] = (level, level, level, 0 if grey == key else 255)
        return out
    raise ValueError(f"PNG colour type {ctype}")


def png_decode(data: bytes) -> tuple:
    """(width, height, rows) with every row a bytearray of RGBA."""
    if data[:8] != PNG_SIG:
        raise ValueError("not a PNG")
    pos, header, idat, plte, trns = 8, None, [], b"", b""
    while pos + 8 <= len(data):
        length = struct.unpack(">I", data[pos:pos + 4])[0]
        tag, body = data[pos + 4:pos + 8], data[pos + 8:pos + 8 + length]
        pos += 12 + length
        if tag == b"IHDR":
            header = struct.unpack(">IIBBBBB", body)
        elif tag == b"PLTE":
            plte = body
        elif tag == b"tRNS":
            trns = body
        elif tag == b"IDAT":
            idat.append(body)
        elif tag == b"IEND":
            break
    if header is None:
        raise ValueError("PNG without a header")
    width, height, depth, ctype, _compression, _filter, interlace = header
    if interlace:
        raise ValueError("interlaced PNG")                   # SpriteLab does not make these; refuse honestly
    bits = CHANNELS[ctype] * depth
    stride, bpp = (width * bits + 7) // 8, max(1, bits // 8)
    raw = zlib.decompress(b"".join(idat))
    rows, prev, at = [], bytearray(stride), 0
    for _ in range(height):
        line = bytearray(raw[at + 1:at + 1 + stride])
        _unfilter(raw[at], line, prev, bpp)
        rows.append(_to_rgba(line, width, ctype, depth, plte, trns))
        prev, at = line, at + 1 + stride
    return width, height, rows


def png_encode(width: int, height: int, rows: list) -> bytes:
    """8-bit RGBA, unfiltered scanlines. Pixel art compresses well enough without the filter guesswork."""
    def chunk(tag: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", zlib.crc32(tag + body) & 0xFFFFFFFF)

    raw = b"".join(b"\x00" + bytes(row) for row in rows)
    return (PNG_SIG + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))
