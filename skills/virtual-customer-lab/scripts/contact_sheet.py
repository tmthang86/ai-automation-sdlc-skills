#!/usr/bin/env python3
"""Zero-dependency PNG perceptual diff, area-averaged Contact Sheet compositor,
and animation/gesture filmstrip checker (Python 3.9+ stdlib; uses Pillow for
speed when available while matching exact stdlib compositing).

Hardening guarantees:
  - Validates PNG chunk boundaries, CRC32 checksums, required IHDR/IEND, and
    maximum pixel limits (fail-closed on truncated/corrupt screenshots).
  - Composites RGBA, Gray+Alpha, tRNS, and Pillow-decoded alpha consistently onto
    dark slate (18, 22, 30) so diffs are identical across environments.
  - Uses area-averaging downscaling (never discards thin lines/text like
    nearest-neighbor) and supports `dedup_mode="exact"` (byte/pixel-identical
    only — required for QA) vs `dedup_mode="visual"` (area-averaged + block-max
    banner-sensitive diff for Explorer flows).
"""

from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

DARK_SLATE_RGB: Tuple[int, int, int] = (18, 22, 30)
MAX_DECODED_PIXELS = 64_000_000  # ~8K x 8K safety cap against PNG bombs

_FONT_5X7: Dict[str, Tuple[str, ...]] = {
    "A": ("01110", "10001", "10001", "11111", "10001", "10001", "10001"),
    "B": ("11110", "10001", "10001", "11110", "10001", "10001", "11110"),
    "C": ("01110", "10001", "10000", "10000", "10000", "10001", "01110"),
    "D": ("11100", "10010", "10001", "10001", "10001", "10010", "11100"),
    "E": ("11111", "10000", "10000", "11110", "10000", "10000", "11111"),
    "F": ("11111", "10000", "10000", "11110", "10000", "10000", "10000"),
    "G": ("01110", "10001", "10000", "10111", "10001", "10001", "01110"),
    "H": ("10001", "10001", "10001", "11111", "10001", "10001", "10001"),
    "I": ("01110", "00100", "00100", "00100", "00100", "00100", "01110"),
    "J": ("00111", "00010", "00010", "00010", "10010", "10010", "01100"),
    "K": ("10001", "10010", "10100", "11000", "10100", "10010", "10001"),
    "L": ("10000", "10000", "10000", "10000", "10000", "10000", "11111"),
    "M": ("10001", "11011", "10101", "10101", "10001", "10001", "10001"),
    "N": ("10001", "11001", "10101", "10011", "10001", "10001", "10001"),
    "O": ("01110", "10001", "10001", "10001", "10001", "10001", "01110"),
    "P": ("11110", "10001", "10001", "11110", "10000", "10000", "10000"),
    "Q": ("01110", "10001", "10001", "10001", "10101", "10010", "01101"),
    "R": ("11110", "10001", "10001", "11110", "10100", "10010", "10001"),
    "S": ("01111", "10000", "10000", "01110", "00001", "00001", "11110"),
    "T": ("11111", "00100", "00100", "00100", "00100", "00100", "00100"),
    "U": ("10001", "10001", "10001", "10001", "10001", "10001", "01110"),
    "V": ("10001", "10001", "10001", "10001", "10001", "01010", "00100"),
    "W": ("10001", "10001", "10001", "10101", "10101", "11011", "10001"),
    "X": ("10001", "10001", "01010", "00100", "01010", "10001", "10001"),
    "Y": ("10001", "10001", "01010", "00100", "00100", "00100", "00100"),
    "Z": ("11111", "00001", "00010", "00100", "01000", "10000", "11111"),
    "0": ("01110", "10011", "10101", "10101", "11001", "10001", "01110"),
    "1": ("00100", "01100", "00100", "00100", "00100", "00100", "01110"),
    "2": ("01110", "10001", "00001", "00110", "01000", "10000", "11111"),
    "3": ("11110", "00001", "00001", "01110", "00001", "00001", "11110"),
    "4": ("00010", "00110", "01010", "10010", "11111", "00010", "00010"),
    "5": ("11111", "10000", "11110", "00001", "00001", "10001", "01110"),
    "6": ("01110", "10000", "11110", "10001", "10001", "10001", "01110"),
    "7": ("11111", "00001", "00010", "00100", "01000", "01000", "01000"),
    "8": ("01110", "10001", "10001", "01110", "10001", "10001", "01110"),
    "9": ("01110", "10001", "10001", "01111", "00001", "00001", "01110"),
    "-": ("00000", "00000", "00000", "11111", "00000", "00000", "00000"),
    "_": ("00000", "00000", "00000", "00000", "00000", "00000", "11111"),
    ".": ("00000", "00000", "00000", "00000", "00000", "01100", "01100"),
    ":": ("00000", "01100", "01100", "00000", "01100", "01100", "00000"),
    "/": ("00001", "00010", "00010", "00100", "01000", "01000", "10000"),
    "|": ("00100", "00100", "00100", "00100", "00100", "00100", "00100"),
    "(": ("00010", "00100", "01000", "01000", "01000", "00100", "00010"),
    ")": ("01000", "00100", "00010", "00010", "00010", "00100", "01000"),
    "[": ("01110", "01000", "01000", "01000", "01000", "01000", "01110"),
    "]": ("01110", "00010", "00010", "00010", "00010", "00010", "01110"),
    "#": ("01010", "11111", "01010", "01010", "11111", "01010", "00000"),
    "+": ("00000", "00100", "00100", "11111", "00100", "00100", "00000"),
    "?": ("01110", "10001", "00010", "00100", "00100", "00000", "00100"),
    "%": ("11001", "11010", "00010", "00100", "01000", "01011", "10011"),
    " ": ("00000", "00000", "00000", "00000", "00000", "00000", "00000"),
}


def _paeth_predictor(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa = abs(p - a)
    pb = abs(p - b)
    pc = abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def _validate_png_chunks(raw: bytes, path: Path) -> Tuple[int, int, int, int, int, List[bytes], Optional[bytes]]:
    """Strictly validate PNG signature, chunk lengths, CRC32 checksums, IHDR, and IEND."""
    if len(raw) < 33 or raw[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError(f"Not a valid PNG file: {path}")

    pos = 8
    seen_ihdr = False
    seen_iend = False
    width = height = bit_depth = color_type = interlace = 0
    idat_parts: List[bytes] = []
    trns_data: Optional[bytes] = None

    while pos < len(raw):
        if pos + 12 > len(raw):
            raise ValueError(f"Truncated PNG chunk header in {path}")
        length, ctype = struct.unpack(">I4s", raw[pos : pos + 8])
        pos += 8
        if pos + length + 4 > len(raw):
            raise ValueError(f"Truncated PNG chunk body ({ctype!r}) in {path}")
        cdata = raw[pos : pos + length]
        (stored_crc,) = struct.unpack(">I", raw[pos + length : pos + length + 4])
        pos += length + 4

        calc_crc = zlib.crc32(ctype + cdata) & 0xFFFFFFFF
        if calc_crc != stored_crc:
            raise ValueError(f"PNG CRC mismatch in chunk {ctype!r} of {path}")

        if ctype == b"IHDR":
            if seen_ihdr or length != 13:
                raise ValueError(f"Invalid IHDR chunk in {path}")
            width, height, bit_depth, color_type, comp, filt, interlace = struct.unpack(">IIBBBBB", cdata)
            if comp != 0 or filt != 0 or width <= 0 or height <= 0:
                raise ValueError(f"Unsupported IHDR parameters in {path}")
            if width * height > MAX_DECODED_PIXELS:
                raise ValueError(f"PNG exceeds maximum pixel limit ({width}x{height}) in {path}")
            seen_ihdr = True
        elif ctype == b"tRNS":
            trns_data = cdata
        elif ctype == b"IDAT":
            if not seen_ihdr:
                raise ValueError(f"IDAT before IHDR in {path}")
            idat_parts.append(cdata)
        elif ctype == b"IEND":
            if length != 0:
                raise ValueError(f"Invalid IEND length in {path}")
            seen_iend = True
            break

    if not seen_ihdr or not seen_iend or not idat_parts:
        raise ValueError(f"Incomplete PNG (missing IHDR/IDAT/IEND) in {path}")

    return width, height, bit_depth, color_type, interlace, idat_parts, trns_data


def _try_pillow_decode(path: Path) -> Optional[Tuple[int, int, bytes]]:
    """Fast decode via Pillow when available, matching exact DARK_SLATE_RGB alpha compositing."""
    try:
        from PIL import Image  # type: ignore

        with Image.open(path) as img:
            if img.width * img.height > MAX_DECODED_PIXELS:
                raise ValueError(f"PNG exceeds maximum pixel limit ({img.width}x{img.height}) in {path}")
            rgba = img.convert("RGBA")
            bg = Image.new("RGBA", rgba.size, (*DARK_SLATE_RGB, 255))
            composited = Image.alpha_composite(bg, rgba).convert("RGB")
            return composited.width, composited.height, composited.tobytes()
    except ImportError:
        return None


def _decode_via_sips_bmp(path: Path) -> Tuple[int, int, bytes]:
    if shutil.which("sips") is None:
        raise ValueError(
            f"Unsupported PNG format on this host (need 8-bit non-interlaced RGB/RGBA/Gray PNG, Pillow, or macOS sips): {path}"
        )
    fd, tmp_bmp = tempfile.mkstemp(prefix="sdlc-sheet-", suffix=".bmp")
    os.close(fd)
    try:
        res = subprocess.run(
            ["sips", "-s", "format", "bmp", str(path), "--out", tmp_bmp],
            capture_output=True,
            text=True,
            timeout=15,
        )
        if res.returncode != 0:
            raise ValueError(f"sips decode failed for {path}: {res.stderr.strip()}")
        data = Path(tmp_bmp).read_bytes()
        data_off = struct.unpack_from("<I", data, 10)[0]
        w, h_raw = struct.unpack_from("<ii", data, 18)
        bpp = struct.unpack_from("<H", data, 28)[0]
        top_down = h_raw < 0
        h = abs(h_raw)
        if w <= 0 or h <= 0 or w * h > MAX_DECODED_PIXELS:
            raise ValueError(f"Invalid BMP dimensions from sips for {path}")
        ch = bpp // 8
        stride = ((w * ch + 3) // 4) * 4
        out = bytearray(w * h * 3)
        for y in range(h):
            src_y = y if top_down else (h - 1 - y)
            row_start = data_off + src_y * stride
            dst_start = y * w * 3
            for x in range(w):
                si = row_start + x * ch
                di = dst_start + x * 3
                out[di] = data[si + 2]
                out[di + 1] = data[si + 1]
                out[di + 2] = data[si]
        return w, h, bytes(out)
    finally:
        Path(tmp_bmp).unlink(missing_ok=True)


def decode_png_rgb(path: Path, *, allow_pillow: bool = True) -> Tuple[int, int, bytes]:
    """Strictly validate and decode a PNG file into (width, height, packed_rgb_bytes)."""
    raw = path.read_bytes()
    width, height, bit_depth, color_type, interlace, idat_parts, trns_data = _validate_png_chunks(raw, path)

    # Use Pillow fast-path for speed (especially Retina images) after strict PNG chunk validation.
    if allow_pillow:
        pil_res = _try_pillow_decode(path)
        if pil_res is not None:
            return pil_res

    if bit_depth != 8 or interlace != 0 or color_type not in (0, 2, 4, 6):
        return _decode_via_sips_bmp(path)

    bpp = {0: 1, 2: 3, 4: 2, 6: 4}[color_type]
    stride = width * bpp
    expected = height * (1 + stride)
    decomp = zlib.decompressobj()
    decompressed = decomp.decompress(b"".join(idat_parts), expected + 1)
    if decomp.unconsumed_tail:
        raise ValueError(f"PNG decompressed data exceeds expected size ({expected} bytes) in {path}")
    tail = decomp.flush()
    if tail:
        decompressed += tail
    if not decomp.eof:
        raise ValueError(f"Truncated/incomplete zlib stream in {path}")
    if len(decompressed) != expected:
        raise ValueError(f"PNG image data length {len(decompressed)} != expected {expected} in {path}")

    trns_gray: Optional[int] = None
    trns_rgb: Optional[Tuple[int, int, int]] = None
    if trns_data is not None:
        if color_type == 0 and len(trns_data) >= 2:
            trns_gray = struct.unpack(">H", trns_data[:2])[0] & 0xFF
        elif color_type == 2 and len(trns_data) >= 6:
            r16, g16, b16 = struct.unpack(">HHH", trns_data[:6])
            trns_rgb = (r16 & 0xFF, g16 & 0xFF, b16 & 0xFF)

    bg_r, bg_g, bg_b = DARK_SLATE_RGB
    prev_row = bytearray(stride)
    rgb = bytearray(width * height * 3)
    in_off = 0
    out_off = 0

    for _y in range(height):
        ftype = decompressed[in_off]
        in_off += 1
        row = bytearray(decompressed[in_off : in_off + stride])
        in_off += stride

        if ftype == 1:
            for i in range(bpp, stride):
                row[i] = (row[i] + row[i - bpp]) & 0xFF
        elif ftype == 2:
            for i in range(stride):
                row[i] = (row[i] + prev_row[i]) & 0xFF
        elif ftype == 3:
            for i in range(stride):
                left = row[i - bpp] if i >= bpp else 0
                row[i] = (row[i] + ((left + prev_row[i]) >> 1)) & 0xFF
        elif ftype == 4:
            for i in range(stride):
                left = row[i - bpp] if i >= bpp else 0
                up = prev_row[i]
                up_left = prev_row[i - bpp] if i >= bpp else 0
                row[i] = (row[i] + _paeth_predictor(left, up, up_left)) & 0xFF
        elif ftype != 0:
            raise ValueError(f"Unsupported PNG filter type {ftype} in {path}")

        if color_type == 2:
            if trns_rgb is None:
                rgb[out_off : out_off + stride] = row
                out_off += stride
            else:
                tr, tg, tb = trns_rgb
                for x in range(0, stride, 3):
                    r, g, b = row[x], row[x + 1], row[x + 2]
                    if r == tr and g == tg and b == tb:
                        rgb[out_off], rgb[out_off + 1], rgb[out_off + 2] = bg_r, bg_g, bg_b
                    else:
                        rgb[out_off], rgb[out_off + 1], rgb[out_off + 2] = r, g, b
                    out_off += 3
        elif color_type == 6:
            for x in range(0, stride, 4):
                a = row[x + 3]
                if a == 255:
                    rgb[out_off], rgb[out_off + 1], rgb[out_off + 2] = row[x], row[x + 1], row[x + 2]
                else:
                    inv = 255 - a
                    rgb[out_off] = (row[x] * a + bg_r * inv) // 255
                    rgb[out_off + 1] = (row[x + 1] * a + bg_g * inv) // 255
                    rgb[out_off + 2] = (row[x + 2] * a + bg_b * inv) // 255
                out_off += 3
        elif color_type == 0:
            for x in range(stride):
                v = row[x]
                if trns_gray is not None and v == trns_gray:
                    rgb[out_off], rgb[out_off + 1], rgb[out_off + 2] = bg_r, bg_g, bg_b
                else:
                    rgb[out_off] = rgb[out_off + 1] = rgb[out_off + 2] = v
                out_off += 3
        else:  # color_type == 4 (Grayscale + Alpha)
            for x in range(0, stride, 2):
                v, a = row[x], row[x + 1]
                inv = 255 - a
                rgb[out_off] = (v * a + bg_r * inv) // 255
                rgb[out_off + 1] = (v * a + bg_g * inv) // 255
                rgb[out_off + 2] = (v * a + bg_b * inv) // 255
                out_off += 3

        prev_row = row

    return width, height, bytes(rgb)


def encode_png_rgb(width: int, height: int, rgb: bytes) -> bytes:
    """Encode packed 24-bit RGB bytes into a standard PNG."""
    if width <= 0 or height <= 0:
        raise ValueError("PNG width and height must be positive")
    stride = width * 3
    if len(rgb) != height * stride:
        raise ValueError("RGB buffer size mismatch")

    def _chunk(ctype: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(ctype + payload) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + ctype + payload + struct.pack(">I", crc)

    raw_rows = bytearray(height * (1 + stride))
    for y in range(height):
        dst = y * (1 + stride)
        src = y * stride
        raw_rows[dst] = 0
        raw_rows[dst + 1 : dst + 1 + stride] = rgb[src : src + stride]

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    idat = zlib.compress(bytes(raw_rows), level=6)
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def resize_rgb_area(width: int, height: int, rgb: bytes, new_w: int, new_h: int) -> bytes:
    """Area-averaging downscaler (preserves thin banners/text instead of dropping columns)."""
    if new_w <= 0 or new_h <= 0:
        raise ValueError("Target dimensions must be positive")
    if width == new_w and height == new_h:
        return rgb

    # Fast C path when Pillow is installed (BOX/LANCZOS area resampling).
    try:
        from PIL import Image  # type: ignore

        img = Image.frombytes("RGB", (width, height), rgb)
        resample = getattr(Image, "Resampling", Image).BOX if new_w < width and new_h < height else getattr(Image, "Resampling", Image).BILINEAR
        return img.resize((new_w, new_h), resample=resample).tobytes()
    except ImportError:
        pass

    out = bytearray(new_w * new_h * 3)
    x_ranges = [
        (int((x * width) // new_w), max(int((x * width) // new_w) + 1, int(((x + 1) * width) // new_w)))
        for x in range(new_w)
    ]
    y_ranges = [
        (int((y * height) // new_h), max(int((y * height) // new_h) + 1, int(((y + 1) * height) // new_h)))
        for y in range(new_h)
    ]
    row_stride = width * 3
    for dy, (y0, y1) in enumerate(y_ranges):
        y1 = min(height, y1)
        dst_row = dy * new_w * 3
        for dx, (x0, x1) in enumerate(x_ranges):
            x1 = min(width, x1)
            sr = sg = sb = cnt = 0
            for sy in range(y0, y1):
                base = sy * row_stride
                for sx in range(x0, x1):
                    si = base + sx * 3
                    sr += rgb[si]
                    sg += rgb[si + 1]
                    sb += rgb[si + 2]
                    cnt += 1
            di = dst_row + dx * 3
            out[di] = sr // cnt
            out[di + 1] = sg // cnt
            out[di + 2] = sb // cnt
    return bytes(out)


def compute_exact_equal(a: Tuple[int, int, bytes], b: Tuple[int, int, bytes]) -> bool:
    return a[0] == b[0] and a[1] == b[1] and a[2] == b[2]


def compute_rgb_diff_metrics(
    a: Tuple[int, int, bytes],
    b: Tuple[int, int, bytes],
    *,
    thumb_w: int = 96,
    thumb_h: int = 60,
    channel_threshold: int = 12,
    row_strip_threshold: int = 10,
) -> Dict[str, Any]:
    """Compute area-averaged diff percentage PLUS peak horizontal-strip diff so
    thin full-width banners (e.g., 20px error bar on 1440x900) are NEVER missed."""
    if compute_exact_equal(a, b):
        return {"exact_equal": True, "diff_pct": 0.0, "max_row_diff_pct": 0.0}

    wa, ha, rgba = a
    wb, hb, rgbb = b
    ta = resize_rgb_area(wa, ha, rgba, thumb_w, thumb_h)
    tb = resize_rgb_area(wb, hb, rgbb, thumb_w, thumb_h)
    total_px = thumb_w * thumb_h
    changed = 0
    max_row_pct = 0.0

    for y in range(thumb_h):
        row_changed = 0
        row_off = y * thumb_w * 3
        for x in range(thumb_w):
            i = row_off + x * 3
            dr = abs(ta[i] - tb[i])
            dg = abs(ta[i + 1] - tb[i + 1])
            db = abs(ta[i + 2] - tb[i + 2])
            if dr > channel_threshold or dg > channel_threshold or db > channel_threshold:
                changed += 1
            if dr > row_strip_threshold or dg > row_strip_threshold or db > row_strip_threshold:
                row_changed += 1
        row_pct = (row_changed * 100.0) / thumb_w
        if row_pct > max_row_pct:
            max_row_pct = row_pct

    return {
        "exact_equal": False,
        "diff_pct": round((changed * 100.0) / total_px, 2),
        "max_row_diff_pct": round(max_row_pct, 2),
    }


def compute_png_diff_pct(
    png_a: Path,
    png_b: Path,
    *,
    thumb_w: int = 96,
    thumb_h: int = 60,
    channel_threshold: int = 12,
) -> float:
    return float(
        compute_rgb_diff_metrics(
            decode_png_rgb(png_a),
            decode_png_rgb(png_b),
            thumb_w=thumb_w,
            thumb_h=thumb_h,
            channel_threshold=channel_threshold,
        )["diff_pct"]
    )


def compute_luma_std(width: int, height: int, rgb: bytes, *, thumb_w: int = 64, thumb_h: int = 40) -> float:
    thumb = resize_rgb_area(width, height, rgb, thumb_w, thumb_h)
    total_px = thumb_w * thumb_h
    lumas = [0.299 * thumb[i] + 0.587 * thumb[i + 1] + 0.114 * thumb[i + 2] for i in range(0, total_px * 3, 3)]
    mean = sum(lumas) / total_px
    var = sum((v - mean) ** 2 for v in lumas) / total_px
    return round(math.sqrt(var), 2)


def _draw_text(
    canvas: bytearray,
    cw: int,
    ch: int,
    x0: int,
    y0: int,
    text: str,
    *,
    color: Tuple[int, int, int] = (235, 241, 250),
    scale: int = 2,
) -> None:
    cx = x0
    r, g, b = color
    for ch_char in text.upper():
        glyph = _FONT_5X7.get(ch_char, _FONT_5X7[" "])
        for gy, row_bits in enumerate(glyph):
            for gx, bit in enumerate(row_bits):
                if bit != "1":
                    continue
                for dy in range(scale):
                    py = y0 + gy * scale + dy
                    if py < 0 or py >= ch:
                        continue
                    row_off = py * cw * 3
                    for dx in range(scale):
                        px = cx + gx * scale + dx
                        if 0 <= px < cw:
                            off = row_off + px * 3
                            canvas[off] = r
                            canvas[off + 1] = g
                            canvas[off + 2] = b
        cx += 6 * scale


def compose_contact_sheet(
    tiles: List[Tuple[str, Path]],
    out_path: Path,
    *,
    cols: int = 4,
    tile_max_width: int = 480,
    banner_title: str = "",
    dedup_threshold_pct: float = 0.0,
    dedup_mode: str = "visual",
    row_banner_guard_pct: float = 20.0,
) -> Dict[str, Any]:
    """Compose labeled PNG tiles into a single area-averaged contact sheet.

    `dedup_mode`:
      - `"exact"` (recommended for QA): skip ONLY pixel-identical consecutive frames.
      - `"visual"` (Explorer flows): skip consecutive frames only when BOTH
        `diff_pct < dedup_threshold_pct` AND `max_row_diff_pct < row_banner_guard_pct`
        (protects thin full-width alert/error banners from ever being dropped!).
    """
    if not tiles:
        raise ValueError("compose_contact_sheet requires at least one tile")
    if cols < 1:
        raise ValueError("cols must be >= 1")
    if tile_max_width < 16:
        raise ValueError("tile_max_width must be >= 16")
    if dedup_mode not in ("exact", "visual", "none"):
        raise ValueError("dedup_mode must be one of: exact, visual, none")

    included_meta: List[Dict[str, Any]] = []
    skipped_meta: List[Dict[str, Any]] = []
    decoded: List[Tuple[str, int, int, bytes]] = []
    last_kept_raw: Optional[Tuple[int, int, bytes]] = None

    for idx, (label, path) in enumerate(tiles):
        raw_img = decode_png_rgb(path)
        metrics: Optional[Dict[str, Any]] = None
        if last_kept_raw is not None and dedup_mode != "none":
            metrics = compute_rgb_diff_metrics(last_kept_raw, raw_img)
            should_skip = False
            if dedup_mode == "exact":
                should_skip = bool(metrics["exact_equal"])
            elif dedup_mode == "visual" and dedup_threshold_pct > 0.0:
                should_skip = (
                    metrics["diff_pct"] < dedup_threshold_pct
                    and metrics["max_row_diff_pct"] < row_banner_guard_pct
                )
            if should_skip:
                skipped_meta.append(
                    {
                        "index": idx,
                        "label": label,
                        "path": str(path),
                        "diff_pct": metrics["diff_pct"],
                        "max_row_diff_pct": metrics["max_row_diff_pct"],
                        "exact_equal": metrics["exact_equal"],
                    }
                )
                continue

        last_kept_raw = raw_img
        w, h, rgb = raw_img
        if w > tile_max_width:
            nw = tile_max_width
            nh = max(1, round(h * (nw / w)))
            rgb = resize_rgb_area(w, h, rgb, nw, nh)
            w, h = nw, nh

        tile_id = f"T{len(decoded) + 1:02d}"
        display_label = f"{tile_id} {label}"
        decoded.append((display_label, w, h, rgb))
        included_meta.append(
            {
                "tile_id": tile_id,
                "index": idx,
                "label": label,
                "path": str(path),
                "diff_pct": metrics["diff_pct"] if metrics else None,
                "max_row_diff_pct": metrics["max_row_diff_pct"] if metrics else None,
            }
        )

    cell_w = max(w for _, w, _, _ in decoded)
    cell_h = max(h for _, _, h, _ in decoded)
    header_h = 26
    pad = 10
    top_banner_h = 34 if banner_title else 0
    actual_cols = min(cols, len(decoded))
    rows = (len(decoded) + actual_cols - 1) // actual_cols

    cw = pad + actual_cols * (cell_w + pad)
    ch = top_banner_h + pad + rows * (header_h + cell_h + pad)
    canvas = bytearray(cw * ch * 3)

    for i in range(0, len(canvas), 3):
        canvas[i], canvas[i + 1], canvas[i + 2] = 15, 20, 29

    if banner_title:
        _draw_text(canvas, cw, ch, pad, 10, banner_title[: max(8, (cw - 2 * pad) // 12)], color=(130, 190, 255), scale=2)

    max_label_chars = max(8, (cell_w - 12) // 12)
    for idx, (display_label, tw, th, trgb) in enumerate(decoded):
        r_idx = idx // actual_cols
        c_idx = idx % actual_cols
        bx = pad + c_idx * (cell_w + pad)
        by = top_banner_h + pad + r_idx * (header_h + cell_h + pad)

        for y in range(by, min(ch, by + header_h)):
            row_off = y * cw * 3
            for x in range(bx, min(cw, bx + cell_w)):
                off = row_off + x * 3
                canvas[off], canvas[off + 1], canvas[off + 2] = 28, 37, 54

        _draw_text(canvas, cw, ch, bx + 6, by + 6, display_label[:max_label_chars], scale=2)

        tx0 = bx + (cell_w - tw) // 2
        ty0 = by + header_h + (cell_h - th) // 2
        row_bytes = tw * 3
        for y in range(th):
            dst = ((ty0 + y) * cw + tx0) * 3
            src = y * row_bytes
            canvas[dst : dst + row_bytes] = trgb[src : src + row_bytes]

    _atomic_write_bytes(out_path, encode_png_rgb(cw, ch, bytes(canvas)))

    return {
        "out_path": str(out_path),
        "width": cw,
        "height": ch,
        "cols": actual_cols,
        "rows": rows,
        "dedup_mode": dedup_mode,
        "input_count": len(tiles),
        "included_count": len(decoded),
        "skipped_count": len(skipped_meta),
        "included": included_meta,
        "skipped_unchanged": skipped_meta,
    }


def check_filmstrip(
    frames: List[Path],
    *,
    out_path: Optional[Path] = None,
    blank_std_threshold: float = 3.0,
    jump_pct_threshold: float = 65.0,
    expect_change: bool = False,
    min_end_diff_pct: float = 0.5,
    always_compose: bool = False,
    tile_max_width: int = 320,
    title: str = "FILMSTRIP",
) -> Dict[str, Any]:
    if len(frames) < 2:
        raise ValueError("check_filmstrip requires at least 2 frames")

    decoded = [decode_png_rgb(p) for p in frames]
    anomalies: List[Dict[str, Any]] = []
    frame_stats: List[Dict[str, Any]] = []

    for idx, (w, h, rgb) in enumerate(decoded):
        luma_std = compute_luma_std(w, h, rgb)
        diff_prev = compute_rgb_diff_metrics(decoded[idx - 1], decoded[idx])["diff_pct"] if idx > 0 else 0.0
        frame_stats.append(
            {"index": idx, "path": str(frames[idx]), "luma_std": luma_std, "diff_prev_pct": diff_prev}
        )
        if luma_std < blank_std_threshold:
            anomalies.append(
                {
                    "kind": "blank_or_solid_frame",
                    "frame_index": idx,
                    "luma_std": luma_std,
                    "threshold": blank_std_threshold,
                }
            )
        if idx > 0 and diff_prev >= jump_pct_threshold:
            anomalies.append(
                {
                    "kind": "sudden_jump",
                    "frame_index": idx,
                    "diff_prev_pct": diff_prev,
                    "threshold": jump_pct_threshold,
                }
            )

    end_metrics = compute_rgb_diff_metrics(decoded[0], decoded[-1])
    end_diff_pct = float(end_metrics["diff_pct"])
    if expect_change and end_diff_pct < min_end_diff_pct and end_metrics["max_row_diff_pct"] < 20.0:
        anomalies.append(
            {
                "kind": "no_visible_change",
                "first_to_last_diff_pct": end_diff_pct,
                "threshold": min_end_diff_pct,
            }
        )

    flagged = bool(anomalies)
    composed_info: Optional[Dict[str, Any]] = None
    if out_path is not None and (flagged or always_compose):
        tiles = [(f"F{i:02d} D:{frame_stats[i]['diff_prev_pct']:.0f}%", p) for i, p in enumerate(frames)]
        composed_info = compose_contact_sheet(
            tiles,
            out_path,
            cols=min(len(frames), 6),
            tile_max_width=tile_max_width,
            banner_title=f"{title} ({'FLAGGED' if flagged else 'CLEAN'})",
            dedup_mode="none",
        )

    return {
        "flagged": flagged,
        "frame_count": len(frames),
        "first_to_last_diff_pct": end_diff_pct,
        "anomalies": anomalies,
        "frames": frame_stats,
        "strip": composed_info,
    }


def _parse_tile_spec(spec: str) -> Tuple[str, Path]:
    if "=" in spec:
        label, raw_path = spec.split("=", 1)
        return label.strip() or Path(raw_path).stem, Path(raw_path)
    p = Path(spec)
    return p.stem, p


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Zero-token PNG diff, contact sheet, and filmstrip tools")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_diff = sub.add_parser("diff", help="Compute area-averaged & banner-aware diff between two PNGs")
    p_diff.add_argument("img_a", type=Path)
    p_diff.add_argument("img_b", type=Path)
    p_diff.add_argument("--channel-threshold", type=int, default=12)
    p_diff.add_argument("--changed-threshold", type=float, default=1.0)
    p_diff.add_argument("--row-banner-guard", type=float, default=20.0)

    p_comp = sub.add_parser("compose", help="Compose area-averaged labeled contact sheet PNG")
    p_comp.add_argument("--out", required=True, type=Path)
    p_comp.add_argument("--cols", type=int, default=4)
    p_comp.add_argument("--tile-width", type=int, default=480)
    p_comp.add_argument("--title", default="")
    p_comp.add_argument("--dedup-mode", choices=["exact", "visual", "none"], default="visual")
    p_comp.add_argument("--dedup-pct", type=float, default=0.0)
    p_comp.add_argument("--manifest", type=Path)
    p_comp.add_argument("tiles", nargs="*")

    p_film = sub.add_parser("check-filmstrip", help="0-token animation/gesture filmstrip checker")
    p_film.add_argument("--out", type=Path)
    p_film.add_argument("--blank-std", type=float, default=3.0)
    p_film.add_argument("--jump-pct", type=float, default=65.0)
    p_film.add_argument("--expect-change", action="store_true")
    p_film.add_argument("--min-end-diff", type=float, default=0.5)
    p_film.add_argument("--always-compose", action="store_true")
    p_film.add_argument("--tile-width", type=int, default=320)
    p_film.add_argument("--title", default="FILMSTRIP")
    p_film.add_argument("frames", nargs="+", type=Path)

    args = parser.parse_args(argv)

    if args.cmd == "diff":
        m = compute_rgb_diff_metrics(
            decode_png_rgb(args.img_a),
            decode_png_rgb(args.img_b),
            channel_threshold=args.channel_threshold,
        )
        m["changed"] = (not m["exact_equal"]) and (
            m["diff_pct"] >= args.changed_threshold or m["max_row_diff_pct"] >= args.row_banner_guard
        )
        print(json.dumps(m, indent=2))
        return 0

    if args.cmd == "compose":
        tile_list: List[Tuple[str, Path]] = []
        if args.manifest:
            raw = json.loads(args.manifest.read_text(encoding="utf-8"))
            for item in raw:
                tile_list.append((str(item.get("label") or Path(item["path"]).stem), Path(item["path"])))
        for spec in args.tiles:
            tile_list.append(_parse_tile_spec(spec))
        if not tile_list:
            parser.error("Provide at least one tile via positional args or --manifest")
        report = compose_contact_sheet(
            tile_list,
            args.out,
            cols=args.cols,
            tile_max_width=args.tile_width,
            banner_title=args.title,
            dedup_threshold_pct=args.dedup_pct,
            dedup_mode=args.dedup_mode,
        )
        print(json.dumps(report, indent=2))
        return 0

    if args.cmd == "check-filmstrip":
        report = check_filmstrip(
            args.frames,
            out_path=args.out,
            blank_std_threshold=args.blank_std,
            jump_pct_threshold=args.jump_pct,
            expect_change=args.expect_change,
            min_end_diff_pct=args.min_end_diff,
            always_compose=args.always_compose,
            tile_max_width=args.tile_width,
            title=args.title,
        )
        print(json.dumps(report, indent=2))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
