"""Run Grout against a mock GigaPan, for trying the UI and taking README screenshots.

    python dev/demo.py                          # synthetic panoramas
    python dev/demo.py --data path/to/GigaPan   # real ones, from a folder Grout saved them in

Starts the mock on a free port and Grout on http://127.0.0.1:8080 with a scratch data folder,
then downloads the panoramas listed in --seed so the library has something in it. The mock's
tile speed can be changed while it runs: GET <mock>/__demo/delay?s=0.5
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import aiohttp  # noqa: E402
import uvicorn  # noqa: E402

from grout.config import Settings  # noqa: E402
from grout.engine import Options  # noqa: E402
from grout.server import create_app  # noqa: E402
from tests.mockgigapan import MockGigapan, MockGigaPanServer, synthetic_image  # noqa: E402

GALLERY = 9001


def load(data: Path | None) -> list[MockGigapan]:
    if not data:
        return [
            MockGigapan(146504, "Stadium at dusk", synthetic_image(9000, 2400, 3), galleries=[(GALLERY, "Demo")]).build(),
            MockGigapan(146378, "Harbor morning", synthetic_image(6000, 1800, 7), galleries=[(GALLERY, "Demo")]).build(),
        ]
    out = []
    for tif in sorted(data.rglob("*.tif")):
        # "<id>.tif" or Grout's own "<name> - GigaPan <id>.tif"; parts and other files are skipped
        m = re.fullmatch(r"(?:.* - GigaPan )?(\d+)", tif.stem)
        meta = tif.with_suffix(".json")
        if not m or not meta.exists():
            continue
        g = MockGigapan.from_tiff(int(m.group(1)), tif, json.loads(meta.read_text())["gigapan"])
        g.galleries = [(GALLERY, "NASA panoramas")]
        out.append(g)
    return sorted(out, key=lambda g: g.id)


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", type=Path)
    ap.add_argument("--seed", default="", help="comma-separated GigaPan IDs to download before serving")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--work", type=Path, help="scratch folder (default: a new temp dir)")
    ap.add_argument("--concurrency", type=int, default=64)
    args = ap.parse_args()

    gigapans = load(args.data)
    mock = MockGigaPanServer(gigapans, galleries={GALLERY: "NASA panoramas" if args.data else "Demo"}, per_page_cap=60)
    base = await mock.start()
    work = args.work or Path(tempfile.mkdtemp(prefix="grout-demo-"))
    if work.exists() and args.work:
        shutil.rmtree(work)
    settings = Settings(data_dir=work / "config", output_dir=work / "GigaPan", site=base,
                        tile_hosts=tuple(mock.tile_hosts()), default_options=Options(concurrency=args.concurrency))
    app = create_app(settings)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=args.port, log_level="warning"))
    serving = asyncio.create_task(server.serve())
    while not server.started:  # noqa: ASYNC110 - uvicorn exposes no event for this
        await asyncio.sleep(0.05)
    print(f"mock GigaPan {base}  ·  Grout http://127.0.0.1:{args.port}  ·  data {work}", flush=True)
    print("ids: " + ", ".join(f"{g.id} ({g.name})" for g in gigapans), flush=True)
    seeds = [int(s) for s in args.seed.split(",") if s.strip()]
    if seeds:
        async with aiohttp.ClientSession() as s:
            for gid in seeds:  # one at a time, so the library order is predictable
                await s.post(f"http://127.0.0.1:{args.port}/api/resolve", json={"text": str(gid)})
                await s.post(f"http://127.0.0.1:{args.port}/api/items", json={"ids": [gid]})
                while True:
                    it = await (await s.get(f"http://127.0.0.1:{args.port}/api/items/{gid}")).json()
                    if it["state"] in ("done", "error"):
                        print(f"seeded {gid}: {it['state']} {it.get('error') or ''}", flush=True)
                        break
                    await asyncio.sleep(0.2)
    print("ready", flush=True)
    await serving


if __name__ == "__main__":
    asyncio.run(main())
