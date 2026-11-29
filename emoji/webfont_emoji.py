#!/usr/bin/env python3
"""Build the PlemoCJK Emoji webfont as an npm package (plemocjk-emoji).

The font is cut into the slices Google Fonts uses for Noto Color Emoji, so a
page downloads only the emoji it shows. Unlike the text fonts' slices, these
overlap on purpose: parts of a sequence (ZWJ, VS16, skin tones, ...) are
repeated in every slice that needs them, because a sequence only forms inside
one font file. The ranges are therefore used as they are.

Every slice comes as two files, and the CSS lets the browser pick by tech():
COLRv1 (smaller; Chrome, Firefox) or SVG (Safari). Browsers that support
neither format, or not tech(), skip the font and use the system emoji.

Usage:
    python3 emoji/webfont_emoji.py [OUT_DIR]     # default: build/npm
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from fontTools import subset
from fontTools import version as fonttools_version
from fontTools.ttLib import TTFont

import build_emoji as be

sys.path.insert(0, str(be.ROOT))
from subset_webfont import (  # noqa: E402
    CACHE_DIR,
    fetch_google_css,
    format_codepoints,
    parse_codepoints,
    parse_unicode_ranges,
)

GOOGLE_FONT = "Noto+Color+Emoji"
PACKAGE = "plemocjk-emoji"
REPOSITORY = "nexustar/PlemoCJK"
SLICE_DIR = "Emoji"
# (file suffix, CSS tech(), tables dropped for that format). Order is the
# order in `src`: a browser that knows both takes the first.
FORMATS = (
    ("colr", "color-COLRv1", ["SVG"]),
    ("svg", "color-SVG", ["COLR", "CPAL"]),
)
TAGS = set(range(0xE0020, 0xE0080))  # subdivision flags: U+1F3F4 + tags
BLACK_FLAG = 0x1F3F4
MAX_NEIGHBOUR_DISTANCE = 16


def load_ranges() -> list[str]:
    CACHE_DIR.mkdir(exist_ok=True)
    cache = CACHE_DIR / "Emoji.json"
    if cache.exists():
        return json.loads(cache.read_text())
    ranges = parse_unicode_ranges(fetch_google_css(GOOGLE_FONT))
    if not ranges:
        raise SystemExit(f"no unicode-range found for {GOOGLE_FONT}")
    cache.write_text(json.dumps(ranges))
    return ranges


def is_private_use(cp: int) -> bool:
    return 0xE000 <= cp <= 0xF8FF or cp >= 0xF0000


def plan_slices(points: set[int], ranges: list[str]) -> list[set[int]]:
    """Google's slices as they are, plus the emoji Google leaves out of POINTS.

    The ranges are not limited to the cmap: they list U+FE0F, which the font
    handles in its variation sequence table rather than the cmap. The
    subsetter needs it to keep those sequences.

    Tag characters go wherever the black flag is. An emoji in no Google slice
    joins the slice of the nearest codepoint (U+1F46A, next to the other
    people). The space and the legacy private-use aliases stay out of the
    webfont, as on Google Fonts: the first font in a list that has U+0020
    sets the line metrics, and that must not be the emoji font.
    """
    slices = [parse_codepoints(r) for r in ranges]
    for group in slices:
        if BLACK_FLAG in group:
            group |= TAGS & points
    covered = set().union(*slices)
    for cp in sorted(points - covered):
        if cp == 0x20 or is_private_use(cp):
            continue
        nearest = min(covered - TAGS, key=lambda other: abs(other - cp))
        if abs(nearest - cp) > MAX_NEIGHBOUR_DISTANCE:
            raise SystemExit(f"U+{cp:04X} is in no slice and has no neighbour to join")
        next(group for group in slices if nearest in group).add(cp)
    return [s for s in slices if s & points]


def subset_slice(job: tuple[Path, Path, list[int], list[str]]) -> tuple[str, set[str]]:
    source, output, points, drop = job
    options = subset.Options()
    options.layout_features = ["*"]
    options.hinting = False
    options.drop_tables += drop
    with TTFont(source, recalcTimestamp=False) as font:
        subsetter = subset.Subsetter(options=options)
        subsetter.populate(unicodes=points)
        subsetter.subset(font)
        glyphs = set(font.getGlyphOrder())
        font.flavor = "woff2"
        font.save(output)
    with TTFont(source, lazy=True) as full, TTFont(output) as check:
        if set(check.getBestCmap()) != set(points) & set(full.getBestCmap()):
            raise RuntimeError(f"subset coverage mismatch: {output}")
    return output.name, glyphs


def font_face(family: str, index: int, stem: str, points: set[int]) -> str:
    src = ",\n       ".join(
        f"url('{SLICE_DIR}/{stem}.{index}.{suffix}.woff2') format('woff2') tech({tech})"
        for suffix, tech, _ in FORMATS
    )
    # The weight range keeps browsers from emboldening emoji next to bold text
    return (
        f"/* {index} */\n"
        "@font-face {\n"
        f"  font-family: '{family}';\n"
        "  font-style: normal;\n"
        "  font-weight: 1 1000;\n"
        f"  src: {src};\n"
        f"  unicode-range: {format_codepoints(points)};\n"
        "}"
    )


def readme(family: str, version: str, css: str) -> str:
    return f"""# {PACKAGE}

[{family}](https://github.com/{REPOSITORY}/tree/main/emoji) webfont: colour
emoji made to go with PlemoCJK. Its emoji are exactly as wide as PlemoCJK's
full-width characters, so text with emoji stays aligned. Based on Noto Color
Emoji.

```js
import "{PACKAGE}";
```

Or from a CDN:

```html
<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/{PACKAGE}@{version}/{css}">
```

List it after PlemoCJK (the default variant, e.g. `plemocjk-sc`):

```css
code, pre {{ font-family: "PlemoCJK SC", "{family}", monospace; }}
```

Browsers load only the slices a page uses, as COLRv1 or SVG, whichever they
support. Others fall back to the system emoji font.

Licensed under the SIL Open Font License 1.1; see `LICENSE`.
"""


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build(s: be.Settings, out_dir: Path) -> Path:
    source = s.output
    stem = source.stem.rsplit("-", 1)[0]          # PlemoCJK-Emoji
    css_name = f"{stem}.css"
    version = s.version.removeprefix("v")
    with TTFont(source) as font:
        points = set(font.getBestCmap())
        wanted = {r.BaseGlyph for r in font["COLR"].table.BaseGlyphList.BaseGlyphPaintRecord}
    slices = plan_slices(points, load_ranges())
    uncovered = {cp for cp in points - set().union(*slices) if cp != 0x20 and not is_private_use(cp)}
    if uncovered:
        raise SystemExit(f"slices do not cover {format_codepoints(uncovered)}")

    pkg = out_dir / PACKAGE
    if pkg.exists():
        shutil.rmtree(pkg)
    (pkg / SLICE_DIR).mkdir(parents=True)
    jobs = [
        (source, pkg / SLICE_DIR / f"{stem}.{index}.{suffix}.woff2", sorted(group), drop)
        for index, group in enumerate(slices, 1)
        for suffix, _, drop in FORMATS
    ]
    with ProcessPoolExecutor() as pool:
        results = dict(pool.map(subset_slice, jobs))

    # Every emoji, sequences included, must survive in some slice, per format
    for suffix, _, _ in FORMATS:
        kept = set().union(*(g for name, g in results.items() if f".{suffix}." in name))
        missing = wanted - kept
        if missing:
            raise SystemExit(
                f"{len(missing)} emoji in no {suffix} slice, e.g. {sorted(missing)[:5]}"
            )

    # unicode-range lists only what the cmap has, i.e. not U+FE0F: with it,
    # Chromium fetches every slice for one "X U+FE0F" that PlemoCJK lacks
    # (8 slices for a keycap). The subsetter still gets it, see plan_slices.
    rules = [
        font_face(s.family, i, stem, group & points) for i, group in enumerate(slices, 1)
    ]
    (pkg / css_name).write_text("\n\n".join(rules) + "\n", encoding="utf-8")
    shutil.copy2(be.ROOT / "emoji" / "OFL.txt", pkg / "LICENSE")
    (pkg / "README.md").write_text(readme(s.family, version, css_name), encoding="utf-8")
    files = sorted(p.name for p in (pkg / SLICE_DIR).iterdir())
    manifest = {
        "version": s.version,
        "source": source.name,
        "source_sha256": sha256(source),
        "fonttools": fonttools_version,
        "files": [
            {"file": f"{SLICE_DIR}/{name}", "sha256": sha256(pkg / SLICE_DIR / name)}
            for name in files
        ],
    }
    (pkg / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    package = {
        "name": PACKAGE,
        "version": version,
        "description": f"{s.family} webfont: colour emoji as wide as PlemoCJK's full-width characters",
        "keywords": ["font", "webfont", "woff2", "emoji", "monospace", "plemocjk"],
        "homepage": f"https://github.com/{REPOSITORY}/tree/main/emoji",
        "repository": {"type": "git", "url": f"git+https://github.com/{REPOSITORY}.git"},
        "license": "OFL-1.1",
        "main": css_name,
        "style": css_name,
        "exports": {".": f"./{css_name}", "./*.css": "./*.css", "./package.json": "./package.json"},
        "sideEffects": ["*.css"],
        "files": ["*.css", f"{SLICE_DIR}/", "manifest.json"],
    }
    (pkg / "package.json").write_text(json.dumps(package, indent=2) + "\n", encoding="utf-8")

    for suffix, _, _ in FORMATS:
        sizes = [(pkg / SLICE_DIR / n).stat().st_size for n in files if f".{suffix}." in n]
        print(f"  {suffix}: {len(sizes)} slices, {sum(sizes) / 1e6:.2f} MB, largest {max(sizes) / 1e3:.0f} KB")
    print(pkg)
    return pkg


def main() -> int:
    s = be.load_settings()
    if not s.output.is_file():
        raise SystemExit(f"{s.output} not found; run emoji/build_emoji.py first")
    out_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else s.output.parent.parent / "npm"
    build(s, out_dir)
    return 0


if __name__ == "__main__":
    sys.exit(main())
