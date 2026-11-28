# PlemoCJK Emoji

A colour emoji font made to go with PlemoCJK: its emoji are exactly as wide as
PlemoCJK's full-width characters, so text with emoji stays aligned. List it
after PlemoCJK as a fallback font.

It is [Noto Color Emoji](https://github.com/googlefonts/noto-emoji) with the
size and width adjusted; the artwork is unchanged. It matches the default
variant (`PlemoCJK SC` / `TC` / `JP` / `KR`), not `Term` or `Natural`.

The version follows the Emoji version it covers: `v18.0.0` is Emoji 18.0, and
the last number counts our own releases.

## Usage

CSS:

```css
@font-face {
  font-family: "PlemoCJK Emoji";
  src: url("PlemoCJK-Emoji-Regular.ttf") format("truetype");
}
code, pre { font-family: "PlemoCJK SC", "PlemoCJK Emoji", monospace; }
```

Or as a webfont from npm (`plemocjk-emoji`), cut into slices so that a page
downloads only the emoji it shows:

```html
<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/plemocjk-emoji@18.0.0/PlemoCJK-Emoji.css">
```

VS Code (`settings.json`):

```json
"editor.fontFamily": "'PlemoCJK SC', 'PlemoCJK Emoji'"
```

Linux (fontconfig): applications that ask for PlemoCJK get the next font by
fontconfig's own ranking. To make sure it is PlemoCJK Emoji rather than another
emoji font, save this as `~/.config/fontconfig/conf.d/50-plemocjk-emoji.conf`:

```xml
<?xml version="1.0"?>
<!DOCTYPE fontconfig SYSTEM "urn:fontconfig:fonts.dtd">
<fontconfig>
  <match target="pattern">
    <test name="family" compare="contains"><string>PlemoCJK</string></test>
    <edit name="family" mode="append" binding="strong"><string>PlemoCJK Emoji</string></edit>
  </match>
</fontconfig>
```

## Rendering support

The font carries two colour formats; each renderer uses the one it knows.

- COLRv1: Chrome / Edge / VS Code, Firefox, Linux desktop apps that draw text
  with cairo 1.18 or later (GTK / Pango)
- SVG: Firefox, Safari / macOS (Safari not tested yet)

Software that knows neither draws these emoji blank, for example GTK apps on
Debian 12 or Ubuntu 22.04 (cairo 1.16). Use the system emoji font there.
Chrome and Firefox were tested.

## License

SIL Open Font License 1.1, see [OFL.txt](OFL.txt). Based on Noto Color Emoji,
Copyright 2021–2022 Google Inc. Noto is a trademark of Google Inc.; this
modified font does not use the name.
