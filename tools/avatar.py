"""Draws avatar.png: an open ledger with a steadily rising line. Standard library only."""

from pathlib import Path
import struct
import zlib

SIZE, SCALE = 512, 2
N = SIZE * SCALE
NAVY, PAGE, SHADE, RULE, GOLD = (22, 42, 61), (244, 239, 226), (226, 218, 199), (190, 200, 203), (201, 146, 46)
LINE = [(0.20, 0.655), (0.32, 0.60), (0.44, 0.555), (0.56, 0.50), (0.68, 0.445), (0.80, 0.385)]


def near_line(x: float, y: float) -> float:
    best = 9.0
    for (ax, ay), (bx, by) in zip(LINE, LINE[1:]):
        t = max(0.0, min(1.0, ((x - ax) * (bx - ax) + (y - ay) * (by - ay)) / ((bx - ax) ** 2 + (by - ay) ** 2)))
        best = min(best, ((x - ax - t * (bx - ax)) ** 2 + (y - ay - t * (by - ay)) ** 2) ** 0.5)
    return best


def pixel(x: float, y: float) -> tuple[int, int, int]:
    sag = 0.035 * (1 - abs(x - 0.5) / 0.37) ** 2 if abs(x - 0.5) < 0.37 else 0.0
    top, bottom = 0.24 + sag, 0.74 + sag
    if abs(x - 0.5) >= 0.37 or not top < y < bottom:
        return NAVY
    if near_line(x, y) < 0.014 or any((x - a) ** 2 + (y - b) ** 2 < 0.024 ** 2 for a, b in LINE):
        return GOLD
    if abs(x - 0.5) < 0.012:
        return SHADE
    if (y - top) % 0.0715 < 0.005 and abs(x - 0.5) > 0.04:
        return RULE
    return PAGE


rows = [[pixel((i + 0.5) / N, (j + 0.5) / N) for i in range(N)] for j in range(N)]
raw = bytearray()
for j in range(0, N, SCALE):
    raw.append(0)
    for i in range(0, N, SCALE):
        block = [rows[j + b][i + a] for a in range(SCALE) for b in range(SCALE)]
        raw += bytes(sum(p[c] for p in block) // len(block) for c in range(3))


def chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


out = Path(__file__).resolve().parent.parent / "avatar.png"
out.write_bytes(
    b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", SIZE, SIZE, 8, 2, 0, 0, 0))
    + chunk(b"IDAT", zlib.compress(bytes(raw), 9)) + chunk(b"IEND", b"")
)
print(out, out.stat().st_size, "bytes")
