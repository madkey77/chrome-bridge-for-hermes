#!/usr/bin/env python3
"""Render the extension icons from an SVG in assets/ (stdlib only + a local Chrome/Chromium).

    python3 scripts/make_icons.py            # assets/icon-c.svg -> extension/icons/icon{16,32,48,128}.png
    python3 scripts/make_icons.py --icon c --out DIR

Chrome renders the SVG once, large and on a transparent background; each size is then
box-filtered down from it.
"""
from __future__ import annotations

import argparse
import pathlib
import shutil
import struct
import subprocess
import sys
import tempfile
import zlib

ROOT = pathlib.Path(__file__).resolve().parents[1]
ASSETS = ROOT / "assets"
OUT = ROOT / "extension" / "icons"
SIZES = (16, 32, 48, 128)


def find_chrome() -> str | None:
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser"):
        path = shutil.which(name)
        if path:
            return path
    return None


RENDER = 768  # rendered once at this size, then box-filtered down (768 = 48 * 16 = 128 * 6)
WINDOW = 1024  # headless Chrome has a minimum window width; the icon sits in the top-left corner


def decode_png(data: bytes) -> tuple[int, int, list[bytearray]]:
    """8-bit RGBA or RGB PNG -> (width, height, rows of RGBA bytes)."""
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("not a PNG")
    pos, idat, w = 8, bytearray(), 0
    while pos < len(data):
        n, tag = struct.unpack(">I4s", data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + n]
        if tag == b"IHDR":
            w, h, depth, ctype = struct.unpack(">IIBB", body[:10])
            if depth != 8 or ctype not in (2, 6) or body[12] != 0:
                raise ValueError("unsupported PNG format")
        elif tag == b"IDAT":
            idat += body
        pos += 12 + n
    bpp = 4 if ctype == 6 else 3
    raw = zlib.decompress(bytes(idat))
    stride = w * bpp
    rows, prev, i = [], bytearray(stride), 0
    for _ in range(h):
        f, line = raw[i], bytearray(raw[i + 1:i + 1 + stride])
        i += 1 + stride
        for x in range(stride):
            a = line[x - bpp] if x >= bpp else 0
            b = prev[x]
            c = prev[x - bpp] if x >= bpp else 0
            if f == 1:
                line[x] = (line[x] + a) & 255
            elif f == 2:
                line[x] = (line[x] + b) & 255
            elif f == 3:
                line[x] = (line[x] + (a + b) // 2) & 255
            elif f == 4:
                pa, pb, pc = abs(b - c), abs(a - c), abs(a + b - 2 * c)
                line[x] = (line[x] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
        prev = line
        if bpp == 3:
            line = bytearray(v for px in range(w) for v in (*line[px * 3:px * 3 + 3], 255))
        rows.append(line)
    return w, h, rows


def encode_png(n: int, rows: list[bytes]) -> bytes:
    def chunk(tag: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", zlib.crc32(tag + body))
    raw = b"".join(b"\x00" + bytes(r) for r in rows)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", n, n, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def downscale(rows: list[bytearray], n: int) -> list[bytes]:
    """Box filter (premultiplied alpha) of the top-left RENDER x RENDER square down to n x n."""
    k = RENDER // n
    out = []
    for j in range(n):
        line = bytearray()
        for i in range(n):
            r = g = b = a = 0
            for y in range(j * k, j * k + k):
                row = rows[y]
                for x in range(i * k * 4, (i * k + k) * 4, 4):
                    al = row[x + 3]
                    r += row[x] * al
                    g += row[x + 1] * al
                    b += row[x + 2] * al
                    a += al
            line += bytes((r // a, g // a, b // a, a // (k * k)) if a else (0, 0, 0, 0))
        out.append(bytes(line))
    return out


def render(chrome: str, svg: pathlib.Path, workdir: pathlib.Path) -> list[bytearray]:
    page = workdir / "icon.html"
    page.write_text(
        "<!doctype html><html><head><style>html,body{margin:0;background:transparent;overflow:hidden}"
        f"img{{display:block;width:{RENDER}px;height:{RENDER}px}}</style></head>"
        f"<body><img src=\"{svg.as_uri()}\"></body></html>", encoding="utf-8")
    shot = workdir / "shot.png"
    subprocess.run(
        [chrome, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--no-first-run",
         f"--user-data-dir={workdir / 'profile'}", "--allow-file-access-from-files",
         "--default-background-color=00000000", "--force-device-scale-factor=1",
         f"--window-size={WINDOW},{WINDOW}", f"--screenshot={shot}", page.as_uri()],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
    w, h, rows = decode_png(shot.read_bytes())
    if w < RENDER or h < RENDER:
        raise RuntimeError(f"chrome rendered {w}x{h}, expected at least {RENDER}x{RENDER}")
    return rows


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--icon", default="c", help="which assets/icon-<x>.svg to use (default: c)")
    ap.add_argument("--out", type=pathlib.Path, default=OUT)
    args = ap.parse_args(argv)
    svg = ASSETS / f"icon-{args.icon}.svg"
    if not svg.is_file():
        print(f"no such icon: {svg}", file=sys.stderr)
        return 2
    chrome = find_chrome()
    if not chrome:
        print("Chrome or Chromium is needed to render the icons", file=sys.stderr)
        return 2
    args.out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="make-icons-") as tmp:
        rows = render(chrome, svg.resolve(), pathlib.Path(tmp))
    for n in SIZES:
        dest = args.out / f"icon{n}.png"
        dest.write_bytes(encode_png(n, downscale(rows, n)))
        print(dest)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
