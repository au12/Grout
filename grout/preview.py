"""Previews made from GigaPan's own pyramid tiles.

GigaPan's thumbnail service (static.gigapan.com) times out or errors for many sizes, while the
tile servers are quick and steady, so Grout stitches previews from one of the small pyramid levels
instead, and from the local TIFF once a panorama is saved.
"""

from __future__ import annotations

import asyncio
import io
from pathlib import Path

from PIL import Image

from . import net
from .geometry import Pyramid, max_level_for
from .gigapan import GigaPanClient, GigapanInfo, NotFound

SIZES = (320, 480, 640, 960, 1400, 2000)


def bucket(width: int) -> int:
    return next((s for s in SIZES if s >= width), SIZES[-1])


def _encode(img: Image.Image, width: int) -> bytes:
    if img.width > width:
        img = img.resize((width, max(1, round(img.height * width / img.width))), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=85, optimize=True, progressive=True)
    return buf.getvalue()


def _stitch(width: int, height: int, tiles, target: int) -> bytes:
    canvas = Image.new("RGB", (width, height), (31, 42, 47))
    for x, y, data in tiles:
        if data:
            canvas.paste(Image.open(io.BytesIO(data)).convert("RGB"), (x * 256, y * 256))
    return _encode(canvas, target)


async def from_gigapan(client: GigaPanClient, info: GigapanInfo, width: int, max_tiles: int = 96) -> bytes:
    top = (info.levels - 1) if info.levels else max_level_for(info.width, info.height)
    pyr = Pyramid.for_image(info.width, info.height, top)
    lv = pyr.level_at_least(min(width, info.width))
    while lv.count > max_tiles and lv.index > 0:
        lv = pyr.level(lv.index - 1)
    sem = asyncio.Semaphore(16)
    last: Exception | None = None
    for base in client.tile_bases(info):

        async def one(x: int, y: int, base: str = base):
            async with sem:
                data = await net.fetch(client.session, client.tile_url(base, lv.index, x, y), attempts=2,
                                       ok404=True, attempt_timeout=12)
                return x, y, data

        try:
            tiles = await asyncio.gather(*(one(x, y) for x, y in lv.tiles()))
        except Exception as e:  # this host failed; try the next one
            last = e
            continue
        if any(d for *_, d in tiles):
            return await asyncio.to_thread(_stitch, lv.width, lv.height, tiles, width)
        last = NotFound("no tiles")
    raise last or NotFound("no tiles")


def from_master(master: Path, width: int) -> bytes:
    from .outputs import overview_image

    return _encode(overview_image(master, width), width)
