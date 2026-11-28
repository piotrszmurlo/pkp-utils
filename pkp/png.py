"""Upscale the tiny ticket code PNG (1 px per module) so it stays sharp when shown on a phone."""
import struct, zlib

def _chunks(data):
    pos = 8
    while pos < len(data):
        n, typ = struct.unpack(">I4s", data[pos:pos + 8])
        yield typ, data[pos + 8:pos + 8 + n]
        pos += 12 + n

def _unfilter(raw, w, h, bpp):
    stride = (w * bpp + 7) // 8 if bpp < 8 else w * (bpp // 8)
    step = max(1, bpp // 8)
    rows, prev, i = [], bytearray(stride), 0
    for _ in range(h):
        f, line = raw[i], bytearray(raw[i + 1:i + 1 + stride])
        i += 1 + stride
        for x in range(stride):
            a = line[x - step] if x >= step else 0
            b, c = prev[x], prev[x - step] if x >= step else 0
            if f == 1: line[x] = (line[x] + a) & 255
            elif f == 2: line[x] = (line[x] + b) & 255
            elif f == 3: line[x] = (line[x] + (a + b) // 2) & 255
            elif f == 4:
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                line[x] = (line[x] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
        rows.append(line)
        prev = line
    return rows

def _dark_pixels(png):
    """Return rows of booleans (True = dark module). Handles the gray/palette PNGs the API returns."""
    assert png[:8] == b"\x89PNG\r\n\x1a\n", "not a PNG"
    idat, plte = b"", None
    for typ, body in _chunks(png):
        if typ == b"IHDR":
            w, h, depth, ctype, _, _, interlace = struct.unpack(">IIBBBBB", body)
        elif typ == b"PLTE":
            plte = body
        elif typ == b"IDAT":
            idat += body
    assert interlace == 0 and ctype in (0, 3), f"unsupported PNG (color type {ctype}, interlace {interlace})"
    rows = _unfilter(zlib.decompress(idat), w, h, depth)
    out = []
    for line in rows:
        bits = "".join(f"{byte:08b}" for byte in line)
        vals = [int(bits[x * depth:(x + 1) * depth], 2) for x in range(w)]
        if ctype == 3:
            lum = [sum(plte[v * 3:v * 3 + 3]) / 3 for v in vals]
        else:
            lum = [v * 255 / ((1 << depth) - 1) for v in vals]
        out.append([l < 128 for l in lum])
    return out

def upscale(png, scale=8, margin=4):
    """Nearest-neighbour upscale to a 1-bit grayscale PNG with a white quiet zone of `margin` modules."""
    dark = _dark_pixels(png)
    w = (len(dark[0]) + 2 * margin) * scale
    blank = [False] * len(dark[0])
    raw = bytearray()
    for row in [blank] * margin + dark + [blank] * margin:
        cells = [False] * margin + row + [False] * margin
        line = bytearray([0]) + bytes(0 if d else 255 for d in cells for _ in range(scale))
        raw += line * scale
    def chunk(t, b):
        return struct.pack(">I", len(b)) + t + b + struct.pack(">I", zlib.crc32(t + b))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, w, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes(raw), 9)) + chunk(b"IEND", b""))
