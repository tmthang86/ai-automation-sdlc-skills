from __future__ import annotations

import json
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SHARED_DIR = REPO_ROOT / "shared"
sys.path.insert(0, str(SHARED_DIR))

import contact_sheet as cs  # noqa: E402


def _independent_paeth(a: int, b: int, c: int) -> int:
    """Independent reference PNG Paeth predictor (never uses production code as oracle)."""
    p = a + b - c
    da, db, dc = abs(p - a), abs(p - b), abs(p - c)
    if da <= db and da <= dc:
        return a
    return b if db <= dc else c


def _make_raw_png(
    width: int,
    height: int,
    color_type: int,
    rows_bytes: list[bytes],
    *,
    filter_type: int = 0,
    trns: bytes | None = None,
    corrupt_crc: bool = False,
    omit_iend: bool = False,
) -> bytes:
    def _chunk(ctype: bytes, payload: bytes, bad_crc: bool = False) -> bytes:
        crc = zlib.crc32(ctype + payload) & 0xFFFFFFFF
        if bad_crc:
            crc ^= 0x12345678
        return struct.pack(">I", len(payload)) + ctype + payload + struct.pack(">I", crc)

    bpp = {0: 1, 2: 3, 4: 2, 6: 4}[color_type]
    stride = width * bpp
    raw = bytearray()
    prev = bytes(stride)
    for row in rows_bytes:
        raw.append(filter_type)
        if filter_type == 0:
            raw.extend(row)
        elif filter_type == 1:
            for i in range(stride):
                raw.append((row[i] - (row[i - bpp] if i >= bpp else 0)) & 0xFF)
        elif filter_type == 2:
            for i in range(stride):
                raw.append((row[i] - prev[i]) & 0xFF)
        elif filter_type == 3:
            for i in range(stride):
                left = row[i - bpp] if i >= bpp else 0
                raw.append((row[i] - ((left + prev[i]) >> 1)) & 0xFF)
        elif filter_type == 4:
            for i in range(stride):
                left = row[i - bpp] if i >= bpp else 0
                up = prev[i]
                ul = prev[i - bpp] if i >= bpp else 0
                raw.append((row[i] - _independent_paeth(left, up, ul)) & 0xFF)
        prev = row

    ihdr = struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0)
    idat = zlib.compress(bytes(raw), level=6)
    out = b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr)
    if trns is not None:
        out += _chunk(b"tRNS", trns)
    out += _chunk(b"IDAT", idat, bad_crc=corrupt_crc)
    if not omit_iend:
        out += _chunk(b"IEND", b"")
    return out


def _write_pattern_png(
    path: Path,
    width: int,
    height: int,
    *,
    shift: int = 0,
    solid: tuple[int, int, int] | None = None,
    red_banner_rows: tuple[int, int] | None = None,
) -> None:
    rgb = bytearray(width * height * 3)
    for y in range(height):
        is_banner = red_banner_rows is not None and (red_banner_rows[0] <= y < red_banner_rows[1])
        for x in range(width):
            off = (y * width + x) * 3
            if is_banner:
                rgb[off], rgb[off + 1], rgb[off + 2] = 220, 30, 30
            elif solid is not None:
                rgb[off], rgb[off + 1], rgb[off + 2] = solid
            else:
                block = ((x + shift) // 16 + y // 16) % 2
                base = 220 if block == 0 else 30
                rgb[off] = base
                rgb[off + 1] = (base + (x * 2) % 40) % 256
                rgb[off + 2] = (base + (y * 2) % 40) % 256
    path.write_bytes(cs.encode_png_rgb(width, height, bytes(rgb)))


class ContactSheetTests(unittest.TestCase):
    def test_png_decode_filters_trns_and_rejects_corrupt_or_incomplete(self) -> None:
        w, h = 8, 6
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            rows = [bytes(((x * 29 + y * 41 + c * 17) % 256) for x in range(w) for c in range(3)) for y in range(h)]
            expected = b"".join(rows)
            for ftype in (0, 1, 2, 3, 4):
                p = root / f"rgb_f{ftype}.png"
                p.write_bytes(_make_raw_png(w, h, 2, rows, filter_type=ftype))
                dw, dh, drgb = cs.decode_png_rgb(p, allow_pillow=False)
                self.assertEqual((dw, dh), (w, h))
                self.assertEqual(drgb, expected)

            # RGBA + tRNS grayscale parity with DARK_SLATE_RGB
            rgba_rows = [b"".join(bytes([200, 100, 50, 255 if x % 2 == 0 else 0]) for x in range(w)) for _ in range(h)]
            p_rgba = root / "rgba.png"
            p_rgba.write_bytes(_make_raw_png(w, h, 6, rgba_rows, filter_type=1))
            _, _, drgb_pure = cs.decode_png_rgb(p_rgba, allow_pillow=False)
            _, _, drgb_auto = cs.decode_png_rgb(p_rgba, allow_pillow=True)
            self.assertEqual(drgb_pure, drgb_auto)
            self.assertEqual(drgb_pure[3:6], bytes(cs.DARK_SLATE_RGB))

            gray_rows = [bytes([10 if x == 0 else 120 for x in range(w)]) for _ in range(h)]
            p_trns = root / "gray_trns.png"
            p_trns.write_bytes(_make_raw_png(w, h, 0, gray_rows, trns=struct.pack(">H", 10)))
            _, _, drgb_t = cs.decode_png_rgb(p_trns, allow_pillow=False)
            self.assertEqual(drgb_t[:3], bytes(cs.DARK_SLATE_RGB))
            self.assertEqual(drgb_t[3:6], bytes([120, 120, 120]))

            # Corrupt CRC and missing IEND MUST fail closed
            p_bad_crc = root / "bad_crc.png"
            p_bad_crc.write_bytes(_make_raw_png(w, h, 2, rows, corrupt_crc=True))
            with self.assertRaises(ValueError):
                cs.decode_png_rgb(p_bad_crc)

            p_no_iend = root / "no_iend.png"
            p_no_iend.write_bytes(_make_raw_png(w, h, 2, rows, omit_iend=True))
            with self.assertRaises(ValueError):
                cs.decode_png_rgb(p_no_iend)

            # Over-length zlib stream (extra trailing scanline in 1x1 PNG) MUST fail closed (R2-F15)
            ihdr_1x1 = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
            extra_raw = b"\x00\x11\x22\x33\x00\x44\x55\x66"  # 2 scanlines for height=1!
            def _mk_chunk(ctype: bytes, data: bytes) -> bytes:
                return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", zlib.crc32(ctype + data) & 0xFFFFFFFF)
            p_extra = root / "extra_scanline.png"
            p_extra.write_bytes(
                b"\x89PNG\r\n\x1a\n"
                + _mk_chunk(b"IHDR", ihdr_1x1)
                + _mk_chunk(b"IDAT", zlib.compress(extra_raw))
                + _mk_chunk(b"IEND", b"")
            )
            with self.assertRaises(ValueError):
                cs.decode_png_rgb(p_extra, allow_pillow=False)

    def test_thin_red_banner_is_never_dropped_and_invalid_dims_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            base = root / "base.png"
            banner = root / "banner.png"
            dup = root / "dup.png"
            # Full-width 20px red alert bar on a large viewport (Opus F10 regression case!)
            _write_pattern_png(base, 480, 300, solid=(240, 240, 240))
            _write_pattern_png(dup, 480, 300, solid=(240, 240, 240))
            _write_pattern_png(banner, 480, 300, solid=(240, 240, 240), red_banner_rows=(10, 18))

            # Both exact mode (QA) and visual mode (Explorer) MUST retain the thin red banner frame!
            out_exact = root / "sheet_exact.png"
            rep_exact = cs.compose_contact_sheet(
                [("BASE", base), ("DUP", dup), ("BANNER", banner)],
                out_exact,
                dedup_mode="exact",
            )
            self.assertEqual(rep_exact["included_count"], 2)
            self.assertEqual(rep_exact["skipped_count"], 1)
            self.assertEqual([x["label"] for x in rep_exact["included"]], ["BASE", "BANNER"])
            self.assertTrue(rep_exact["included"][0]["tile_id"].startswith("T01"))

            out_visual = root / "sheet_visual.png"
            rep_visual = cs.compose_contact_sheet(
                [("BASE", base), ("BANNER", banner)],
                out_visual,
                dedup_mode="visual",
                dedup_threshold_pct=5.0,
            )
            self.assertEqual(rep_visual["included_count"], 2, "Thin red banner must NOT be dedup-dropped!")

            with self.assertRaises(ValueError):
                cs.compose_contact_sheet([("A", base)], root / "bad.png", tile_max_width=0)
            with self.assertRaises(ValueError):
                cs.compose_contact_sheet([("A", base)], root / "bad.png", cols=0)

    def test_filmstrip_and_cli(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            frames = []
            for i in range(4):
                p = root / f"f{i}.png"
                _write_pattern_png(p, 128, 80, shift=i * 2)
                frames.append(p)
            clean_out = root / "clean.png"
            res_clean = cs.check_filmstrip(frames, out_path=clean_out, expect_change=True)
            self.assertFalse(res_clean["flagged"])
            self.assertFalse(clean_out.exists())

            blank = root / "blank.png"
            _write_pattern_png(blank, 128, 80, solid=(255, 255, 255))
            bad_out = root / "bad.png"
            res_bad = cs.check_filmstrip([frames[0], blank, frames[1]], out_path=bad_out)
            self.assertTrue(res_bad["flagged"])
            self.assertTrue(bad_out.exists())

            r_cli = subprocess.run(
                [sys.executable, str(SHARED_DIR / "contact_sheet.py"), "diff", str(frames[0]), str(blank)],
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertTrue(json.loads(r_cli.stdout)["changed"])


if __name__ == "__main__":
    unittest.main()
