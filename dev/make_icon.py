"""Draw Grout's icon: a dawn panorama set as nine tiles on a grout bed, the last tile still going in.

    python dev/make_icon.py          # writes icon.svg, icon.png and grout/static/icons/*
Needs rsvg-convert (librsvg).
"""

from __future__ import annotations

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ICONS = ROOT / "grout" / "static" / "icons"

SCENE = """
  <rect x="0" y="0" width="368" height="368" fill="url(#sky)"/>
  <circle cx="304" cy="124" r="46" fill="#fbe3a0"/>
  <path d="M0 226 L58 176 L104 214 L168 134 L226 204 L276 168 L368 222 L368 368 L0 368 Z" fill="#2b3c43"/>
  <path d="M0 290 C78 258 150 302 228 276 C288 256 330 282 368 268 L368 368 L0 368 Z" fill="#1b272c"/>
  <path d="M0 336 C90 318 190 344 368 322 L368 368 L0 368 Z" fill="#8cc7ae" opacity="0.9"/>
"""


def svg(full_bleed: bool = False, scale: float = 1.0) -> str:
    tiles = [(x, y) for y in (0, 128, 256) for x in (0, 128, 256)]
    placed = tiles[:-1]
    clip = "".join(f'<rect x="{x}" y="{y}" width="112" height="112" rx="10"/>' for x, y in placed)
    bg = ('<rect width="512" height="512" fill="#172024"/>' if full_bleed
          else '<rect width="512" height="512" rx="112" fill="#172024"/>')
    k = scale
    off = 256 - 256 * k
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512" width="512" height="512">
  <defs>
    <linearGradient id="sky" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0" stop-color="#9fd3bd"/>
      <stop offset="0.45" stop-color="#d7ead2"/>
      <stop offset="0.62" stop-color="#f1c862"/>
    </linearGradient>
    <clipPath id="placed">{clip}</clipPath>
    <clipPath id="last"><rect x="256" y="256" width="112" height="112" rx="10"/></clipPath>
    <filter id="lift" x="-20%" y="-20%" width="140%" height="140%">
      <feDropShadow dx="0" dy="10" stdDeviation="9" flood-color="#000" flood-opacity="0.45"/>
    </filter>
  </defs>
  {bg}
  <g transform="translate({off} {off}) scale({k})">
    <rect x="52" y="52" width="408" height="408" rx="44" fill="#c9d3cc"/>
    <g transform="translate(72 72)">
      <g clip-path="url(#placed)">{SCENE}</g>
      <g transform="translate(14 16) rotate(-8 312 312)" filter="url(#lift)">
        <g clip-path="url(#last)">{SCENE}</g>
        <rect x="256" y="256" width="112" height="112" rx="10" fill="none" stroke="#ffffff" stroke-opacity="0.35" stroke-width="2"/>
      </g>
    </g>
  </g>
</svg>
"""


def render(src: Path, out: Path, size: int) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["rsvg-convert", "-w", str(size), "-h", str(size), "-o", str(out), str(src)], check=True)


def main() -> None:
    ICONS.mkdir(parents=True, exist_ok=True)
    main_svg = ROOT / "icon.svg"
    main_svg.write_text(svg())
    bleed = ICONS / "icon-full-bleed.svg"
    bleed.write_text(svg(full_bleed=True))
    mask = ICONS / "icon-maskable.svg"
    mask.write_text(svg(full_bleed=True, scale=0.78))
    render(main_svg, ROOT / "icon.png", 512)
    render(main_svg, ICONS / "icon-512.png", 512)
    render(main_svg, ICONS / "icon-192.png", 192)
    render(main_svg, ICONS / "favicon.png", 64)
    render(bleed, ICONS / "apple-touch-icon.png", 180)
    render(mask, ICONS / "icon-maskable-512.png", 512)
    for tmp in (bleed, mask):
        tmp.unlink()
    print("icons written")


if __name__ == "__main__":
    main()
