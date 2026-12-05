"""A small stand-in for gigapan.com: metadata, pages, galleries, embeds and a real tile pyramid.

Used by the tests and by ``dev/screenshots.py``. Tiles are made the way GigaPan makes them:
256 px JPEGs, padded with black past the right and bottom edges, one quadtree level per
power of two.
"""

from __future__ import annotations

import asyncio
import io
import json
import random
from collections import Counter
from dataclasses import dataclass, field

from aiohttp import web
from PIL import Image, ImageDraw, ImageFilter

from grout.geometry import TILE, Pyramid, tile_path


def synthetic_image(width: int, height: int, seed: int = 1) -> Image.Image:
    rnd = random.Random(seed)
    gx = Image.linear_gradient("L").rotate(90).resize((width, height))
    gy = Image.linear_gradient("L").resize((width, height))
    img = Image.merge("RGB", (gx, gy, Image.new("L", (width, height), 110)))
    d = ImageDraw.Draw(img)
    for _ in range(max(40, width * height // 40000)):
        x, y, r = rnd.randrange(width), rnd.randrange(height), rnd.randrange(6, 60)
        d.ellipse([x - r, y - r, x + r, y + r], fill=(rnd.randrange(256), rnd.randrange(256), rnd.randrange(256)))
    for i in range(0, width, 173):
        d.line([(i, 0), (i, height)], fill=(240, 240, 230), width=3)
    noise = Image.effect_noise((width, height), 28).convert("RGB")
    return Image.blend(img, noise, 0.12).filter(ImageFilter.SMOOTH)


@dataclass
class MockGigapan:
    id: int
    name: str
    image: Image.Image | None = None
    owner: str = "Test Owner"
    username: str = "tester"
    description: str = "A synthetic test panorama."
    tags: list[str] = field(default_factory=lambda: ["test", "grout"])
    snapshots: list[dict] = field(default_factory=list)
    galleries: list[tuple[int, str]] = field(default_factory=list)
    quality: int = 85
    odd_tiles: dict[str, dict] = field(default_factory=dict)  # tile path -> Pillow save kwargs
    tiles: dict[str, bytes] = field(default_factory=dict)
    w: int = 0
    h: int = 0
    uploaded: str = "2013-12-13T17:15:10-05:00"
    taken: str | None = None

    @property
    def width(self) -> int:
        return self.w or self.image.width

    @property
    def height(self) -> int:
        return self.h or self.image.height

    @classmethod
    def from_tiff(cls, gid: int, path, info: dict) -> MockGigapan:
        """Serve a real panorama saved by Grout (its JSON next to it supplies the metadata)."""
        from grout.tiff import TiffFile

        g = cls(gid, info.get("name") or f"GigaPan {gid}", None, owner=info.get("owner") or "",
                username=info.get("owner_username") or "owner", description=info.get("description") or "",
                tags=info.get("tags") or [], w=int(info["width"]), h=int(info["height"]),
                uploaded=info.get("uploaded") or "", taken=info.get("taken"),
                snapshots=[{"id": s["id"], "name": s["name"], "description": s.get("description", ""),
                            "owner": s.get("owner", ""),
                            "bounds": {"xmin": s["x0"], "ymin": s["y0"], "xmax": s["x1"], "ymax": s["y1"]}}
                           for s in info.get("snapshots") or []])
        pyr = g.pyramid
        with TiffFile(path) as tif:
            for lv in tif.levels:
                level = next(i for i in range(pyr.max_level, -1, -1) if pyr.level(i).width == lv.width)
                for y in range(lv.rows):
                    for x in range(lv.cols):
                        g.tiles[tile_path(level, x, y)] = tif.jpeg_tile(lv, x, y)
        return g

    @property
    def pyramid(self) -> Pyramid:
        return Pyramid.for_image(self.width, self.height)

    def build(self) -> MockGigapan:
        for lvl in self.pyramid.levels:
            im = self.image if lvl.index == self.pyramid.max_level else self.image.resize(
                (lvl.width, lvl.height), Image.LANCZOS)
            for x, y in lvl.tiles():
                tile = Image.new("RGB", (TILE, TILE))
                tile.paste(im.crop((x * TILE, y * TILE, min(lvl.width, (x + 1) * TILE),
                                    min(lvl.height, (y + 1) * TILE))), (0, 0))
                path = tile_path(lvl.index, x, y)
                buf = io.BytesIO()
                tile.save(buf, "JPEG", **self.odd_tiles.get(path, {"quality": self.quality}))
                self.tiles[path] = buf.getvalue()
        return self

    def full_tile_image(self, x: int, y: int) -> Image.Image:
        return Image.open(io.BytesIO(self.tiles[tile_path(self.pyramid.max_level, x, y)])).convert("RGB")


class MockGigaPanServer:
    def __init__(self, gigapans: list[MockGigapan], galleries: dict[int, str] | None = None,
                 per_page_cap: int = 100):
        self.gigapans = {g.id: g for g in gigapans}
        self.galleries = galleries or {}
        self.per_page_cap = per_page_cap
        self.flaky: dict[str, int] = {}  # tile path -> failures left (HTTP 500)
        self.missing: set[str] = set()  # tile paths that always 404
        self.delay = 0.0
        self.hits: Counter = Counter()
        self.embeds: dict[str, int] = {}
        self._runner: web.AppRunner | None = None
        self.base = ""

    # ---- lifecycle ---------------------------------------------------------------------------
    async def start(self) -> str:
        app = web.Application()
        app.router.add_get(r"/gigapans/{gid:\d+}.json", self.core_json)
        app.router.add_get(r"/beta/gigapans/{gid:\d+}.json", self.beta_json)
        app.router.add_get(r"/beta/gigapans/{gid:\d+}/snapshots/page/{page:\d+}/per_page/{per:\d+}/most_recent.json",
                           self.snapshots_json)
        app.router.add_get(r"/gigapans/{gid:\d+}", self.page)
        app.router.add_get(r"/galleries/{gal:\d+}/gigapans", self.gallery)
        app.router.add_get(r"/profiles/{user}/gigapans", self.profile)
        app.router.add_get(r"/embeds/{key}/", self.embed)
        app.router.add_get(r"/{host}/gigapans0/{gid:\d+}/{tdir}/{tail:.+}", self.tile)
        app.router.add_get("/__demo/delay", self.set_delay)
        self._runner = web.AppRunner(app, access_log=None)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        self.base = f"http://127.0.0.1:{port}"
        return self.base

    async def stop(self) -> None:
        if self._runner:
            await self._runner.cleanup()

    def tile_hosts(self, dead_first: bool = False) -> list[str]:
        hosts = [f"{self.base}/hostA{{nn}}", f"{self.base}/hostB{{nn}}"]
        if dead_first:
            hosts.insert(0, "http://127.0.0.1:9/dead{nn}")
        return hosts

    # ---- handlers -------------------------------------------------------------------------------
    def _g(self, request) -> MockGigapan:
        g = self.gigapans.get(int(request.match_info["gid"]))
        if not g:
            raise web.HTTPNotFound()
        return g

    async def core_json(self, request):
        g = self._g(request)
        return web.json_response({"gigapan": {
            "name": g.name, "width": g.width, "height": g.height, "levels": g.pyramid.max_level + 1,
            "id": g.id, "is_private": False, "description": g.description, "views": 42,
            "created_at": g.uploaded, "taken_at": g.taken, "latitude": None, "longitude": None,
            "auth_key": "0123456789abcdef0123456789abcdef", "img_type": "jpg",
        }})

    def _snap_items(self, g: MockGigapan):
        return [[s["id"], {"name": s["name"], "bounds": s["bounds"], "id": s["id"], "views": 3,
                           "description": s.get("description", ""), "comment_set": None,
                           "owner": {"username": "snapper", "id": 9, "first_name": s.get("owner", "Snap Per"),
                                     "last_name": ""},
                           "created": "2015-12-01 11:31:47"}] for s in g.snapshots]

    async def beta_json(self, request):
        g = self._g(request)
        items = self._snap_items(g)
        return web.json_response({
            "name": g.name, "width": float(g.width), "height": float(g.height), "levels": g.pyramid.max_level + 1,
            "gigapixels": g.width * g.height / 1e9, "uploaded": g.uploaded, "taken": g.taken,
            "tag_set": g.tags, "description": g.description, "views": 42, "id": g.id,
            "owner": {"username": g.username, "id": 7, "first_name": g.owner, "last_name": ""},
            "projection": {"type": "spherical"},
            "snapshot_set": {"items": items[:1], "available": len(items), "page": 1, "count": 25},
        })

    async def snapshots_json(self, request):
        g = self._g(request)
        page, per = int(request.match_info["page"]), int(request.match_info["per"])
        items = self._snap_items(g)
        chunk = items[(page - 1) * per:page * per]
        return web.json_response({"items": chunk, "available": len(items), "page": page, "count": len(chunk),
                                  "per_page": per})

    def _object(self, g: MockGigapan) -> dict:
        return {"gigapan": {"is_game": False, "related_gigapans": [{"id": 1, "name": "x"}], "id": g.id,
                            "height": g.height, "levels": g.pyramid.max_level + 1, "width": g.width,
                            "tile_server_path": f"http://tile{g.id // 1000:02d}.gigapan.org/gigapans0/{g.id}/tiles/"}}

    async def page(self, request):
        g = self._g(request)
        gal = "".join(f'<a href="/galleries/{gid}/gigapans">{name}</a>' for gid, name in g.galleries)
        html = (f"<html><head><title>{g.name}</title></head><body><dl><dt>Taken by\n</dt>\n<dd>\n"
                f'<a href="/profiles/{g.username}">{g.owner}</a></dd><dt>Galleries</dt><dd>{gal}</dd></dl>'
                f"<script>var gigapan = {json.dumps(self._object(g))};\nvar x = 1;</script></body></html>")
        return web.Response(text=html, content_type="text/html")

    def _listing(self, ids: list[int], title: str, page: int, per: int, gal: int | None) -> str:
        per = min(per, self.per_page_cap)
        chunk = ids[(page - 1) * per:page * per]
        blocks = "".join(
            f'<div class="gigapanBlock" id="gigapan_{i}"><ul class="gigaHeader"><li>'
            f'<a href="{f"/galleries/{gal}" if gal else ""}/gigapans/{i}">{self.gigapans[i].name}</a> by '
            f'<a href="/profiles/{self.gigapans[i].username}">{self.gigapans[i].owner}</a></li></ul></div>'
            for i in chunk)
        return f"<html><head><title>Gigapan</title></head><body><h1>{title}</h1>{blocks}</body></html>"

    async def gallery(self, request):
        gal = int(request.match_info["gal"])
        if gal not in self.galleries:
            raise web.HTTPNotFound()
        ids = [g.id for g in self.gigapans.values() if any(x == gal for x, _ in g.galleries)]
        page = int(request.query.get("page", 1))
        per = int(request.query.get("per_page", 10))
        return web.Response(text=self._listing(ids, f"Gallery: {self.galleries[gal]} ", page, per, gal),
                            content_type="text/html")

    async def profile(self, request):
        user = request.match_info["user"]
        ids = [g.id for g in self.gigapans.values() if g.username == user]
        page = int(request.query.get("page", 1))
        per = min(60, int(request.query.get("per_page", 10)))
        return web.Response(text=self._listing(ids, user, page, per, None), content_type="text/html")

    async def embed(self, request):
        gid = self.embeds.get(request.match_info["key"])
        if not gid:
            raise web.HTTPNotFound()
        g = self.gigapans[gid]
        return web.Response(text=f"<script>var gigapan = {json.dumps(self._object(g))};</script>",
                            content_type="text/html")

    async def set_delay(self, request):
        self.delay = float(request.query.get("s", 0))
        return web.json_response({"delay": self.delay})

    async def tile(self, request):
        g = self._g(request)
        tail = request.match_info["tail"]
        self.hits[tail] += 1
        if self.delay:
            await asyncio.sleep(self.delay)
        if tail in self.missing:
            raise web.HTTPNotFound()
        if self.flaky.get(tail, 0) > 0:
            self.flaky[tail] -= 1
            raise web.HTTPInternalServerError()
        data = g.tiles.get(tail)
        if data is None:
            raise web.HTTPNotFound()
        return web.Response(body=data, content_type="image/jpeg")
