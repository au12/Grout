"""Downloads a GigaPan into a lossless (pyramidal) TIFF, then makes the extras.

Tiles stream straight from the network into the TIFF in arrival order; nothing is decoded
or recompressed. The index is checkpointed every few seconds, so a stopped or crashed job picks
up where it left off. Tiles GigaPan can't serve are rebuilt from the next level up.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import logging
import random
import time
from collections import deque
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from glob import escape as glob_escape
from pathlib import Path

import aiohttp
from PIL import Image

from . import jpeg, net, outputs
from .geometry import TILE, Pyramid, max_level_for
from .gigapan import SITE, TILE_HOSTS, GigaPanClient, GigapanInfo, safe_name
from .tiff import TiledTiffWriter, TileMismatch

log = logging.getLogger("grout.engine")


class Cancelled(Exception):
    pass


@dataclass
class Options:
    pyramid: bool = True  # keep GigaPan's zoom levels inside the TIFF (needed by the viewer)
    split: str = "auto"  # off | auto | N | RxC
    split_max_mp: float = outputs.PREVIEW_SAFE_MP
    split_overlap: int = 1280
    parts_format: str = "tiff"  # tiff (lossless) | jpeg
    overview: bool = True
    overview_px: int = 4096
    snapshots: bool = True
    concurrency: int = 64

    @classmethod
    def from_dict(cls, d: dict | None, defaults: Options | None = None) -> Options:
        base = asdict(defaults or cls())
        for k, v in (d or {}).items():
            if k in base and v is not None:
                base[k] = v
        o = cls(**base)
        o.pyramid = bool(o.pyramid)
        o.overview = bool(o.overview)
        o.snapshots = bool(o.snapshots)
        o.split = str(o.split or "off").strip().lower()
        o.parts_format = "jpeg" if str(o.parts_format).lower() in ("jpeg", "jpg") else "tiff"
        o.split_max_mp = max(20.0, min(5000.0, float(o.split_max_mp)))
        o.split_overlap = max(0, min(8192, int(o.split_overlap)))
        o.overview_px = max(512, min(16384, int(o.overview_px)))
        o.concurrency = max(1, min(128, int(o.concurrency)))
        return o

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Progress:
    phase: str = "queued"
    message: str = ""
    tiles_total: int = 0
    tiles_done: int = 0
    full_total: int = 0
    full_done: int = 0
    bytes: int = 0
    rate_tiles: float = 0.0
    rate_bytes: float = 0.0
    eta: float | None = None
    concurrency: int = 0
    retries: int = 0
    reconstructed: int = 0
    normalized: int = 0
    host: str = ""
    started: float = 0.0
    elapsed: float = 0.0
    step: int = 0
    steps: int = 0
    log: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["log"] = self.log[-40:]
        return d


def _valid_jpeg(data: bytes | None) -> bool:
    return bool(data) and len(data) > 64 and data[:2] == jpeg.SOI and jpeg.EOI in data[-64:]


def encode_like(img: Image.Image, ref_jpeg: bytes, subsampling: tuple[int, int], ncomp: int) -> bytes:
    """Encode a 256x256 tile with the level's own quantization tables and chroma subsampling."""
    ref = Image.open(io.BytesIO(ref_jpeg))
    mode = "L" if ncomp == 1 else "RGB"
    img = img.convert(mode)
    if img.size != (TILE, TILE):
        canvas = Image.new(mode, (TILE, TILE))
        canvas.paste(img.crop((0, 0, min(TILE, img.width), min(TILE, img.height))), (0, 0))
        img = canvas
    kw = {"qtables": ref.quantization}
    if mode == "RGB":
        kw["subsampling"] = {(1, 1): 0, (2, 1): 1, (2, 2): 2}.get(tuple(subsampling), 2)
    buf = io.BytesIO()
    img.save(buf, "JPEG", **kw)
    return buf.getvalue()


class _Hosts:
    """The tile server in use plus fallbacks; switches after a run of failures."""

    def __init__(self, base: str, fallbacks: list[str], on_switch: Callable[[str], None]):
        self.bases = [base, *fallbacks]
        self.i = 0
        self.fails = 0
        self.on_switch = on_switch

    @property
    def current(self) -> str:
        return self.bases[self.i]

    def ok(self) -> None:
        self.fails = 0

    def bad(self) -> None:
        self.fails += 1
        if self.fails >= 40 and self.i + 1 < len(self.bases):
            self.i += 1
            self.fails = 0
            self.on_switch(self.current)


class Job:
    def __init__(self, gid: int, *, out_root: Path, work_dir: Path, options: Options | None = None,
                 auth: str | None = None, info: GigapanInfo | None = None,
                 on_progress: Callable[[Progress], None] | None = None,
                 on_info: Callable[[GigapanInfo], None] | None = None,
                 site: str = SITE, tile_hosts=TILE_HOSTS, attempts: int = 7, skip_complete: bool = False,
                 session_factory: Callable[[int], aiohttp.ClientSession] = net.make_session):
        self.gid = int(gid)
        self.out_root = Path(out_root)
        self.work_dir = Path(work_dir)
        self.opts = options or Options()
        self.auth = auth
        self.info = info
        self.on_progress = on_progress
        self.on_info = on_info
        self.site = site
        self.tile_hosts = tile_hosts
        self.attempts = attempts
        self.session_factory = session_factory
        self.skip_complete = skip_complete
        self.prior_elapsed = 0.0
        self.progress = Progress()
        self.writer: TiledTiffWriter | None = None
        self.pyramid: Pyramid | None = None
        self.item_dir: Path | None = None
        self.stem = ""
        self.reconstructed: list[tuple[int, int, int]] = []
        self._missing: set[tuple[int, int, int]] = set()
        self._rate = net.Rate()
        self._run = asyncio.Event()
        self._run.set()
        self._cancel = False
        self._last_emit = 0.0
        self._logs: deque[str] = deque(maxlen=200)

    # ---- control --------------------------------------------------------------------------------
    def pause(self) -> None:
        self._run.clear()
        self._note("Paused")

    def resume(self) -> None:
        self._run.set()

    def cancel(self) -> None:
        self._cancel = True
        self._run.set()

    @property
    def paused(self) -> bool:
        return not self._run.is_set()

    async def _gate(self) -> None:
        if not self._run.is_set():
            await self._run.wait()
        if self._cancel:
            raise Cancelled()

    def tilemap(self) -> dict | None:
        if not self.writer or not self.pyramid:
            return None
        top = self.pyramid.max_level
        lv = self.pyramid.level(top)
        return {"cols": lv.cols, "rows": lv.rows, "bits": self.writer.done_bits(top)}

    # ---- progress -------------------------------------------------------------------------------
    def _note(self, msg: str) -> None:
        stamp = time.strftime("%H:%M:%S")
        self._logs.append(f"{stamp}  {msg}")
        self.progress.log = list(self._logs)
        log.info("[%s] %s", self.gid, msg)
        self._emit(force=True)

    def _phase(self, phase: str, message: str, step: int = 0, steps: int = 0) -> None:
        self.progress.phase = phase
        self.progress.message = message
        self.progress.step, self.progress.steps = step, steps
        self._emit(force=True)

    def _emit(self, force: bool = False) -> None:
        now = time.monotonic()
        if not force and now - self._last_emit < 0.4:
            return
        self._last_emit = now
        p = self.progress
        p.elapsed = time.time() - p.started if p.started else 0.0
        if self.writer:
            p.tiles_done = self.writer.tiles_done
            if self.pyramid:
                p.full_done = self.writer.states[self.pyramid.max_level].done
        p.rate_tiles, p.rate_bytes = self._rate.per_second()
        left = p.tiles_total - p.tiles_done
        p.eta = left / p.rate_tiles if p.rate_tiles > 0.5 and left > 0 else None
        if self.on_progress:
            try:
                self.on_progress(p)
            except Exception:
                log.exception("progress listener failed")

    # ---- main -----------------------------------------------------------------------------------
    async def run(self) -> dict:
        self.progress.started = time.time()
        self._phase("resolving", "Reading the GigaPan's details")
        async with self.session_factory(self.opts.concurrency) as session:
            client = GigaPanClient(session, self.site, self.tile_hosts)
            if self.info is None:
                self.info = await client.info(self.gid, self.auth)
            info = self.info
            if self.on_info:
                self.on_info(info)
            self.stem = f"{safe_name(info.name)} - GigaPan {info.id}"
            self.item_dir = self.out_root / self.stem
            master = self.item_dir / f"{self.stem}.tif"
            have_master = master.exists() and not (self.item_dir / f"{self.stem}.tif.part").exists()
            if have_master and self.skip_complete and (self.item_dir / f"{self.stem}.json").exists():
                self._phase("done", "Already saved")
                self._note(f"Already saved: {master}")
                return {"item_dir": self.item_dir, "stem": self.stem, "master": master, "skipped": True,
                        "outputs": [{"kind": "master", "path": master}], "stats": {}, "thumb": None}
            if not have_master:
                await self._download(client, master)
            else:
                self._note("The full-resolution TIFF is already there; making the extras only")
        return await self._extras(master)

    async def _download(self, client: GigaPanClient, master: Path) -> None:
        info = self.info
        self._phase("probing", "Finding a tile server that answers")
        base, fallbacks = await client.probe_base(client.tile_bases(info))
        self.progress.host = base.split("/gigapans0/")[0]
        top = max_level_for(info.width, info.height)
        if info.levels and info.levels - 1 != top:
            for cand in sorted({top, info.levels - 1}, reverse=True):
                if await client.tile_exists(base, cand):
                    top = cand
                    break
        self.pyramid = Pyramid.for_image(info.width, info.height, top)
        pyr = self.pyramid
        if self.opts.pyramid:
            levels = list(range(top + 1))
        else:
            levels = sorted({pyr.level_at_least(min(self.opts.overview_px, info.width)).index, top})
        self.item_dir.mkdir(parents=True, exist_ok=True)
        self.writer = TiledTiffWriter(master, pyr, levels, self.work_dir / "partial" / f"{info.id}.index")
        have = await asyncio.to_thread(self.writer.open, True)
        if have:
            self.prior_elapsed = float(self.writer.extra.get("elapsed", 0.0))
            self.progress.bytes = int(self.writer.extra.get("bytes", 0))
            self.progress.retries = int(self.writer.extra.get("retries", 0))
        self.progress.tiles_total = self.writer.tiles_total
        self.progress.full_total = pyr.full.count
        if have:
            self._note(f"Resuming: {have:,} of {self.writer.tiles_total:,} tiles already saved")
        self._note(f"{info.width:,} x {info.height:,} px, {pyr.full.cols} x {pyr.full.rows} tiles at full size, "
                   f"{self.writer.tiles_total:,} tiles in all from {self.progress.host}")
        try:
            await self._fetch_all(client, levels, base, fallbacks)
            await self._fill_gaps(client, levels, base)
            self._phase("assembling", "Writing the TIFF directories")
            meta = outputs.tiff_meta(info)
            await asyncio.to_thread(self.writer.finalize, meta)
            self._note(f"Saved {master.name} ({master.stat().st_size / 1e6:,.0f} MB)")
        except BaseException:
            with contextlib.suppress(Exception):
                self._stamp_totals()
                await asyncio.to_thread(self.writer.checkpoint)
            self.writer.close()
            raise

    async def _fetch_all(self, client: GigaPanClient, levels: list[int], base: str, fallbacks: list[str]) -> None:
        pyr, writer = self.pyramid, self.writer
        todo: asyncio.Queue = asyncio.Queue()
        for g in levels:  # small levels first, so the overview exists early
            lv = pyr.level(g)
            for x, y in lv.tiles():
                if not writer.has(g, x, y):
                    todo.put_nowait((g, x, y))
        if todo.empty():
            return
        self._phase("downloading", "Downloading tiles")
        results: asyncio.Queue = asyncio.Queue(maxsize=1024)
        limit = net.AdaptiveLimit(self.opts.concurrency, self.opts.concurrency, 2)
        hosts = _Hosts(base, fallbacks, lambda b: self._note(f"Switched to {b.split('/gigapans0/')[0]}"))
        session = client.session

        async def worker(k: int) -> None:
            while not todo.empty():
                if k >= limit.limit:
                    await asyncio.sleep(0.25)
                    continue
                try:
                    g, x, y = todo.get_nowait()
                except asyncio.QueueEmpty:
                    return
                try:
                    await self._gate()
                    data = await self._fetch_tile(session, hosts, limit, g, x, y)
                    await results.put((g, x, y, data))
                finally:
                    todo.task_done()

        writer_task = asyncio.create_task(self._writer_loop(results))
        workers = [asyncio.create_task(worker(k)) for k in range(self.opts.concurrency)]
        ticker = asyncio.create_task(self._tick(limit))
        try:
            done, _ = await asyncio.wait([asyncio.ensure_future(todo.join()), *workers],
                                         return_when=asyncio.FIRST_EXCEPTION)
            for t in done:
                if t.exception():
                    raise t.exception()
            await todo.join()
        finally:
            for w in workers:
                w.cancel()
            await asyncio.gather(*workers, return_exceptions=True)
            await results.put(None)
            await writer_task
            ticker.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await ticker
        if self._cancel:
            raise Cancelled()

    async def _tick(self, limit: net.AdaptiveLimit) -> None:
        while True:
            await asyncio.sleep(0.5)
            self.progress.concurrency = limit.limit
            self._emit()

    async def _fetch_tile(self, session: aiohttp.ClientSession, hosts: _Hosts, limit: net.AdaptiveLimit,
                          g: int, x: int, y: int) -> bytes | None:
        delay = 0.5
        not_found = 0
        for attempt in range(self.attempts):
            url = GigaPanClient.tile_url(hosts.current, g, x, y)
            try:
                async with session.get(url) as r:
                    if r.status == 200:
                        data = await r.read()
                        if _valid_jpeg(data):
                            limit.success()
                            hosts.ok()
                            self._rate.add(len(data))
                            self.progress.bytes += len(data)
                            return data
                    elif r.status in (404, 410):
                        not_found += 1
                        if not_found >= 2:
                            return None
                    elif r.status in (429, 503):
                        limit.failure(throttled=True)
                    elif r.status >= 500:
                        limit.failure()
                    else:
                        hosts.bad()
            except (TimeoutError, aiohttp.ClientError, OSError):
                limit.failure()
                hosts.bad()
            self.progress.retries += 1
            if attempt < self.attempts - 1:
                await asyncio.sleep(delay * (0.7 + random.random() * 0.6))
                delay = min(delay * 2, 20)
                await self._gate()
        return None

    async def _writer_loop(self, results: asyncio.Queue) -> None:
        last_checkpoint = time.monotonic()
        finished = False
        while not finished:
            item = await results.get()
            if item is None:
                break
            batch = [item]
            while len(batch) < 256:
                try:
                    nxt = results.get_nowait()
                except asyncio.QueueEmpty:
                    break
                if nxt is None:
                    finished = True
                    break
                batch.append(nxt)
            await asyncio.to_thread(self._write_batch, batch)
            if time.monotonic() - last_checkpoint > 3:
                self._stamp_totals()
                await asyncio.to_thread(self.writer.checkpoint)
                last_checkpoint = time.monotonic()
        self._stamp_totals()
        await asyncio.to_thread(self.writer.checkpoint)

    def _stamp_totals(self) -> None:
        self.writer.extra.update({"elapsed": self.prior_elapsed + time.time() - self.progress.started,
                                  "bytes": self.progress.bytes, "retries": self.progress.retries})

    def _write_batch(self, batch) -> None:
        for g, x, y, data in batch:
            if data is None:
                self._missing.add((g, x, y))
                continue
            try:
                info = jpeg.parse(data)
                try:
                    self.writer.add(g, x, y, data, info)
                except TileMismatch:
                    ref = self.writer.ref(g)
                    img = Image.open(io.BytesIO(data))
                    fixed = encode_like(img, self.writer.ref_jpeg(g), ref.subsampling, ref.ncomp)
                    self.writer.add(g, x, y, fixed)
                    self.progress.normalized += 1
            except (jpeg.JpegError, OSError, ValueError):
                self._missing.add((g, x, y))

    async def _fill_gaps(self, client: GigaPanClient, levels: list[int], base: str) -> None:
        writer = self.writer
        gaps = [(g, x, y) for g in levels for x, y in writer.missing(g)]
        if not gaps:
            return
        self._phase("reconstructing", f"Rebuilding {len(gaps):,} tiles GigaPan didn't serve")
        self._note(f"{len(gaps):,} tiles were missing after retries; trying once more, then rebuilding them "
                   "from the next level up")
        for g in levels:
            if writer.ref(g) is None:
                raise RuntimeError(f"GigaPan returned no tiles at all for zoom level {g}")
        for k, (g, x, y) in enumerate(sorted(gaps), 1):
            await self._gate()
            data = None
            with contextlib.suppress(Exception):
                data = await net.fetch(client.session, client.tile_url(base, g, x, y), attempts=3, ok404=True)
            if _valid_jpeg(data):
                with contextlib.suppress(Exception):
                    await asyncio.to_thread(self._write_batch, [(g, x, y, data)])
                    if writer.has(g, x, y):
                        continue
            img = await self._ancestor(client, base, g, x, y)
            ref = writer.ref(g)
            tile = await asyncio.to_thread(encode_like, img, writer.ref_jpeg(g), ref.subsampling, ref.ncomp)
            await asyncio.to_thread(writer.add, g, x, y, tile)
            self.reconstructed.append((g, x, y))
            self.progress.reconstructed = len(self.reconstructed)
            self.progress.step, self.progress.steps = k, len(gaps)
            self._emit()
        await asyncio.to_thread(writer.checkpoint)
        self._note(f"Rebuilt {len(self.reconstructed):,} tiles from lower zoom levels")

    async def _ancestor(self, client: GigaPanClient, base: str, g: int, x: int, y: int) -> Image.Image:
        writer = self.writer
        for k in range(1, g + 1):
            ag, ax, ay = g - k, x >> k, y >> k
            data = None
            if ag in writer.states and writer.has(ag, ax, ay):
                data = await asyncio.to_thread(writer.read_tile, ag, ax, ay)
            else:
                with contextlib.suppress(Exception):
                    data = await net.fetch(client.session, client.tile_url(base, ag, ax, ay), attempts=3, ok404=True)
            if not _valid_jpeg(data):
                continue
            src = Image.open(io.BytesIO(data)).convert("RGB")
            size = TILE >> k
            if size < 1:
                break
            ox, oy = (x - (ax << k)) * size, (y - (ay << k)) * size
            return src.crop((ox, oy, ox + size, oy + size)).resize((TILE, TILE), Image.LANCZOS)
        return Image.new("RGB", (TILE, TILE), (96, 96, 96))

    # ---- extras ---------------------------------------------------------------------------------
    async def _extras(self, master: Path) -> dict:
        info, opts, item_dir, stem = self.info, self.opts, self.item_dir, self.stem
        result_outputs: list[dict] = [{"kind": "master", "path": master, "width": info.width, "height": info.height}]
        steps = [s for s, on in (("overview", True), ("parts", opts.split != "off"),
                                 ("snapshots", opts.snapshots and bool(info.snapshots))) if on]
        thumb = self.work_dir / "thumbs" / f"{info.id}.jpg"
        # parts from an earlier run with other settings would only confuse
        for old in item_dir.glob(f"{glob_escape(stem)} - part * of *.*"):
            if old.suffix.lower() in (".tif", ".jpg"):
                with contextlib.suppress(OSError):
                    old.unlink()
        for n, step in enumerate(steps, 1):
            await self._gate()
            if step == "overview":
                self._phase("overview", "Making the overview", n, len(steps))
                try:
                    await asyncio.to_thread(outputs.write_thumbnail, master, thumb)
                    if opts.overview:
                        ov = item_dir / f"{stem} - overview.jpg"
                        dims = await asyncio.to_thread(outputs.write_overview, master, ov, opts.overview_px)
                        result_outputs.append({"kind": "overview", "path": ov, **dims})
                except Exception as e:
                    self._note(f"Couldn't make the overview: {e}")
            elif step == "parts":
                plan = outputs.plan_parts(info.width, info.height, opts.split, opts.split_max_mp,
                                          opts.split_overlap,
                                          outputs.JPEG_MAX_SIDE if opts.parts_format == "jpeg" else 1 << 30)
                if not plan:
                    self._note("No split needed: the whole image already fits in one part")
                    continue
                self._phase("parts", f"Writing {len(plan)} parts", n, len(steps))

                def part_progress(i, total, n=n):
                    self.progress.message = f"Writing part {i} of {total}"
                    self._emit()

                parts = await asyncio.to_thread(outputs.write_parts, master, info, stem, item_dir, plan,
                                                opts.parts_format, part_progress)
                result_outputs += parts
                self._note(f"Wrote {len(parts)} parts of up to {max(p.megapixels for p in plan):,.0f} MP")
            elif step == "snapshots":
                self._phase("snapshots", f"Cropping {len(info.snapshots)} snapshots", n, len(steps))
                try:
                    snaps = await asyncio.to_thread(outputs.write_snapshots, master, info, item_dir / "Snapshots",
                                                    info.snapshots)
                    result_outputs += snaps
                except Exception as e:
                    self._note(f"Couldn't crop the snapshots: {e}")
        stats = {
            "tiles": self.progress.tiles_total, "bytes": self.progress.bytes,
            "seconds": round(self.prior_elapsed + time.time() - self.progress.started, 1),
            "retries": self.progress.retries, "reconstructed": [list(t) for t in self.reconstructed],
            "normalized": self.progress.normalized, "host": self.progress.host,
            "pyramid_levels": (self.pyramid.max_level + 1) if (self.pyramid and opts.pyramid) else None,
            "options": opts.to_dict(),
        }
        info_path = item_dir / f"{stem}.json"
        await asyncio.to_thread(outputs.write_info, info_path, info, result_outputs, stats)
        result_outputs.append({"kind": "info", "path": info_path})
        self._phase("done", "Done")
        self.progress.elapsed = stats["seconds"]
        self._note(f"Finished in {stats['seconds']:,.0f} s")
        return {"item_dir": item_dir, "stem": stem, "master": master, "outputs": result_outputs, "stats": stats,
                "thumb": thumb if thumb.exists() else None}
