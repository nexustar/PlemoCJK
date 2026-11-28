#!/usr/bin/env python3
"""Build PlemoCJK Emoji, a colour emoji font sized to the PlemoCJK cell.

Meant to be listed after PlemoCJK as a fallback font:

    font-family: "PlemoCJK", "PlemoCJK Emoji", monospace;

Every emoji gets the PlemoCJK full width (2 x HALF_WIDTH_12 = 1056), so text
stays on the half-width grid in browsers and editors, where a system emoji
font would use its own advance (Noto: 1.245 em).

Source is Noto Color Emoji from google/fonts (COLRv1 + SVG), pinned in
sources.lock under "emoji_source". Nothing is redrawn. One affine transform is
applied to all emoji:

  - Noto draws every emoji in one design square (its hhea ascent..descent,
    1200 units at UPM 1024, centred in the advance).
  - The square is scaled to EMOJI_SQUARE units and centred on the cell
    (x = full width / 2) and on the CJK em box (y = (EM_ASCENT - EM_DESCENT) / 2).
  - COLR: each root paint is wrapped in a PaintTransform. SVG: each glyph
    group gets an inner <g transform>. Clip boxes are transformed too.
  - glyf is left alone; the layer glyphs are only reached through COLR.
    Their hmtx must stay as is: FreeType places an outline by its lsb, so
    changing it moves each layer separately.
  - cmap format 14 gets VS15 (U+FE0E) entries next to the VS16 ones, so
    text-presentation sequences stay in this font too.

Usage:
    python3 emoji/build_emoji.py                     # fetch (if needed) + build
    python3 emoji/build_emoji.py --update-lock SHA   # pin another google/fonts commit
"""

from __future__ import annotations

import argparse
import configparser
import hashlib
import json
import math
import re
import sys
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree as ET

from fontTools.ttLib import TTFont
from fontTools.ttLib.tables import otTables as ot

ROOT = Path(__file__).resolve().parent.parent
LOCK_PATH = ROOT / "sources.lock"
LOCK_KEY = "emoji_source"
SOURCE_URL = "https://raw.githubusercontent.com/google/fonts/{commit}/ofl/notocoloremoji/NotoColorEmoji-Regular.ttf"

UPM = 1000
SVG_NS = "http://www.w3.org/2000/svg"
XLINK_NS = "http://www.w3.org/1999/xlink"
GLYPH_GROUP = re.compile(r"glyph\d+")
# name IDs replaced or dropped; the rest (copyright, trademark, designer,
# licence) is kept from Noto as the OFL requires
DROPPED_NAME_IDS = (16, 17, 21, 22, 25)


@dataclass(frozen=True)
class Settings:
    version: str          # "v18.0.0"
    family: str
    source: Path
    output: Path
    square: float
    sentinels: tuple[int, ...]
    advance: int
    center_x: float
    center_y: float
    typo_ascent: int
    typo_descent: int
    win_ascent: int
    win_descent: int
    vendor: str

    @property
    def version_numbers(self) -> tuple[int, int, int]:
        m = re.fullmatch(r"v(\d+)\.(\d+)\.(\d+)", self.version)
        if not m:
            raise SystemExit(f"EMOJI_VERSION must look like v18.0.0, got {self.version!r}")
        return int(m[1]), int(m[2]), int(m[3])

    @property
    def font_revision(self) -> str:
        """v18.0.0 -> "18.000", v18.1.2 -> "18.102" (head.fontRevision / name ID 5)."""
        major, minor, rev = self.version_numbers
        if minor > 9 or rev > 99:
            raise SystemExit(f"EMOJI_VERSION {self.version} does not fit in N.mrr")
        return f"{major}.{minor}{rev:02d}"


def load_settings() -> Settings:
    ini = configparser.ConfigParser()
    ini.read(ROOT / "build.ini", encoding="utf-8")
    d, e = ini["DEFAULT"], ini["emoji"]
    source_dir = ROOT / d.get("SOURCE_FONTS_DIR", "source")
    build_dir = ROOT / d.get("BUILD_FONTS_DIR", "build")
    family = e.get("EMOJI_FONT_NAME")
    advance = 2 * d.getint("HALF_WIDTH_12")
    return Settings(
        version=e.get("EMOJI_VERSION"),
        family=family,
        source=source_dir / e.get("EMOJI_SOURCE_FONT"),
        output=build_dir / "emoji" / f"{family.replace(' ', '')}-Regular.ttf",
        square=e.getfloat("EMOJI_SQUARE"),
        sentinels=tuple(
            int(x, 0) for x in e.get("EMOJI_SENTINELS", "").split(",") if x.strip()
        ),
        advance=advance,
        center_x=advance / 2,
        center_y=(d.getint("EM_ASCENT") - d.getint("EM_DESCENT")) / 2,
        typo_ascent=d.getint("TYPO_ASCENT"),
        typo_descent=d.getint("TYPO_DESCENT"),
        win_ascent=d.getint("WIN_ASCENT"),
        win_descent=d.getint("WIN_DESCENT"),
        vendor=d.get("VENDER_NAME"),
    )


@dataclass(frozen=True)
class Transform:
    scale: float
    dx: float
    dy: float

    def point(self, x: float, y: float) -> tuple[float, float]:
        return x * self.scale + self.dx, y * self.scale + self.dy


def source_square(font: TTFont) -> tuple[float, float, float]:
    """Noto's design square: (edge, centre x, centre y) in source units."""
    hhea = font["hhea"]
    edge = hhea.ascent - hhea.descent
    advances = {font["hmtx"][g][0] for g in font.getBestCmap().values()} - {0}
    if len(advances) != 1:
        raise SystemExit(f"expected one emoji advance in the source, got {sorted(advances)}")
    (advance,) = advances
    return edge, advance / 2, (hhea.ascent + hhea.descent) / 2


def make_transform(font: TTFont, s: Settings) -> Transform:
    edge, cx, cy = source_square(font)
    # The source is UPM 1024 and the output UPM 1000; the transform maps
    # source units straight to output units, so only head.unitsPerEm changes.
    scale = s.square / edge
    return Transform(scale, s.center_x - cx * scale, s.center_y - cy * scale)


# --------------------------------------------------------------------------
# source fetching


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1 << 16):
            digest.update(chunk)
    return digest.hexdigest()


def download(url: str, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    request = urllib.request.Request(url, headers={"User-Agent": "PlemoCJK-fetch"})
    with urllib.request.urlopen(request, timeout=300) as response, tmp.open("wb") as out:
        while chunk := response.read(1 << 16):
            out.write(chunk)
    tmp.replace(dest)


def read_lock() -> dict:
    return json.loads(LOCK_PATH.read_text(encoding="utf-8"))


def write_lock_entry(entry: dict) -> None:
    lock = read_lock()
    lock[LOCK_KEY] = entry
    LOCK_PATH.write_text(json.dumps(lock, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def fetch_source(s: Settings) -> None:
    entry = read_lock().get(LOCK_KEY)
    if not entry:
        raise SystemExit(f"sources.lock has no {LOCK_KEY}; run with --update-lock COMMIT")
    if not s.source.is_file():
        print(f"download {entry['url']}")
        download(entry["url"], s.source)
    digest = sha256_of(s.source)
    if digest != entry["sha256"]:
        raise SystemExit(
            f"{s.source}: sha256 mismatch\n  expected {entry['sha256']}\n  actual   {digest}"
        )


def update_lock(s: Settings, commit: str) -> None:
    url = SOURCE_URL.format(commit=commit)
    print(f"download {url}")
    download(url, s.source)
    write_lock_entry(
        {
            "repo": "google/fonts",
            "commit": commit,
            "url": url,
            "sha256": sha256_of(s.source),
            "path": s.source.relative_to(ROOT).as_posix(),
        }
    )
    print(f"pinned {LOCK_KEY} to google/fonts@{commit[:12]}")


# --------------------------------------------------------------------------
# font transformation


def transform_colr(font: TTFont, t: Transform) -> None:
    colr = font["COLR"].table
    if getattr(colr, "BaseGlyphRecordCount", 0):
        raise SystemExit("COLRv0 records are not handled")
    for rec in colr.BaseGlyphList.BaseGlyphPaintRecord:
        affine = ot.Affine2x3()
        affine.xx, affine.yx, affine.xy, affine.yy = t.scale, 0, 0, t.scale
        affine.dx, affine.dy = t.dx, t.dy
        paint = ot.Paint()
        paint.Format = ot.PaintFormat.PaintTransform
        paint.Transform, paint.Paint = affine, rec.Paint
        rec.Paint = paint
    if colr.ClipList:
        clips = {}
        for glyph, box in colr.ClipList.clips.items():
            x0, y0 = t.point(box.xMin, box.yMin)
            x1, y1 = t.point(box.xMax, box.yMax)
            clip = ot.ClipBox()
            clip.Format = 1
            clip.xMin, clip.yMin = math.floor(x0), math.floor(y0)
            clip.xMax, clip.yMax = math.ceil(x1), math.ceil(y1)
            clips[glyph] = clip
        colr.ClipList.clips = clips


def svg_transform_attr(t: Transform) -> str:
    # SVG y points down: y_svg' = s * y_svg - dy
    return f"translate({t.dx:.4f},{-t.dy:.4f}) scale({t.scale:.6f})"


def transform_svg(font: TTFont, t: Transform) -> None:
    ET.register_namespace("", SVG_NS)
    ET.register_namespace("xlink", XLINK_NS)
    attr = svg_transform_attr(t)
    for doc in font["SVG "].docList:
        if doc.compressed:
            raise SystemExit("compressed SVG documents are not handled")
        root = ET.fromstring(doc.data)
        for group in root.iter(f"{{{SVG_NS}}}g"):
            if GLYPH_GROUP.fullmatch(group.get("id") or ""):
                inner = ET.Element(f"{{{SVG_NS}}}g", {"transform": attr})
                inner.extend(list(group))
                group[:] = [inner]
        doc.data = ET.tostring(root, encoding="unicode")


def add_text_selector(font: TTFont) -> None:
    """Accept VS15 (U+FE0E) wherever the source accepts VS16.

    There is no text-style glyph to offer, so the sequence maps to the same
    colour glyph. Without the entry, browsers skip this font for "X U+FE0E"
    and take a system font with another width.
    """
    for table in font["cmap"].tables:
        if table.format == 14:
            table.uvsDict[0xFE0E] = [(base, None) for base, _ in table.uvsDict[0xFE0F]]


def emoji_glyphs(font: TTFont) -> set[str]:
    """Glyphs whose advance becomes the full width: COLR base glyphs + cmap."""
    bases = {r.BaseGlyph for r in font["COLR"].table.BaseGlyphList.BaseGlyphPaintRecord}
    return bases | set(font.getBestCmap().values())


def set_metrics(font: TTFont, s: Settings) -> None:
    glyf = font["glyf"]
    metrics = font["hmtx"].metrics
    for name in emoji_glyphs(font):
        advance, _ = metrics[name]
        if advance:  # ZWJ, VS16, tags etc. stay zero-width
            glyph = glyf[name]
            metrics[name] = (s.advance, glyph.xMin if glyph.numberOfContours else 0)

    font["head"].unitsPerEm = UPM
    font["head"].fontRevision = float(s.font_revision)
    hhea, os2 = font["hhea"], font["OS/2"]
    hhea.ascent, hhea.descent, hhea.lineGap = s.typo_ascent, -s.typo_descent, 0
    os2.sTypoAscender, os2.sTypoDescender, os2.sTypoLineGap = (
        s.typo_ascent,
        -s.typo_descent,
        0,
    )
    os2.usWinAscent, os2.usWinDescent = s.win_ascent, s.win_descent
    os2.fsSelection |= 1 << 7  # USE_TYPO_METRICS
    os2.xAvgCharWidth = s.advance
    os2.achVendID = s.vendor.ljust(4)[:4]
    # PlemoCJK has no vertical metrics either
    for tag in ("vhea", "vmtx", "DSIG"):
        if tag in font:
            del font[tag]


def source_version(font: TTFont) -> str:
    """'Version 2.055;GOOG;noto-emoji:20260909:d95d1b76...' -> 'Noto Color Emoji 2.055 (noto-emoji d95d1b7)'"""
    raw = font["name"].getDebugName(5) or ""
    m = re.match(r"Version (\d+\.\d+)", raw)
    commit = re.search(r"noto-emoji:\d+:([0-9a-f]{7})", raw)
    text = f"Noto Color Emoji {m[1] if m else '?'}"
    return text + (f" (noto-emoji {commit[1]})" if commit else "")


def set_names(font: TTFont, s: Settings, t: Transform, based_on: str) -> None:
    name = font["name"]
    postscript = s.family.replace(" ", "") + "-Regular"
    version = f"Version {s.font_revision}; {based_on}; square {s.square:g}"
    description = (
        f"Colour emoji for {s.family.removesuffix(' Emoji')}: {based_on}, "
        f"scaled by {t.scale:.4f} to the {s.advance}-unit full width."
    )
    name.names = [n for n in name.names if n.nameID not in DROPPED_NAME_IDS]
    for name_id, value in (
        (1, s.family),
        (2, "Regular"),
        (3, f"{s.font_revision};{s.vendor};{postscript}"),
        (4, s.family),
        (5, version),
        (6, postscript),
        (10, description),
    ):
        name.setName(value, name_id, 3, 1, 0x409)
    # Drop Mac / other-language records so no stale Noto family name is left
    name.names = [n for n in name.names if (n.platformID, n.langID) == (3, 0x409)]


def build(s: Settings) -> Path:
    font = TTFont(s.source)
    if font["head"].unitsPerEm != 1024:
        raise SystemExit(f"unexpected source UPM {font['head'].unitsPerEm}")
    t = make_transform(font, s)
    based_on = source_version(font)
    transform_colr(font, t)
    transform_svg(font, t)
    add_text_selector(font)
    set_metrics(font, s)
    set_names(font, s, t, based_on)
    s.output.parent.mkdir(parents=True, exist_ok=True)
    font.save(s.output)
    print(
        f"{s.output.relative_to(ROOT)}: {s.version}, {based_on}, square {s.square:g}, "
        f"scale {t.scale:.4f}, dx {t.dx:.1f}, dy {t.dy:.1f}"
    )
    return s.output


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--update-lock", metavar="COMMIT", help="pin a google/fonts commit")
    args = parser.parse_args()
    settings = load_settings()
    if args.update_lock:
        update_lock(settings, args.update_lock)
    fetch_source(settings)
    build(settings)
    return 0


if __name__ == "__main__":
    sys.exit(main())
