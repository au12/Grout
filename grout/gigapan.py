"""Everything Grout knows about GigaPan: links, metadata, snapshots, galleries and tile hosts."""

from __future__ import annotations

import asyncio
import html
import json
import re
import unicodedata
from dataclasses import asdict, dataclass, field
from urllib.parse import parse_qs, urlsplit

import aiohttp

from . import net
from .geometry import tile_path

SITE = "https://www.gigapan.com"
TILE_HOSTS = (
    "https://tile{nn}.gigapan.com",
    "http://tile{nn}.gigapan.com",
    "https://tile{nn}.gigapan.org",
    "http://tile{nn}.gigapan.org",
)


class NotFound(Exception):
    pass


# ---- links ----------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Ref:
    kind: str  # gigapan | embed | gallery | profile
    value: str
    auth: str | None = None

    @property
    def gigapan_id(self) -> int | None:
        return int(self.value) if self.kind == "gigapan" else None


def parse_ref(text: str) -> Ref:
    """Understand anything that points at GigaPan: IDs, pages, old share links, embeds,
    gallery and profile pages, even a pasted tile URL."""
    s = (text or "").strip().strip("<>\"'")
    if re.fullmatch(r"#?\d{1,9}", s):
        return Ref("gigapan", str(int(s.lstrip("#"))))
    u = s if "://" in s else "https://" + s
    try:
        p = urlsplit(u)
    except ValueError as e:
        raise ValueError("That doesn't look like a GigaPan link.") from e
    host = (p.hostname or "").lower()
    if not re.fullmatch(r"(?:[a-z0-9-]+\.)*gigapan\.(?:com|org)", host):
        raise ValueError("That doesn't look like a GigaPan link.")
    q = parse_qs(p.query)
    auth = next((q[k][0] for k in ("auth_key", "auth", "key") if q.get(k)), None)
    if auth and not re.fullmatch(r"[A-Za-z0-9]{8,64}", auth):
        auth = None
    path = p.path
    if m := re.search(r"/gigapans0?/(\d+)", path):
        return Ref("gigapan", str(int(m.group(1))), auth)
    if "viewgigapan" in path.lower() and q.get("id") and q["id"][0].isdigit():
        return Ref("gigapan", str(int(q["id"][0])), auth)
    if m := re.search(r"/embeds/([A-Za-z0-9_-]{3,64})", path):
        return Ref("embed", m.group(1))
    if m := re.search(r"/galleries/(\d+)", path):
        return Ref("gallery", m.group(1))
    if m := re.search(r"/profiles/([A-Za-z0-9_.-]{1,64})", path):
        return Ref("profile", m.group(1))
    raise ValueError("That GigaPan link doesn't point at a panorama, gallery or profile.")


def split_inputs(text: str) -> list[str]:
    return [t for t in re.split(r"[\s,;]+", text or "") if t.strip()]


def safe_name(text: str, limit: int = 110) -> str:
    s = unicodedata.normalize("NFC", html.unescape(text or ""))
    s = re.sub(r'[\x00-\x1f<>:"/\\|?*]+', " ", s)
    s = re.sub(r"\s+", " ", s).strip(" .")
    s = s[:limit].rstrip(" .")
    return s or "GigaPan"


# ---- metadata -------------------------------------------------------------------------------------
@dataclass
class Snapshot:
    id: int
    name: str
    description: str
    x0: float
    y0: float
    x1: float
    y1: float
    owner: str = ""
    owner_username: str = ""
    created: str = ""
    views: int = 0

    @property
    def width(self) -> float:
        return self.x1 - self.x0

    @property
    def height(self) -> float:
        return self.y1 - self.y0


@dataclass
class GigapanInfo:
    id: int
    name: str
    width: int
    height: int
    levels: int | None = None
    description: str = ""
    owner: str = ""
    owner_username: str = ""
    uploaded: str | None = None
    taken: str | None = None
    views: int | None = None
    gigapixels: float = 0.0
    tags: list[str] = field(default_factory=list)
    is_private: bool = False
    auth_key: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    projection: str | None = None
    snapshots: list[Snapshot] = field(default_factory=list)
    snapshots_available: int = 0
    galleries: list[dict] = field(default_factory=list)
    tile_server_path: str | None = None

    @property
    def url(self) -> str:
        return f"{SITE}/gigapans/{self.id}"

    @property
    def megapixels(self) -> float:
        return self.width * self.height / 1e6

    def to_dict(self) -> dict:
        d = asdict(self)
        d.pop("auth_key", None)
        d["url"] = self.url
        d["megapixels"] = round(self.megapixels, 1)
        return d

    @classmethod
    def from_dict(cls, d: dict) -> GigapanInfo:
        d = {k: v for k, v in d.items() if k in cls.__dataclass_fields__}
        d["snapshots"] = [Snapshot(**s) for s in d.get("snapshots") or []]
        return cls(**d)


@dataclass
class CollectionItem:
    id: int
    name: str
    owner: str = ""


@dataclass
class Collection:
    kind: str
    key: str
    title: str
    url: str
    items: list[CollectionItem]


def _person(o: dict | None) -> tuple[str, str]:
    if not isinstance(o, dict):
        return "", ""
    full = " ".join(x.strip() for x in (o.get("first_name"), o.get("last_name")) if x and x.strip())
    return full or o.get("username") or "", o.get("username") or ""


def _num(v):
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def parse_snapshot_items(items) -> list[Snapshot]:
    out = []
    for item in items or []:
        try:
            sid, s = item if isinstance(item, list) else (item.get("id"), item)
            b = s.get("bounds") or {}
            owner, username = _person(s.get("owner"))
            out.append(Snapshot(
                id=int(s.get("id", sid)), name=(s.get("name") or "").strip(),
                description=(s.get("description") or "").strip(),
                x0=float(b["xmin"]), y0=float(b["ymin"]), x1=float(b["xmax"]), y1=float(b["ymax"]),
                owner=owner, owner_username=username, created=s.get("created") or "", views=int(s.get("views") or 0),
            ))
        except (KeyError, TypeError, ValueError):
            continue
    return out


def extract_page_object(page: str) -> dict:
    """The ``var gigapan = {...}`` object GigaPan's pages and embeds carry."""
    i = page.find("var gigapan = ")
    if i < 0:
        return {}
    try:
        obj, _ = json.JSONDecoder().raw_decode(page, i + len("var gigapan = "))
    except json.JSONDecodeError:
        return {}
    return obj.get("gigapan", obj) if isinstance(obj, dict) else {}


def parse_page(page: str) -> dict:
    out: dict = {}
    obj = extract_page_object(page)
    if obj:
        out["object"] = obj
    if m := re.search(r"<title>(.*?)</title>", page, re.S):
        title = html.unescape(m.group(1)).strip()
        if title and title.lower() not in ("gigapan", "gigapan - 404 page not found"):
            out["title"] = title
    if m := re.search(r"Taken by\s*</dt>\s*<dd>\s*<a href=\"/profiles/([^\"]+)\">([^<]+)</a>", page, re.S):
        out["owner_username"] = html.unescape(m.group(1))
        out["owner"] = html.unescape(m.group(2)).strip()
    seen = set()
    gal = []
    for gid, name in re.findall(r'href="/galleries/(\d+)/gigapans">([^<]+)</a>', page):
        if gid not in seen:
            seen.add(gid)
            gal.append({"id": int(gid), "name": html.unescape(name).strip()})
    out["galleries"] = gal
    return out


def parse_listing(page: str) -> list[CollectionItem]:
    items = []
    for m in re.finditer(r'class="gigapanBlock"\s+id="gigapan_(\d+)"(.*?)(?=class="gigapanBlock"|$)', page, re.S):
        gid, block = int(m.group(1)), m.group(2)
        name = owner = ""
        if t := re.search(rf'<a href="[^"]*/gigapans/{gid}"[^>]*>([^<]+)</a>', block):
            name = html.unescape(t.group(1)).strip()
        if o := re.search(r'by\s*<a href="/profiles/[^"]+">([^<]+)</a>', block):
            owner = html.unescape(o.group(1)).strip()
        items.append(CollectionItem(gid, name or f"GigaPan {gid}", owner))
    return items


# ---- client ----------------------------------------------------------------------------------------
class GigaPanClient:
    def __init__(self, session: aiohttp.ClientSession, site: str = SITE, tile_hosts=TILE_HOSTS):
        self.session = session
        self.site = site.rstrip("/")
        self.tile_hosts = list(tile_hosts)

    async def _json(self, url: str, ok404: bool = True, attempt_timeout: float = 20.0, attempts: int = 3):
        raw = await net.fetch(self.session, url, ok404=ok404, attempt_timeout=attempt_timeout, attempts=attempts)
        if raw is None:
            return None
        try:
            return json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError):
            return None

    async def _text(self, url: str, ok404: bool = True, attempt_timeout: float = 15.0, attempts: int = 3) -> str | None:
        raw = await net.fetch(self.session, url, ok404=ok404, attempt_timeout=attempt_timeout, attempts=attempts)
        return raw.decode("utf-8", "replace") if raw is not None else None

    async def resolve_embed(self, key: str) -> int:
        page = await self._text(f"{self.site}/embeds/{key}/")
        obj = extract_page_object(page or "")
        if not obj.get("id"):
            raise NotFound(f"Couldn't find the GigaPan behind embed {key}.")
        return int(obj["id"])

    async def info(self, gid: int, auth: str | None = None, snapshots: bool = True) -> GigapanInfo:
        q = f"?auth_key={auth}" if auth else ""
        core_t = asyncio.ensure_future(self._json(f"{self.site}/gigapans/{gid}.json{q}"))
        beta_t = asyncio.ensure_future(self._json(f"{self.site}/beta/gigapans/{gid}.json{q}"))
        # the page only adds the photographer's display name and galleries, so it may not hold things up
        page_t = asyncio.ensure_future(self._text(f"{self.site}/gigapans/{gid}{q}", attempt_timeout=12, attempts=2))
        core, beta, page = await asyncio.gather(core_t, beta_t, page_t, return_exceptions=True)
        core = core if isinstance(core, dict) else {}
        beta = beta if isinstance(beta, dict) else {}
        page_info = parse_page(page) if isinstance(page, str) else {}
        g = core.get("gigapan") or {}
        obj = page_info.get("object") or {}
        width = g.get("width") or beta.get("width") or obj.get("width")
        height = g.get("height") or beta.get("height") or obj.get("height")
        if not width or not height:
            raise NotFound(f"GigaPan {gid} wasn't found, or it's private.")
        owner, username = _person(beta.get("owner"))
        if page_info.get("owner"):
            owner, username = page_info["owner"], page_info.get("owner_username") or username
        is_private = bool(g.get("is_private") or obj.get("is_private"))
        # Only use an auth key the user supplied or the page handed out; never fetch tiles of
        # a private GigaPan without its share key.
        auth_key = auth or obj.get("auth_key") or None
        info = GigapanInfo(
            id=int(gid),
            name=(g.get("name") or beta.get("name") or page_info.get("title") or f"GigaPan {gid}").strip(),
            width=int(width), height=int(height),
            levels=int(g.get("levels") or beta.get("levels") or obj.get("levels") or 0) or None,
            description=(g.get("description") or beta.get("description") or "").strip(),
            owner=owner, owner_username=username,
            uploaded=g.get("created_at") or beta.get("uploaded"), taken=g.get("taken_at") or beta.get("taken"),
            views=g.get("views") or beta.get("views"),
            gigapixels=float(beta.get("gigapixels") or int(width) * int(height) / 1e9),
            tags=[t for t in beta.get("tag_set") or [] if isinstance(t, str)],
            is_private=is_private, auth_key=auth_key,
            latitude=_num(g.get("latitude")), longitude=_num(g.get("longitude")),
            projection=((beta.get("projection") or {}).get("type")),
            galleries=page_info.get("galleries") or [],
            tile_server_path=obj.get("tile_server_path"),
        )
        snap_set = beta.get("snapshot_set") or {}
        info.snapshots_available = int(snap_set.get("available") or 0)
        info.snapshots = parse_snapshot_items(snap_set.get("items"))
        if snapshots and info.snapshots_available > len(info.snapshots):
            info.snapshots = await self.snapshots(gid, info.snapshots_available)
        return info

    async def dims(self, gid: int) -> GigapanInfo:
        """Just enough to fetch tiles (one fast request), e.g. for gallery previews."""
        d = await self._json(f"{self.site}/gigapans/{gid}.json")
        g = (d or {}).get("gigapan") or {}
        if not g.get("width"):
            raise NotFound(f"GigaPan {gid} wasn't found, or it's private.")
        return GigapanInfo(id=int(gid), name=g.get("name") or f"GigaPan {gid}", width=int(g["width"]),
                           height=int(g["height"]), levels=int(g.get("levels") or 0) or None,
                           is_private=bool(g.get("is_private")))

    async def snapshots(self, gid: int, available: int | None = None) -> list[Snapshot]:
        out: dict[int, Snapshot] = {}
        for page in range(1, 200):
            d = await self._json(f"{self.site}/beta/gigapans/{gid}/snapshots/page/{page}/per_page/100/most_recent.json")
            items = parse_snapshot_items((d or {}).get("items"))
            new = [s for s in items if s.id not in out]
            for s in new:
                out[s.id] = s
            total = (d or {}).get("available") or available or 0
            if not new or len(out) >= total:
                break
        return list(out.values())

    async def collection(self, ref: Ref) -> Collection:
        if ref.kind == "gallery":
            url = f"{self.site}/galleries/{ref.value}/gigapans"
            pages = (f"{url}?page={p}&per_page=100" for p in range(1, 101))
        elif ref.kind == "profile":
            url = f"{self.site}/profiles/{ref.value}/gigapans"
            pages = (f"{url}?order=most_recent&page={p}&per_page=60" for p in range(1, 201))
        else:
            raise ValueError("not a gallery or profile")
        items: dict[int, CollectionItem] = {}
        title = ""
        for page_url in pages:
            page = await self._text(page_url)
            if not page:
                break
            if not title:
                if m := re.search(r"<h1>\s*Gallery:\s*(.*?)\s*</h1>", page, re.S):
                    title = html.unescape(m.group(1)).strip()
                elif m := re.search(r'<h1[^>]*>\s*(.*?)\s*</h1>', page, re.S):
                    title = re.sub(r"<[^>]+>", "", html.unescape(m.group(1))).strip()
            new = [i for i in parse_listing(page) if i.id not in items]
            if not new:
                break
            for i in new:
                items[i.id] = i
        if not items:
            raise NotFound("No GigaPans found there.")
        if not title:
            title = f"Gallery {ref.value}" if ref.kind == "gallery" else ref.value
        if ref.kind == "profile" and items and not title.lower().startswith("gigapan"):
            owner = next((i.owner for i in items.values() if i.owner), "")
            title = owner or title
        return Collection(ref.kind, ref.value, title, url, list(items.values()))

    # ---- tiles ----------------------------------------------------------------------------------
    def tile_bases(self, info: GigapanInfo) -> list[str]:
        nn = f"{info.id // 1000:02d}"
        suffix = f"tiles.{info.auth_key}" if info.is_private and info.auth_key else "tiles"
        bases = [f"{h.format(nn=nn)}/gigapans0/{info.id}/{suffix}" for h in self.tile_hosts]
        tsp = (info.tile_server_path or "").rstrip("/")
        if tsp.startswith(("http://", "https://")) and "/gigapans0/" in tsp and not info.is_private:
            for variant in (tsp.replace("http://", "https://", 1), tsp.replace("https://", "http://", 1)):
                if variant not in bases:
                    bases.append(variant)
        return bases

    @staticmethod
    def tile_url(base: str, level: int, x: int, y: int) -> str:
        return f"{base}/{tile_path(level, x, y)}"

    async def probe_base(self, bases: list[str]) -> tuple[str, list[str]]:
        """First base whose top tile is a real JPEG; returns it and the remaining fallbacks."""
        errors = []
        for i, base in enumerate(bases):
            try:
                data = await net.fetch(self.session, f"{base}/r.jpg", attempts=2, ok404=True)
            except Exception as e:
                errors.append(f"{base}: {e}")
                continue
            if data and data[:2] == b"\xff\xd8":
                return base, bases[i + 1:]
            errors.append(f"{base}: no tile")
        raise NotFound("None of GigaPan's tile servers answered for this panorama.\n" + "\n".join(errors))

    async def tile_exists(self, base: str, level: int, x: int = 0, y: int = 0) -> bool:
        try:
            data = await net.fetch(self.session, self.tile_url(base, level, x, y), attempts=2, ok404=True)
        except Exception:
            return False
        return bool(data) and data[:2] == b"\xff\xd8"
