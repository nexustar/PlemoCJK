#!/usr/bin/env python3
"""Check a built PlemoCJK Emoji font against its Noto source.

Checks:
1. cmap, GSUB, CPAL, glyph order and glyf are unchanged; VS15 is accepted
   for the same characters as VS16
2. Emoji advances are the PlemoCJK full width (or 0); every other glyph keeps
   its source hmtx (a changed lsb moves COLR layers apart under FreeType)
3. Every COLR root paint is the expected PaintTransform over the source paint,
   and clip boxes are the transformed source ones
4. Every SVG glyph group is wrapped in the same transform
5. The scaled design square fits in the PlemoCJK line box
6. Vertical metrics, version and names
7. Sentinel codepoints of EMOJI_VERSION are mapped

Usage:
    python3 emoji/check_emoji.py [FONT]   # default: the build_emoji.py output
"""

from __future__ import annotations

import math
import re
import sys
from pathlib import Path
from xml.etree import ElementTree as ET

from fontTools.ttLib import TTFont

import build_emoji as be

TOLERANCE = 1 / 1024  # Fixed 16.16 rounding of the affine


def check(path: Path, s: be.Settings) -> list[str]:
    errors: list[str] = []
    src = TTFont(s.source)
    out = TTFont(path)
    t = be.make_transform(src, s)

    # 1. unchanged tables
    if out.getGlyphOrder() != src.getGlyphOrder():
        errors.append("glyph order differs from the source")
    if out.getBestCmap() != src.getBestCmap():
        errors.append("cmap differs from the source")
    for tag in ("GSUB", "CPAL", "glyf"):
        if out.getTableData(tag) != src.getTableData(tag):
            errors.append(f"{tag} differs from the source")

    uvs = [t.uvsDict for t in out["cmap"].tables if t.format == 14]
    src_uvs = [t.uvsDict for t in src["cmap"].tables if t.format == 14]
    if not uvs or any(sorted(u[0xFE0F]) != sorted(v[0xFE0F]) for u, v in zip(uvs, src_uvs)):
        errors.append("VS16 sequences differ from the source")
    elif any(
        sorted(u.get(0xFE0E, [])) != [(b, None) for b, _ in sorted(u[0xFE0F])] for u in uvs
    ):
        errors.append("VS15 sequences do not match the VS16 ones")

    # 2. hmtx
    emoji = be.emoji_glyphs(src)
    bad_emoji, bad_other = [], []
    for name in src.getGlyphOrder():
        src_adv, src_lsb = src["hmtx"][name]
        adv, lsb = out["hmtx"][name]
        if name in emoji:
            if adv != (s.advance if src_adv else 0):
                bad_emoji.append(name)
        elif (adv, lsb) != (src_adv, src_lsb):
            bad_other.append(name)
    if bad_emoji:
        errors.append(f"{len(bad_emoji)} emoji without the {s.advance} advance, e.g. {bad_emoji[:3]}")
    if bad_other:
        errors.append(f"{len(bad_other)} layer glyphs with changed hmtx, e.g. {bad_other[:3]}")

    # 3. COLR
    src_colr, out_colr = src["COLR"].table, out["COLR"].table
    src_paints = {r.BaseGlyph: r.Paint for r in src_colr.BaseGlyphList.BaseGlyphPaintRecord}
    out_records = out_colr.BaseGlyphList.BaseGlyphPaintRecord
    if [r.BaseGlyph for r in out_records] != list(src_paints):
        errors.append("COLR base glyph list differs from the source")
    expected = (t.scale, 0, 0, t.scale, t.dx, t.dy)
    bad_paint = []
    for rec in out_records:
        p = rec.Paint
        ok = p.Format == 12 and p.Paint.Format == src_paints[rec.BaseGlyph].Format
        if ok:
            a = p.Transform
            got = (a.xx, a.yx, a.xy, a.yy, a.dx, a.dy)
            ok = all(abs(g - e) <= TOLERANCE * max(1, abs(e)) for g, e in zip(got, expected))
        if not ok:
            bad_paint.append(rec.BaseGlyph)
    if bad_paint:
        errors.append(f"{len(bad_paint)} COLR roots without the expected transform, e.g. {bad_paint[:3]}")
    bad_clip = []
    for name, box in src_colr.ClipList.clips.items():
        x0, y0 = t.point(box.xMin, box.yMin)
        x1, y1 = t.point(box.xMax, box.yMax)
        want = (math.floor(x0), math.floor(y0), math.ceil(x1), math.ceil(y1))
        got_box = out_colr.ClipList.clips.get(name)
        if got_box is None or (got_box.xMin, got_box.yMin, got_box.xMax, got_box.yMax) != want:
            bad_clip.append(name)
    if bad_clip:
        errors.append(f"{len(bad_clip)} clip boxes not transformed, e.g. {bad_clip[:3]}")

    # 4. SVG
    attr = be.svg_transform_attr(t)
    src_groups = {
        m for d in src["SVG "].docList for m in re.findall(r'id="(glyph\d+)"', d.data)
    }
    seen, bad_svg = set(), []
    for doc in out["SVG "].docList:
        for group in ET.fromstring(doc.data).iter(f"{{{be.SVG_NS}}}g"):
            gid = group.get("id") or ""
            if not be.GLYPH_GROUP.fullmatch(gid):
                continue
            seen.add(gid)
            kids = list(group)
            if len(kids) != 1 or kids[0].get("transform") != attr:
                bad_svg.append(gid)
    if seen != src_groups:
        errors.append(f"SVG glyph groups differ from the source ({len(seen)} vs {len(src_groups)})")
    if bad_svg:
        errors.append(f"{len(bad_svg)} SVG glyph groups without the transform, e.g. {bad_svg[:3]}")

    # 5. design square inside the line box
    edge, cx, cy = be.source_square(src)
    _, bottom = t.point(cx, cy - edge / 2)
    _, top = t.point(cx, cy + edge / 2)
    if bottom < -s.typo_descent or top > s.typo_ascent:
        errors.append(
            f"scaled square {bottom:.0f}..{top:.0f} leaves the line box "
            f"{-s.typo_descent}..{s.typo_ascent}"
        )

    # 6. metrics and names
    hhea, os2, head = out["hhea"], out["OS/2"], out["head"]
    if head.unitsPerEm != be.UPM:
        errors.append(f"unitsPerEm {head.unitsPerEm}")
    if (hhea.ascent, hhea.descent, hhea.lineGap) != (s.typo_ascent, -s.typo_descent, 0):
        errors.append("hhea metrics differ from PlemoCJK")
    if (os2.sTypoAscender, os2.sTypoDescender, os2.sTypoLineGap) != (s.typo_ascent, -s.typo_descent, 0):
        errors.append("OS/2 typo metrics differ from PlemoCJK")
    if (os2.usWinAscent, os2.usWinDescent) != (s.win_ascent, s.win_descent):
        errors.append("OS/2 win metrics differ from PlemoCJK")
    if not os2.fsSelection & (1 << 7):
        errors.append("USE_TYPO_METRICS is not set")
    if "vhea" in out or "vmtx" in out:
        errors.append("vertical metrics are still present")
    if abs(head.fontRevision - float(s.font_revision)) > 0.0005:
        errors.append(f"head.fontRevision {head.fontRevision} != {s.font_revision}")
    names = out["name"]
    if names.getDebugName(1) != s.family:
        errors.append(f"family name {names.getDebugName(1)!r}")
    if not (names.getDebugName(5) or "").startswith(f"Version {s.font_revision};"):
        errors.append(f"version string {names.getDebugName(5)!r}")
    if not (names.getDebugName(0) or "").startswith("Copyright"):
        errors.append("Noto copyright notice is missing")

    # 7. sentinels
    cmap = out.getBestCmap()
    missing = [f"U+{c:04X}" for c in s.sentinels if c not in cmap]
    if missing:
        errors.append(f"sentinels of {s.version} missing: {', '.join(missing)}")

    print(
        f"{path.name}: {len(out_records)} emoji, {len(cmap)} codepoints, "
        f"square {bottom:.0f}..{top:.0f}, version {names.getDebugName(5)}"
    )
    return errors


def main() -> int:
    s = be.load_settings()
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else s.output
    errors = check(path, s)
    for message in errors:
        print(f"FAIL: {message}")
    print("=== all checks passed ===" if not errors else f"=== {len(errors)} problem(s) ===")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
