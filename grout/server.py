"""Grout's web app: the API, live progress events, the zoom viewer's tiles and the UI."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import hmac
import json
import logging
import math
import secrets
import shutil
import time
from collections import OrderedDict
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import __version__, jpeg, net, outputs, preview
from .config import Settings
from .engine import Cancelled, Job, Options, Progress
from .geometry import Pyramid, max_level_for
from .gigapan import GigaPanClient, GigapanInfo, NotFound, Ref, parse_ref, split_inputs
from .store import Store
from .tiff import TiffFile

STATIC = Path(__file__).parent / "static"
log = logging.getLogger("grout")
PROGRESS_KEYS = ("phase", "message", "tiles_total", "tiles_done", "full_total", "full_done", "bytes", "rate_tiles",
                 "rate_bytes", "eta", "concurrency", "retries", "reconstructed", "host", "elapsed", "step", "steps")


def _friendly(e: Exception) -> str:
    if isinstance(e, NotFound):
        return str(e)
    if isinstance(e, net.HttpError):
        return f"GigaPan answered {e.status}. Try again in a while."
    if isinstance(e, (OSError,)) and getattr(e, "errno", None) == 28:
        return "The output folder is out of space."
    text = str(e) or e.__class__.__name__
    return text[:400]


# ---- job manager ------------------------------------------------------------------------------------
class Manager:
    def __init__(self, settings: Settings, store: Store):
        self.s = settings
        self.store = store
        self.running: dict[int, tuple[Job, asyncio.Task]] = {}
        self.stop_reason: dict[int, str] = {}
        self.subscribers: set[asyncio.Queue] = set()
        self.infos: dict[int, tuple[float, GigapanInfo]] = {}
        self.auths: dict[int, str] = {}
        self._wake = asyncio.Event()
        self._loop_task: asyncio.Task | None = None
        self._last_progress: dict[int, float] = {}
        self.session = None
        self.tiffs: OrderedDict[int, tuple[float, TiffFile]] = OrderedDict()
        self.preview_locks: dict[int, asyncio.Lock] = {}
        self._warming: set[asyncio.Task] = set()

    @property
    def client(self) -> GigaPanClient:
        return GigaPanClient(self.session, self.s.site, self.s.tile_hosts)

    async def start(self) -> None:
        self.session = net.make_session(8)
        self.store.reset_running()
        self._loop_task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._loop_task:
            self._loop_task.cancel()
        for gid, (job, _task) in list(self.running.items()):
            self.stop_reason[gid] = "pause"
            job.cancel()
        tasks = [t for _, t in self.running.values()]
        if tasks:
            await asyncio.wait(tasks, timeout=10)
        for _, tif in self.tiffs.values():
            tif.close()
        if self.session:
            await self.session.close()

    def wake(self) -> None:
        self._wake.set()

    async def _loop(self) -> None:
        while True:
            while len(self.running) < self.s.parallel_jobs:
                item = self.store.next_queued(exclude=self.running.keys())
                if not item:
                    break
                self._start(item)
            self._wake.clear()
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._wake.wait(), timeout=5)

    def cached_info(self, gid: int) -> GigapanInfo | None:
        hit = self.infos.get(gid)
        return hit[1] if hit and time.time() - hit[0] < 1800 else None

    def _start(self, item: dict) -> None:
        gid = item["id"]
        opts = Options.from_dict(item["options"], self.s.default_options)
        info = self.cached_info(gid)
        job = Job(gid, out_root=self.s.output_dir, work_dir=self.s.data_dir / "work", options=opts,
                  auth=self.auths.get(gid) or item.get("auth"), info=info,
                  on_progress=lambda p: self._on_progress(gid, p), on_info=lambda i: self._on_info(gid, i),
                  site=self.s.site, tile_hosts=self.s.tile_hosts)
        task = asyncio.create_task(self._run(gid, job))
        self.running[gid] = (job, task)
        self.store.update(gid, state="running", error="")
        self.broadcast(gid)

    def _on_info(self, gid: int, info: GigapanInfo) -> None:
        self.infos[gid] = (time.time(), info)
        self.store.update(gid, name=info.name, owner=info.owner, width=info.width, height=info.height,
                          info=info.to_dict())
        self.broadcast(gid)

    def _on_progress(self, gid: int, p: Progress) -> None:
        now = time.monotonic()
        if now - self._last_progress.get(gid, 0) < 0.33 and p.phase == "downloading":
            return
        self._last_progress[gid] = now
        self.store.update(gid, progress=p.to_dict())
        self.broadcast(gid)

    async def _run(self, gid: int, job: Job) -> None:
        try:
            result = await job.run()
        except Cancelled:
            reason = self.stop_reason.pop(gid, "pause")
            if reason != "remove":
                self.store.update(gid, state="paused", progress=job.progress.to_dict())
        except Exception as e:
            log.exception("GigaPan %s failed", gid)
            self.store.update(gid, state="error", error=_friendly(e), progress=job.progress.to_dict())
            await self._notify(gid, failed=True)
        else:
            self.close_tiff(gid)
            outs = await asyncio.to_thread(self._serialize, result["outputs"])
            self.store.update(gid, state="done", outputs=outs, finished=time.time(), progress=job.progress.to_dict(),
                              dir=str(result["item_dir"].relative_to(self.s.output_dir)), error="")
            await self._notify(gid)
        finally:
            self.running.pop(gid, None)
            self.broadcast(gid)
            self.wake()

    def _serialize(self, outs: list[dict]) -> list[dict]:
        res = []
        for o in outs:
            o = dict(o)
            path = Path(o.pop("path"))
            if not path.exists():
                continue
            o["file"] = path.name
            o["rel"] = str(path.relative_to(self.s.output_dir))
            o["size"] = path.stat().st_size
            if o["kind"] == "master":
                with contextlib.suppress(Exception), TiffFile(path) as tif:
                    o["levels"] = len(tif.levels)
            res.append(o)
        return res

    async def _notify(self, gid: int, failed: bool = False) -> None:
        if not self.s.notify:
            return
        item = self.store.get(gid) or {}
        try:
            import apprise
        except ImportError:
            return
        title = f"Grout: {'failed' if failed else 'saved'} {item.get('name') or gid}"
        body = item.get("error") if failed else f"{item.get('width', 0):,} x {item.get('height', 0):,} px is ready."
        if self.s.public_url:
            body += f"\n{self.s.public_url}/item/{gid}"

        def send():
            a = apprise.Apprise()
            for url in self.s.notify.split(","):
                if url.strip():
                    a.add(url.strip())
            a.notify(title=title, body=body)

        with contextlib.suppress(Exception):
            await asyncio.to_thread(send)

    # ---- control ------------------------------------------------------------------------------
    def enqueue(self, gid: int, options: dict | None) -> dict:
        info = self.cached_info(gid)
        existing = self.store.get(gid)
        if existing and existing["state"] == "running":
            return existing
        opts = Options.from_dict(options, self.s.default_options).to_dict()
        item = self.store.add(gid, name=info.name if info else "", owner=info.owner if info else "",
                              width=info.width if info else 0, height=info.height if info else 0, options=opts,
                              info=info.to_dict() if info else None, auth=self.auths.get(gid))
        self.broadcast(gid)
        self.wake()
        return item

    async def pause(self, gid: int) -> None:
        if gid in self.running:
            job, task = self.running[gid]
            self.stop_reason[gid] = "pause"
            job.cancel()
            await asyncio.wait([task], timeout=15)
        else:
            item = self.store.get(gid)
            if item and item["state"] == "queued":
                self.store.update(gid, state="paused")
        self.broadcast(gid)

    async def remove(self, gid: int, files: bool) -> None:
        if gid in self.running:
            job, task = self.running[gid]
            self.stop_reason[gid] = "remove"
            job.cancel()
            await asyncio.wait([task], timeout=15)
        item = self.store.get(gid)
        self.close_tiff(gid)
        partial = self.s.data_dir / "work" / "partial" / f"{gid}.index"
        if partial.exists():
            partial.unlink()
        thumb = self.s.data_dir / "work" / "thumbs" / f"{gid}.jpg"
        if files and thumb.exists():
            thumb.unlink()
        if files and item:
            folder = self.item_folder(item)
            if folder and folder.exists():
                await asyncio.to_thread(shutil.rmtree, folder)
        self.store.delete(gid)
        self.broadcast(gid, removed=True)

    def item_folder(self, item: dict) -> Path | None:
        """The item's own folder, only if it is safely inside the output folder and named for it."""
        rel = item.get("dir")
        if not rel:
            info = item.get("info") or {}
            if not info.get("name"):
                return None
            from .gigapan import safe_name

            rel = f"{safe_name(info['name'])} - GigaPan {item['id']}"
        root = self.s.output_dir.resolve()
        folder = (root / rel).resolve()
        if folder.parent != root or not folder.name.endswith(f"GigaPan {item['id']}"):
            return None
        return folder

    # ---- previews ----------------------------------------------------------------------------
    def preview_path(self, gid: int, width: int) -> Path:
        return self.s.data_dir / "work" / "previews" / f"{gid}-{preview.bucket(width)}.jpg"

    async def preview(self, gid: int, width: int) -> Path:
        path = self.preview_path(gid, width)
        if path.exists():
            return path
        lock = self.preview_locks.setdefault(gid, asyncio.Lock())
        async with lock:
            if path.exists():
                return path
            item = self.store.get(gid)
            master = self.master_path(item) if item and item.get("outputs") else None
            w = preview.bucket(width)
            if master:
                data = await asyncio.to_thread(preview.from_master, master, w)
            else:
                info = self.cached_info(gid)
                if not info and item and (item.get("info") or {}).get("width"):
                    info = GigapanInfo.from_dict(item["info"])
                if not info:
                    info = await self.client.dims(gid)
                data = await preview.from_gigapan(self.client, info, w)
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_bytes(data)
            tmp.replace(path)
            return path

    def warm(self, gid: int, width: int) -> None:
        if self.preview_path(gid, width).exists():
            return

        async def go():
            with contextlib.suppress(Exception):
                await self.preview(gid, width)

        t = asyncio.create_task(go())
        self._warming.add(t)
        t.add_done_callback(self._warming.discard)

    # ---- tiles for the viewer ------------------------------------------------------------------
    def master_path(self, item: dict) -> Path | None:
        for o in item["outputs"]:
            if o.get("kind") == "master":
                p = self.s.output_dir / o["rel"]
                return p if p.exists() else None
        return None

    def tiff(self, item: dict) -> TiffFile:
        gid = item["id"]
        path = self.master_path(item)
        if not path:
            raise HTTPException(404, "The TIFF for this GigaPan isn't there any more.")
        mtime = path.stat().st_mtime
        hit = self.tiffs.get(gid)
        if hit and hit[0] == mtime:
            self.tiffs.move_to_end(gid)
            return hit[1]
        if hit:
            hit[1].close()
        tif = TiffFile(path)
        self.tiffs[gid] = (mtime, tif)
        while len(self.tiffs) > 8:
            _, (_, old) = self.tiffs.popitem(last=False)
            old.close()
        return tif

    def close_tiff(self, gid: int) -> None:
        hit = self.tiffs.pop(gid, None)
        if hit:
            hit[1].close()

    # ---- events -------------------------------------------------------------------------------
    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=200)
        self.subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self.subscribers.discard(q)

    def broadcast(self, gid: int, removed: bool = False) -> None:
        if removed:
            ev = {"type": "removed", "id": gid}
        else:
            item = self.store.get(gid)
            if not item:
                return
            ev = {"type": "item", "item": summary(item, self)}
        for q in list(self.subscribers):
            try:
                q.put_nowait(ev)
            except asyncio.QueueFull:
                pass


# ---- serialization ----------------------------------------------------------------------------------
def summary(item: dict, m: Manager) -> dict:
    prog = item.get("progress") or {}
    outs = item.get("outputs") or []
    master = next((o for o in outs if o.get("kind") == "master"), None)
    info = item.get("info") or {}
    gid = item["id"]
    thumb_file = m.s.data_dir / "work" / "thumbs" / f"{gid}.jpg"
    job = m.running.get(item["id"])
    return {
        "id": item["id"], "name": item["name"] or info.get("name") or f"GigaPan {item['id']}",
        "owner": item["owner"], "width": item["width"], "height": item["height"], "state": item["state"],
        "paused": bool(job and job[0].paused), "error": item["error"], "created": item["created"],
        "finished": item["finished"], "progress": {k: prog.get(k) for k in PROGRESS_KEYS},
        "size": master.get("size") if master else None, "zoom": bool(master and master.get("levels", 1) > 1),
        "parts": sum(1 for o in outs if o.get("kind") == "part"),
        "snapshots": len(info.get("snapshots") or []),
        "thumb": f"/api/items/{gid}/thumb.jpg?v={int(item['updated'])}" if thumb_file.exists()
        else f"/api/preview/{gid}.jpg?w=960",
        "preview": f"/api/preview/{gid}.jpg?w=1400",
    }


def detail(item: dict, m: Manager) -> dict:
    d = summary(item, m)
    gid = item["id"]
    outs = []
    for o in item.get("outputs") or []:
        o = dict(o)
        o["url"] = f"/api/items/{gid}/files/{_quote_path(o['rel'])}"
        outs.append(o)
    d.update({"info": item.get("info") or {}, "options": item.get("options") or {}, "outputs": outs,
              "log": (item.get("progress") or {}).get("log") or [], "dir": item.get("dir")})
    return d


def resolved(info: GigapanInfo, m: Manager) -> dict:
    pyr = Pyramid.for_image(info.width, info.height)
    existing = m.store.get(info.id)
    plan = outputs.plan_parts(info.width, info.height, m.s.default_options.split, m.s.default_options.split_max_mp,
                              m.s.default_options.split_overlap)
    d = info.to_dict()
    d.update({"kind": "gigapan", "thumb": f"/api/preview/{info.id}.jpg?w=1400", "tiles_full": pyr.full.count,
              "tiles_total": pyr.total_tiles, "auto_parts": len(plan), "state": existing["state"] if existing else None,
              "levels_count": pyr.max_level + 1})
    return d


# ---- auth (optional) ---------------------------------------------------------------------------------
class AuthMiddleware:
    OPEN = ("/api/health", "/api/login", "/api/config")

    def __init__(self, app, token: str):
        self.app = app
        self.token = token

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["path"].startswith("/api/") and scope["path"] not in self.OPEN:
            cookie = ""
            for k, v in scope.get("headers", []):
                if k == b"cookie":
                    for part in v.decode("latin-1").split(";"):
                        name, _, val = part.strip().partition("=")
                        if name == "grout_session":
                            cookie = val
            if not hmac.compare_digest(cookie, self.token):
                resp = JSONResponse({"detail": "Sign in to use Grout."}, status_code=401)
                await resp(scope, receive, send)
                return
        await self.app(scope, receive, send)


def _session_token(settings: Settings) -> str:
    salt_file = settings.data_dir / "secret"
    if not salt_file.exists():
        salt_file.parent.mkdir(parents=True, exist_ok=True)
        salt_file.write_text(secrets.token_hex(32))
    salt = salt_file.read_text().strip()
    return hmac.new(salt.encode(), b"grout-session:" + settings.password.encode(), hashlib.sha256).hexdigest()


# ---- app --------------------------------------------------------------------------------------------
class ResolveBody(BaseModel):
    text: str


class EnqueueBody(BaseModel):
    ids: list[int] = []
    options: dict | None = None


class OptionsBody(BaseModel):
    options: dict | None = None


class LoginBody(BaseModel):
    password: str


def create_app(settings: Settings | None = None) -> FastAPI:
    s = settings or Settings.from_env()
    s.output_dir.mkdir(parents=True, exist_ok=True)
    s.data_dir.mkdir(parents=True, exist_ok=True)
    store = Store(s.data_dir / "grout.db")
    manager = Manager(s, store)
    token = _session_token(s) if s.password else ""

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await manager.start()
        yield
        await manager.stop()

    app = FastAPI(title="Grout", version=__version__, docs_url=None, redoc_url=None, openapi_url=None,
                  lifespan=lifespan)
    app.state.manager = manager
    app.state.settings = s
    if s.password:
        app.add_middleware(AuthMiddleware, token=token)

    def item_or_404(gid: int) -> dict:
        item = store.get(gid)
        if not item:
            raise HTTPException(404, "Not in your library.")
        return item

    @app.get("/api/health")
    async def health():
        return {"ok": True, "version": __version__}

    @app.get("/api/config")
    async def config():
        return {"version": __version__, "defaults": s.default_options.to_dict(), "auth": bool(s.password),
                "output": str(s.output_dir), "parallel_jobs": s.parallel_jobs, "preview_safe_mp": outputs.PREVIEW_SAFE_MP}

    @app.post("/api/login")
    async def login(body: LoginBody, request: Request):
        if not s.password or not hmac.compare_digest(body.password.encode(), s.password.encode()):
            await asyncio.sleep(0.8)
            raise HTTPException(401, "That password isn't right.")
        resp = JSONResponse({"ok": True})
        secure = request.headers.get("x-forwarded-proto", request.url.scheme) == "https"
        resp.set_cookie("grout_session", token, httponly=True, samesite="lax", secure=secure, max_age=60 * 60 * 24 * 90)
        return resp

    @app.post("/api/logout")
    async def logout():
        resp = JSONResponse({"ok": True})
        resp.delete_cookie("grout_session")
        return resp

    @app.post("/api/resolve")
    async def resolve(body: ResolveBody):
        tokens = split_inputs(body.text)[:60]
        if not tokens:
            raise HTTPException(400, "Paste a GigaPan link or ID.")
        results = []
        client = manager.client

        async def one(tok: str) -> dict:
            try:
                ref: Ref = parse_ref(tok)
                if ref.kind in ("gallery", "profile"):
                    col = await client.collection(ref)
                    return {"input": tok, "kind": "collection", "type": col.kind, "title": col.title, "url": col.url,
                            "items": [{"id": i.id, "name": i.name, "owner": i.owner,
                                       "thumb": f"/api/preview/{i.id}.jpg?w=480",
                                       "state": (store.get(i.id) or {}).get("state")} for i in col.items]}
                gid = int(ref.value) if ref.kind == "gigapan" else await client.resolve_embed(ref.value)
                if ref.auth:
                    manager.auths[gid] = ref.auth
                info = manager.cached_info(gid) or await client.info(gid, ref.auth)
                manager.infos[gid] = (time.time(), info)
                manager.warm(gid, 1400)
                return {"input": tok, **resolved(info, manager)}
            except ValueError as e:
                return {"input": tok, "kind": "error", "error": str(e)}
            except Exception as e:
                return {"input": tok, "kind": "error", "error": _friendly(e)}

        results = await asyncio.gather(*(one(t) for t in tokens))
        return {"results": results}

    @app.get("/api/items")
    async def items():
        return {"items": [summary(i, manager) for i in store.list()]}

    @app.post("/api/items")
    async def enqueue(body: EnqueueBody):
        if not body.ids:
            raise HTTPException(400, "Nothing to download.")
        out = [summary(manager.enqueue(int(gid), body.options), manager) for gid in body.ids[:500]]
        return {"items": out}

    @app.get("/api/items/{gid}")
    async def item(gid: int):
        return detail(item_or_404(gid), manager)

    @app.post("/api/items/{gid}/pause")
    async def pause(gid: int):
        item_or_404(gid)
        await manager.pause(gid)
        return detail(item_or_404(gid), manager)

    @app.post("/api/items/{gid}/resume")
    async def resume(gid: int):
        item = item_or_404(gid)
        if item["state"] != "running":
            store.update(gid, state="queued", error="", position=time.time())
            manager.broadcast(gid)
            manager.wake()
        return detail(item_or_404(gid), manager)

    @app.post("/api/items/{gid}/extras")
    async def extras(gid: int, body: OptionsBody):
        item = item_or_404(gid)
        if item["state"] == "running":
            raise HTTPException(409, "Wait for the download to finish first.")
        merged = {**(item["options"] or {}), **(body.options or {})}
        manager.enqueue(gid, merged)
        return detail(item_or_404(gid), manager)

    @app.delete("/api/items/{gid}")
    async def delete(gid: int, files: bool = False):
        item_or_404(gid)
        await manager.remove(gid, files)
        return {"ok": True}

    @app.get("/api/items/{gid}/tilemap")
    async def tilemap(gid: int):
        hit = manager.running.get(gid)
        tm = hit[0].tilemap() if hit else None
        if not tm:
            return {"active": False}
        return {"active": True, "cols": tm["cols"], "rows": tm["rows"], "bits": base64.b64encode(tm["bits"]).decode()}

    @app.get("/api/items/{gid}/thumb.jpg")
    async def thumb(gid: int):
        f = s.data_dir / "work" / "thumbs" / f"{gid}.jpg"
        if f.exists():
            return FileResponse(f, media_type="image/jpeg", headers={"Cache-Control": "max-age=86400"})
        item_or_404(gid)
        return RedirectResponse(f"/api/preview/{gid}.jpg?w=960")

    @app.get("/api/preview/{gid}.jpg")
    async def preview_jpg(gid: int, w: int = 960):
        try:
            path = await manager.preview(gid, max(160, min(2400, w)))
        except Exception as e:
            raise HTTPException(404, _friendly(e)) from e
        return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "max-age=604800"})

    @app.get("/api/items/{gid}/viewer")
    def viewer(gid: int):
        item = item_or_404(gid)
        tif = manager.tiff(item)
        w, h = tif.main.width, tif.main.height
        top = max_level_for(w, h)
        pyr = Pyramid.for_image(w, h, top)
        stored = []
        for lv in tif.levels:
            g = next((g for g in range(top, -1, -1) if pyr.level(g).width == lv.width), None)
            if g is not None:
                stored.append(g)
        lowest = top
        while lowest - 1 in stored:
            lowest -= 1
        osd_max = math.ceil(math.log2(max(w, h, 2)))
        info = item.get("info") or {}
        return {"width": w, "height": h, "tileSize": 256, "top": top, "offset": osd_max - top,
                "minLevel": osd_max - top + lowest, "maxLevel": osd_max, "pyramid": lowest == 0,
                "snapshots": info.get("snapshots") or [], "name": item["name"]}

    @app.get("/api/items/{gid}/tiles/{level}/{tile}")
    def tile(gid: int, level: int, tile: str):
        item = item_or_404(gid)
        tif = manager.tiff(item)
        try:
            xs, ys = tile.removesuffix(".jpg").split("_")
            x, y = int(xs), int(ys)
        except ValueError as e:
            raise HTTPException(404) from e
        w = tif.main.width
        top = max_level_for(w, tif.main.height)
        want = Pyramid.for_image(w, tif.main.height, top).level(level).width if 0 <= level <= top else -1
        lv = next((lv for lv in tif.levels if lv.width == want), None)
        if lv is None or not (0 <= x < lv.cols and 0 <= y < lv.rows):
            raise HTTPException(404)
        data = jpeg.standalone(lv.jpegtables, tif.raw_tile(lv, x, y))
        return Response(data, media_type="image/jpeg", headers={"Cache-Control": "public, max-age=31536000, immutable"})

    @app.get("/api/items/{gid}/crop.jpg")
    def crop(gid: int, x: int, y: int, w: int, h: int, download: bool = False):
        item = item_or_404(gid)
        path = manager.master_path(item)
        if not path:
            raise HTTPException(404, "The TIFF for this GigaPan isn't there any more.")
        try:
            data = outputs.crop_jpeg(path, x, y, w, h)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        headers = {"Cache-Control": "no-store"}
        if download:
            name = f"{Path(path).stem} - crop x{x} y{y} {w}x{h}.jpg"
            headers["Content-Disposition"] = f"attachment; filename*=UTF-8''{_quote(name)}"
        return Response(data, media_type="image/jpeg", headers=headers)

    @app.get("/api/items/{gid}/files/{rel:path}")
    def file(gid: int, rel: str):
        item = item_or_404(gid)
        out = next((o for o in item["outputs"] if o.get("rel") == rel), None)
        if not out:
            raise HTTPException(404)
        path = (s.output_dir / rel).resolve()
        if not path.is_relative_to(s.output_dir.resolve()) or not path.exists():
            raise HTTPException(404, "That file isn't there any more.")
        return FileResponse(path, filename=path.name)

    @app.get("/api/items/{gid}/snapshots.zip")
    def snapshots_zip(gid: int):
        import tempfile
        import zipfile

        item = item_or_404(gid)
        crops = [o for o in item["outputs"] if o.get("kind") == "snapshot"]
        files = [(s.output_dir / o["rel"]) for o in crops if (s.output_dir / o["rel"]).exists()]
        if not files:
            raise HTTPException(404, "No snapshot crops saved for this GigaPan.")
        spool = tempfile.SpooledTemporaryFile(max_size=64 << 20)  # noqa: SIM115 - closed by the stream
        with zipfile.ZipFile(spool, "w", zipfile.ZIP_STORED) as z:
            for f in files:
                z.write(f, f.name)
        spool.seek(0)

        def chunks():
            try:
                while block := spool.read(1 << 20):
                    yield block
            finally:
                spool.close()

        name = f"{item['name'] or gid} - snapshots.zip"
        return StreamingResponse(chunks(), media_type="application/zip",
                                 headers={"Content-Disposition": f"attachment; filename*=UTF-8''{_quote(name)}"})

    @app.get("/api/events")
    async def events(request: Request):
        q = manager.subscribe()

        async def stream():
            try:
                yield "retry: 3000\n\n"
                while True:
                    try:
                        ev = await asyncio.wait_for(q.get(), timeout=15)
                    except TimeoutError:
                        if await request.is_disconnected():
                            break
                        yield ": ping\n\n"
                        continue
                    yield f"data: {json.dumps(ev)}\n\n"
            finally:
                manager.unsubscribe(q)

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    index_html = (STATIC / "index.html").read_text().replace("{{version}}", __version__)

    @app.get("/{path:path}", include_in_schema=False)
    async def spa(path: str):
        if path.startswith("api/"):
            raise HTTPException(404)
        if path in ("favicon.ico", "favicon.png"):
            return FileResponse(STATIC / "icons" / "favicon.png")
        if path == "manifest.webmanifest":
            return FileResponse(STATIC / "manifest.webmanifest", media_type="application/manifest+json")
        return HTMLResponse(index_html, headers={"Cache-Control": "no-cache"})

    return app


def _quote_path(rel: str) -> str:
    from urllib.parse import quote

    return quote(rel, safe="/")


def _quote(name: str) -> str:
    from urllib.parse import quote

    return quote(name, safe="")


def run(host: str | None = None, port: int | None = None) -> None:
    import uvicorn

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    s = Settings.from_env()
    log.info("Grout %s: output %s, data %s", __version__, s.output_dir, s.data_dir)
    uvicorn.run(create_app(s), host=host or s.host, port=port or s.port, log_level="warning",
                proxy_headers=True, forwarded_allow_ips="*")
