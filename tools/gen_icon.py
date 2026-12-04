#!/usr/bin/env python3
"""Generate app icon PNGs with only the stdlib (SDF rasteriser)."""
import math, os, struct, zlib, sys

S = 1024


def lerp(a, b, t):
    return a + (b - a) * t


def rounded_rect_sdf(px, py, cx, cy, hw, hh, r):
    qx = abs(px - cx) - (hw - r)
    qy = abs(py - cy) - (hh - r)
    ax, ay = max(qx, 0.0), max(qy, 0.0)
    return math.hypot(ax, ay) + min(max(qx, qy), 0.0) - r


def circle_sdf(px, py, cx, cy, rad):
    return math.hypot(px - cx, py - cy) - rad


def blend(dst, src, a):
    if a <= 0:
        return dst
    if a >= 1:
        return src
    return tuple(int(round(lerp(dst[i], src[i], a))) for i in range(3))


def main(outdir):
    buf = bytearray(S * S * 4)
    c1 = (37, 99, 235)      # blue
    c2 = (6, 182, 212)      # cyan
    card = (255, 255, 255)
    chip = (29, 78, 216)
    for y in range(S):
        for x in range(S):
            px, py = x + 0.5, y + 0.5
            a0 = max(0.0, min(1.0, 0.5 - rounded_rect_sdf(px, py, 512, 512, 500, 500, 225)))
            if a0 <= 0:
                continue
            t = (x + y) / (2.0 * S)
            r = int(lerp(c1[0], c2[0], t)); g = int(lerp(c1[1], c2[1], t)); b = int(lerp(c1[2], c2[2], t))
            # card body
            ac = max(0.0, min(1.0, 0.5 - rounded_rect_sdf(px, py, 512, 505, 300, 195, 46)))
            r, g, b = blend((r, g, b), card, ac)
            # chip
            ach = max(0.0, min(1.0, 0.5 - rounded_rect_sdf(px, py, 380, 505, 62, 48, 14)))
            r, g, b = blend((r, g, b), chip, ach)
            # chip contact lines
            for i in (-1, 0, 1):
                al = max(0.0, min(1.0, 0.5 - rounded_rect_sdf(px, py, 380 + i * 30, 505, 5, 34, 3)))
                r, g, b = blend((r, g, b), card, al * 0.85)
            # signal arcs
            for rad, w in ((150, 15), (215, 17), (280, 19)):
                d = abs(circle_sdf(px, py, 640, 400, rad)) - w / 2
                aa = max(0.0, min(1.0, 0.5 - d))
                if aa > 0:
                    ang = math.degrees(math.atan2(py - 400, px - 640))
                    if -62 <= ang <= 62:
                        r, g, b = blend((r, g, b), card, aa)
            # dot at wave origin
            ad = max(0.0, min(1.0, 0.5 - circle_sdf(px, py, 640, 400, 26)))
            r, g, b = blend((r, g, b), card, ad)
            i = (y * S + x) * 4
            buf[i:i + 4] = bytes((r, g, b, int(round(a0 * 255))))

    raw = b''.join(b'\x00' + bytes(buf[y * S * 4:(y + 1) * S * 4]) for y in range(S))

    def chunk(tag, data):
        c = struct.pack('>I', len(data)) + tag + data
        return c + struct.pack('>I', zlib.crc32(tag + data) & 0xffffffff)

    png = (b'\x89PNG\r\n\x1a\n' +
           chunk(b'IHDR', struct.pack('>IIBBBBB', S, S, 8, 6, 0, 0, 0)) +
           chunk(b'IDAT', zlib.compress(raw, 9)) + chunk(b'IEND', b''))
    os.makedirs(outdir, exist_ok=True)
    with open(os.path.join(outdir, 'icon_1024x1024.png'), 'wb') as f:
        f.write(png)
    print('wrote', os.path.join(outdir, 'icon_1024x1024.png'))


if __name__ == '__main__':
    main(sys.argv[1] if len(sys.argv) > 1 else '.')
