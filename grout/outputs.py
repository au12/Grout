"""Everything made from a finished master TIFF: parts, the overview, snapshot crops, metadata."""

from __future__ import annotations

import io
import json
import math
import re
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from xml.sax.saxutils import escape

from PIL import Image

from . import __version__, jpeg
from .geometry import TILE
from .gigapan import GigapanInfo, Snapshot, safe_name
from .tiff import TiffFile, TiffMeta, write_region

Image.MAX_IMAGE_PIXELS = None

PREVIEW_SAFE_MP = 330  # macOS Preview stops drawing at roughly 530 MP; stay well below
JPEG_MAX_SIDE = 65500


# ---- metadata ---------------------------------------------------------------------------------
def _exif_datetime(value: str | None) -> str | None:
    if not value:
        return None
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2}):(\d{2})", value)
    return f"{m[1]}:{m[2]}:{m[3]} {m[4]}:{m[5]}:{m[6]}" if m else None


def xmp_packet(info: GigapanInfo, extra_description: str = "") -> bytes:
    def alt(tag, text):
        return f"<{tag}><rdf:Alt><rdf:li xml:lang=\"x-default\">{escape(text)}</rdf:li></rdf:Alt></{tag}>" if text else ""

    desc = info.description or ""
    if extra_description:
        desc = f"{desc}\n\n{extra_description}".strip()
    subjects = "".join(f"<rdf:li>{escape(t)}</rdf:li>" for t in info.tags)
    created = ""
    if info.taken and (m := re.match(r"(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}:\d{2})", info.taken)):
        created = f"<photoshop:DateCreated>{m[1]}T{m[2]}</photoshop:DateCreated>"
    body = (
        '<?xpacket begin="﻿" id="W5M0MpCehiHzreSzNTczkc9d"?>'
        '<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
        '<rdf:Description rdf:about="" xmlns:dc="http://purl.org/dc/elements/1.1/" '
        'xmlns:xmp="http://ns.adobe.com/xap/1.0/" xmlns:photoshop="http://ns.adobe.com/photoshop/1.0/">'
        f"{alt('dc:title', info.name)}"
        + (f"<dc:creator><rdf:Seq><rdf:li>{escape(info.owner)}</rdf:li></rdf:Seq></dc:creator>" if info.owner else "")
        + alt("dc:description", desc)
        + (f"<dc:subject><rdf:Bag>{subjects}</rdf:Bag></dc:subject>" if subjects else "")
        + f"<dc:source>{escape(info.url)}</dc:source>"
        f"<xmp:CreatorTool>Grout {__version__}</xmp:CreatorTool>{created}"
        "</rdf:Description></rdf:RDF></x:xmpmeta>"
        '<?xpacket end="w"?>'
    )
    return body.encode("utf-8")


def tiff_meta(info: GigapanInfo, note: str = "") -> TiffMeta:
    description = (info.description + "\n\n" if info.description else "") + f"GigaPan {info.id}: {info.url}"
    if note:
        description += f"\n{note}"
    return TiffMeta(
        title=info.name, description=description, artist=info.owner, software=f"Grout {__version__}",
        datetime=_exif_datetime(info.taken), xmp=xmp_packet(info, note),
    )


# ---- split planning ---------------------------------------------------------------------------
@dataclass
class PartPlan:
    index: int
    row: int
    col: int
    tx: int
    ty: int
    tcols: int
    trows: int
    x: int
    y: int
    width: int
    height: int

    @property
    def megapixels(self) -> float:
        return self.width * self.height / 1e6


def _positions(n_tiles: int, size: int, count: int) -> list[int]:
    if count <= 1:
        return [0]
    span = n_tiles - size
    return [round(i * span / (count - 1)) for i in range(count)]


def _strip_size(n_tiles: int, count: int, overlap: int) -> int:
    if count <= 1:
        return n_tiles
    return min(n_tiles, -(-(n_tiles + (count - 1) * overlap) // count))


def plan_parts(width: int, height: int, mode: str = "auto", max_mp: float = PREVIEW_SAFE_MP,
               overlap_px: int = 1280, max_side: int = JPEG_MAX_SIDE, tile: int = TILE) -> list[PartPlan]:
    """Cut the image into overlapping, tile-aligned parts.

    ``auto`` finds the fewest parts that each stay under ``max_mp`` megapixels (and returns no
    parts when the whole image already does). ``N`` cuts N strips along the long side and
    ``RxC`` asks for an explicit grid.
    """
    mode = (mode or "auto").strip().lower()
    if mode in ("off", "none", "no", "0", ""):
        return []
    nx, ny = -(-width // tile), -(-height // tile)
    ov = max(0, math.ceil(max(0, overlap_px) / tile))

    def dims(rows: int, cols: int) -> tuple[int, int, int, int]:
        w = _strip_size(nx, cols, ov)
        h = _strip_size(ny, rows, ov)
        return w, h, min(w * tile, width), min(h * tile, height)

    rows = cols = 1
    if m := re.fullmatch(r"(\d+)\s*[x×]\s*(\d+)", mode):
        rows, cols = max(1, min(ny, int(m[1]))), max(1, min(nx, int(m[2])))
    elif mode.isdigit():
        n = int(mode)
        if width >= height:
            cols = max(1, min(nx, n))
        else:
            rows = max(1, min(ny, n))
    else:
        best = None
        for r in range(1, ny + 1):
            for c in range(1, nx + 1):
                w, h, pw, ph = dims(r, c)
                if pw * ph / 1e6 <= max_mp and pw <= max_side and ph <= max_side:
                    key = (r * c, abs(math.log(max(pw, 1) / max(ph, 1))))
                    if best is None or key < best[0]:
                        best = (key, r, c)
                    break
            if best and r * 1 > best[0][0]:
                break
        if best is None:
            rows, cols = ny, nx
        else:
            _, rows, cols = best
        if rows == 1 and cols == 1:
            return []
    w, h, _, _ = dims(rows, cols)
    parts = []
    for ri, ty in enumerate(_positions(ny, h, rows)):
        for ci, tx in enumerate(_positions(nx, w, cols)):
            x, y = tx * tile, ty * tile
            parts.append(PartPlan(len(parts) + 1, ri, ci, tx, ty, w, h, x, y,
                                  min(w * tile, width - x), min(h * tile, height - y)))
    return parts


# ---- renderers ---------------------------------------------------------------------------------
def render_level(tif: TiffFile, level_index: int) -> Image.Image:
    lv = tif.levels[level_index]
    mode = "L" if lv.spp == 1 else "RGB"
    canvas = Image.new(mode, (lv.width, lv.height))
    for y in range(lv.rows):
        for x in range(lv.cols):
            tile = Image.open(io.BytesIO(tif.jpeg_tile(lv, x, y)))
            tile.load()
            canvas.paste(tile.convert(mode), (x * lv.tile_w, y * lv.tile_h))
    return canvas


def overview_image(master: Path, px: int) -> Image.Image:
    with TiffFile(master) as tif:
        # smallest level at least px wide (levels are sorted largest first)
        candidates = [i for i, lv in enumerate(tif.levels) if lv.width >= min(px, tif.main.width)]
        idx = candidates[-1] if candidates else 0
        if tif.levels[idx].width * tif.levels[idx].height > 120e6:
            raise ValueError("no pyramid level small enough for an overview")
        img = render_level(tif, idx)
    if img.width > px:
        img = img.resize((px, max(1, round(img.height * px / img.width))), Image.LANCZOS)
    return img


def write_overview(master: Path, out: Path, px: int = 4096) -> dict:
    img = overview_image(master, px)
    img.save(out, "JPEG", quality=90, optimize=True, progressive=True)
    return {"width": img.width, "height": img.height}


def write_thumbnail(master: Path, out: Path, px: int = 720) -> None:
    img = overview_image(master, max(px, 1024))
    img.thumbnail((px, px * 4), Image.LANCZOS)
    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(out, "JPEG", quality=84, optimize=True, progressive=True)


def _vips():
    import pyvips  # imported lazily: only parts/crops need libvips

    return pyvips


def jpeg_quality_for(master: Path) -> int:
    with TiffFile(master) as tif:
        tables = tif.main.jpegtables
    q = jpeg.estimate_quality(tables[2:-2]) if tables else None
    return max(80, min(97, (q or 90) + 2))


def write_parts(master: Path, info: GigapanInfo, stem: str, item_dir: Path, plan: list[PartPlan],
                fmt: str = "tiff", progress=None) -> list[dict]:
    out = []
    n = len(plan)
    quality = jpeg_quality_for(master) if fmt == "jpeg" else None
    tif = TiffFile(master) if fmt != "jpeg" else None
    img = _vips().Image.new_from_file(str(master), access="random") if fmt == "jpeg" else None
    try:
        for p in plan:
            name = f"{stem} - part {p.index} of {n}.{'jpg' if fmt == 'jpeg' else 'tif'}"
            path = item_dir / name
            note = (f"Part {p.index} of {n}: x {p.x}-{p.x + p.width}, y {p.y}-{p.y + p.height} "
                    f"of {info.width} x {info.height}.")
            if fmt == "jpeg":
                tmp = path.with_name(path.name + ".part.jpg")
                img.crop(p.x, p.y, p.width, p.height).jpegsave(str(tmp), Q=quality, optimize_coding=True,
                                                                  interlace=False)
                tmp.replace(path)
            else:
                write_region(tif, p.tx, p.ty, p.tcols, p.trows, path, tiff_meta(info, note))
            out.append({"kind": "part", "path": path, "index": p.index, "of": n, "x": p.x, "y": p.y,
                        "width": p.width, "height": p.height})
            if progress:
                progress(p.index, n)
    finally:
        if tif:
            tif.close()
    return out


def write_snapshots(master: Path, info: GigapanInfo, folder: Path, snapshots: list[Snapshot],
                    max_mp: float = 250, progress=None) -> list[dict]:
    if not snapshots:
        return []
    pyvips = _vips()
    img = pyvips.Image.new_from_file(str(master), access="random")
    folder.mkdir(parents=True, exist_ok=True)
    out = []
    for k, s in enumerate(snapshots, 1):
        x0, y0 = max(0, math.floor(s.x0)), max(0, math.floor(s.y0))
        x1, y1 = min(info.width, math.ceil(s.x1)), min(info.height, math.ceil(s.y1))
        if x1 - x0 < 2 or y1 - y0 < 2:
            continue
        region = img.crop(x0, y0, x1 - x0, y1 - y0)
        mp = region.width * region.height / 1e6
        if mp > max_mp:
            region = region.resize(math.sqrt(max_mp / mp))
        label = safe_name(s.name or "Snapshot", 70)
        path = folder / f"{label} - {s.id}.jpg"
        region.jpegsave(str(path), Q=92, optimize_coding=True)
        out.append({"kind": "snapshot", "path": path, "snapshot": s.id, "name": s.name, "x": x0, "y": y0,
                    "width": x1 - x0, "height": y1 - y0})
        if progress:
            progress(k, len(snapshots))
    return out


def crop_jpeg(master: Path, x: int, y: int, w: int, h: int, max_mp: float = 150, quality: int = 92) -> bytes:
    pyvips = _vips()
    img = pyvips.Image.new_from_file(str(master), access="random")
    x, y = max(0, int(x)), max(0, int(y))
    w, h = min(int(w), img.width - x), min(int(h), img.height - y)
    if w < 1 or h < 1:
        raise ValueError("empty crop")
    region = img.crop(x, y, w, h)
    mp = w * h / 1e6
    if mp > max_mp:
        region = region.resize(math.sqrt(max_mp / mp))
    if max(region.width, region.height) > JPEG_MAX_SIDE:
        region = region.resize(JPEG_MAX_SIDE / max(region.width, region.height))
    return region.jpegsave_buffer(Q=quality, optimize_coding=True)


def write_info(path: Path, info: GigapanInfo, outputs: list[dict], stats: dict) -> None:
    def rel(o):
        o = dict(o)
        if isinstance(o.get("path"), Path):
            p = o.pop("path")
            try:
                o["file"] = str(p.relative_to(path.parent))
            except ValueError:
                o["file"] = p.name
        return o

    doc = {
        "generator": f"Grout {__version__}",
        "generated": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "gigapan": info.to_dict(),
        "outputs": [rel(o) for o in outputs],
        "stats": stats,
    }
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(doc, indent=2, ensure_ascii=False))
    tmp.replace(path)


def plan_to_dicts(plan: list[PartPlan]) -> list[dict]:
    return [asdict(p) for p in plan]
