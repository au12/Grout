"""Command line: ``python -m grout download <link>`` and friends."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

from . import __version__, net, outputs
from .config import Settings
from .engine import Job, Options, Progress
from .gigapan import GigaPanClient, parse_ref, split_inputs


def _fmt_bytes(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1000:
            return f"{n:,.0f} {unit}" if unit in ("B", "KB") else f"{n:,.1f} {unit}"
        n /= 1000
    return f"{n:,.1f} PB"


class _Printer:
    def __init__(self):
        self.tty = sys.stderr.isatty()
        self.last = 0.0
        self.last_log = 0

    def __call__(self, p: Progress) -> None:
        for line in p.log[self.last_log:] if len(p.log) >= self.last_log else p.log:
            self._line(line)
        self.last_log = len(p.log)
        now = time.monotonic()
        if p.phase != "downloading" or now - self.last < (0.2 if self.tty else 5):
            return
        self.last = now
        pct = 100 * p.tiles_done / max(1, p.tiles_total)
        eta = f", {p.eta / 60:,.1f} min left" if p.eta else ""
        msg = (f"  {pct:5.1f}%  {p.tiles_done:,}/{p.tiles_total:,} tiles  {p.rate_tiles:,.0f} tiles/s  "
               f"{_fmt_bytes(p.rate_bytes)}/s  x{p.concurrency}{eta}")
        if self.tty:
            sys.stderr.write("\r" + msg.ljust(100))
            sys.stderr.flush()
        else:
            print(msg, file=sys.stderr, flush=True)

    def _line(self, text: str) -> None:
        if self.tty:
            sys.stderr.write("\r" + " " * 100 + "\r")
        print(text, file=sys.stderr, flush=True)


async def _expand(inputs: list[str], site: str) -> list[tuple[int, str | None]]:
    refs = [parse_ref(t) for t in inputs]
    out: list[tuple[int, str | None]] = []
    async with net.make_session(4) as session:
        client = GigaPanClient(session, site)
        for r in refs:
            if r.kind == "gigapan":
                out.append((int(r.value), r.auth))
            elif r.kind == "embed":
                out.append((await client.resolve_embed(r.value), None))
            else:
                col = await client.collection(r)
                print(f"{col.title}: {len(col.items)} GigaPans", file=sys.stderr)
                out += [(i.id, None) for i in col.items]
    return out


async def _download(args) -> int:
    s = Settings.from_env()
    opts = Options.from_dict({
        "pyramid": not args.no_pyramid, "split": args.split, "split_max_mp": args.max_mp,
        "split_overlap": args.overlap, "parts_format": args.parts_format, "overview": not args.no_overview,
        "snapshots": not args.no_snapshots, "concurrency": args.concurrency,
    }, s.default_options)
    out = Path(args.output or s.output_dir)
    work = Path(args.work or (s.data_dir / "work"))
    ids = await _expand(args.links, s.site)
    status = 0
    for gid, auth in ids:
        printer = _Printer()
        job = Job(gid, out_root=out, work_dir=work, options=opts, auth=auth, on_progress=printer,
                  site=s.site, tile_hosts=s.tile_hosts, skip_complete=not args.redo)
        try:
            result = await job.run()
        except KeyboardInterrupt:
            raise
        except Exception as e:
            print(f"\nGigaPan {gid}: {e}", file=sys.stderr)
            status = 1
            continue
        print(file=sys.stderr)
        for o in result["outputs"]:
            p = o.get("path")
            if p and Path(p).exists():
                print(f"{Path(p)}  ({_fmt_bytes(Path(p).stat().st_size)})")
    return status


async def _info(args) -> int:
    s = Settings.from_env()
    async with net.make_session(4) as session:
        client = GigaPanClient(session, s.site)
        for t in args.links:
            r = parse_ref(t)
            if r.kind in ("gallery", "profile"):
                col = await client.collection(r)
                print(json.dumps({"kind": col.kind, "title": col.title,
                                  "items": [vars(i) for i in col.items]}, indent=2, ensure_ascii=False))
                continue
            gid = int(r.value) if r.kind == "gigapan" else await client.resolve_embed(r.value)
            info = await client.info(gid, r.auth)
            print(json.dumps(info.to_dict(), indent=2, ensure_ascii=False))
    return 0


def _split(args) -> int:
    from .gigapan import GigapanInfo
    from .tiff import TiffFile

    master = Path(args.tiff)
    with TiffFile(master) as tif:
        w, h = tif.main.width, tif.main.height
        title = tif.tags.get(269) or master.stem
        artist = tif.tags.get(315) or ""
    plan = outputs.plan_parts(w, h, args.split, args.max_mp, args.overlap,
                              outputs.JPEG_MAX_SIDE if args.parts_format == "jpeg" else 1 << 30)
    if not plan:
        print("No split needed: the image already fits in one part.", file=sys.stderr)
        return 0
    info = GigapanInfo(id=0, name=str(title), width=w, height=h, owner=str(artist))
    parts = outputs.write_parts(master, info, master.stem, master.parent, plan, args.parts_format,
                                lambda i, n: print(f"part {i}/{n}", file=sys.stderr))
    for p in parts:
        print(p["path"])
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="grout", description="Paste a GigaPan link, get the full-resolution image.")
    ap.add_argument("--version", action="version", version=f"Grout {__version__}")
    sub = ap.add_subparsers(dest="cmd")

    sv = sub.add_parser("serve", help="run the web app (default)")
    sv.add_argument("--host", default=None)
    sv.add_argument("--port", type=int, default=None)

    dl = sub.add_parser("download", help="download GigaPans (links, IDs, galleries or profiles)")
    dl.add_argument("links", nargs="+")
    dl.add_argument("-o", "--output", help="output folder (default $GROUT_OUTPUT or ./output)")
    dl.add_argument("--work", help="folder for partial-download indexes")
    dl.add_argument("--split", default=None, help="auto (default), off, N strips, or RxC grid")
    dl.add_argument("--parts-format", choices=["tiff", "jpeg"], default=None)
    dl.add_argument("--max-mp", type=float, default=None, help="megapixels per part (default 330)")
    dl.add_argument("--overlap", type=int, default=None, help="pixels shared by neighbouring parts (default 1280)")
    dl.add_argument("--no-pyramid", action="store_true", help="full resolution only, no zoom levels")
    dl.add_argument("--no-overview", action="store_true")
    dl.add_argument("--no-snapshots", action="store_true")
    dl.add_argument("-j", "--concurrency", type=int, default=None)
    dl.add_argument("--redo", action="store_true", help="remake the extras of GigaPans that are already saved")

    inf = sub.add_parser("info", help="print what GigaPan says about a link")
    inf.add_argument("links", nargs="+")

    sp = sub.add_parser("split", help="cut an existing Grout TIFF into parts")
    sp.add_argument("tiff")
    sp.add_argument("--split", default="auto")
    sp.add_argument("--parts-format", choices=["tiff", "jpeg"], default="tiff")
    sp.add_argument("--max-mp", type=float, default=outputs.PREVIEW_SAFE_MP)
    sp.add_argument("--overlap", type=int, default=1280)

    args = ap.parse_args(argv)
    if args.cmd in (None, "serve"):
        from .server import run

        run(host=getattr(args, "host", None), port=getattr(args, "port", None))
        return 0
    if args.cmd == "download":
        args.links = [t for raw in args.links for t in split_inputs(raw)]
        return asyncio.run(_download(args))
    if args.cmd == "info":
        return asyncio.run(_info(args))
    if args.cmd == "split":
        return _split(args)
    ap.print_help()
    return 2
