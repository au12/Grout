import asyncio
import json

import pytest
import pyvips

from grout import net
from grout.engine import Cancelled, Job, Options
from grout.geometry import tile_path
from grout.gigapan import GigaPanClient, parse_ref
from grout.tiff import TiffFile

from .mockgigapan import MockGigapan, MockGigaPanServer, synthetic_image

SNAPS = [
    {"id": 11, "name": "That's me!", "bounds": {"xmin": 100.5, "ymin": 50, "xmax": 400.2, "ymax": 300}},
    {"id": 12, "name": "Scoreboard", "bounds": {"xmin": 2000, "ymin": 100, "xmax": 2600, "ymax": 700}},
]


@pytest.fixture
async def server():
    g1 = MockGigapan(146504, "ACC Test - Duke vs FSU", synthetic_image(2900, 800, 11),
                     galleries=[(7, "Test Gallery")], snapshots=SNAPS).build()
    g2 = MockGigapan(146378, "First Quarter", synthetic_image(700, 300, 2), galleries=[(7, "Test Gallery")]).build()
    s = MockGigaPanServer([g1, g2], galleries={7: "Test Gallery"}, per_page_cap=1)
    s.embeds["abcDEF123"] = 146504
    await s.start()
    yield s
    await s.stop()


async def test_metadata_collections_embeds(server):
    async with net.make_session(4) as session:
        c = GigaPanClient(session, server.base, server.tile_hosts())
        info = await c.info(146504)
        assert info.name == "ACC Test - Duke vs FSU"
        assert (info.width, info.height, info.levels) == (2900, 800, 5)
        assert info.owner == "Test Owner"
        assert [s.id for s in info.snapshots] == [11, 12]  # second page fetched from the snapshots API
        assert info.galleries == [{"id": 7, "name": "Test Gallery"}]
        col = await c.collection(parse_ref("https://www.gigapan.com/galleries/7/gigapans"))
        assert col.title == "Test Gallery"
        assert sorted(i.id for i in col.items) == [146378, 146504]  # paginated one per page
        prof = await c.collection(parse_ref("gigapan.com/profiles/tester"))
        assert len(prof.items) == 2
        assert await c.resolve_embed("abcDEF123") == 146504
        base, rest = await c.probe_base(c.tile_bases(info))
        assert base.endswith("/hostA146/gigapans0/146504/tiles") and rest


async def test_job_end_to_end(server, tmp_path):
    g = server.gigapans[146504]
    top = g.pyramid.max_level
    server.flaky = {tile_path(top, 1, 1): 3, tile_path(top, 5, 2): 1}
    server.missing = {tile_path(top, 7, 2)}
    opts = Options(split="auto", split_max_mp=0.45, split_overlap=256, concurrency=8)
    events = []
    job = Job(146504, out_root=tmp_path / "out", work_dir=tmp_path / "work", options=opts, site=server.base,
              tile_hosts=server.tile_hosts(dead_first=True), on_progress=lambda p: events.append(p.phase))
    result = await job.run()
    master = result["master"]
    assert master.name == "ACC Test - Duke vs FSU - GigaPan 146504.tif"
    img = pyvips.Image.new_from_file(str(master), access="random", fail_on="warning")
    assert (img.width, img.height) == (2900, 800)
    for x, y in g.pyramid.full.tiles():
        if (x, y) == (7, 2):
            continue
        w, h = min(256, 2900 - x * 256), min(256, 800 - y * 256)
        assert img.crop(x * 256, y * 256, w, h).write_to_memory() == g.full_tile_image(x, y).crop((0, 0, w, h)).tobytes()
    assert job.reconstructed == [(top, 7, 2)]
    # the rebuilt tile is a blurry but faithful upscale of the level above
    rebuilt = img.crop(7 * 256, 2 * 256, 256, 256)
    original = pyvips.Image.new_from_buffer(g.tiles[tile_path(top, 7, 2)], "")
    assert (rebuilt - original).abs().avg() < 12
    with TiffFile(master) as tif:
        assert len(tif.levels) == top + 1  # full pyramid kept
        assert tif.tags[269] == "ACC Test - Duke vs FSU"
        assert b"dc:title" in tif.tags[700]
    parts = [o for o in result["outputs"] if o["kind"] == "part"]
    assert len(parts) >= 2
    for p in parts:
        part = pyvips.Image.new_from_file(str(p["path"]), fail_on="warning")
        assert (part - img.crop(p["x"], p["y"], p["width"], p["height"])).abs().max() == 0
    snaps = [o for o in result["outputs"] if o["kind"] == "snapshot"]
    assert len(snaps) == 2 and all(o["path"].exists() for o in snaps)
    ov = next(o for o in result["outputs"] if o["kind"] == "overview")
    assert ov["path"].exists() and ov["width"] <= 4096
    doc = json.loads(next(o for o in result["outputs"] if o["kind"] == "info")["path"].read_text())
    assert doc["gigapan"]["id"] == 146504 and doc["stats"]["reconstructed"] == [[top, 7, 2]]
    assert result["thumb"] and result["thumb"].exists()
    assert "downloading" in events and events[-1] == "done"
    assert not list((tmp_path / "work" / "partial").glob("*.index"))

    # running again reuses the TIFF and only rebuilds the extras
    again = await Job(146504, out_root=tmp_path / "out", work_dir=tmp_path / "work", options=opts, site=server.base,
                      tile_hosts=server.tile_hosts()).run()
    assert again["master"] == master


async def test_cancel_then_resume(server, tmp_path):
    g = server.gigapans[146504]
    server.delay = 0.05
    opts = Options(split="off", snapshots=False, overview=False, concurrency=4)
    kw = {"out_root": tmp_path / "o", "work_dir": tmp_path / "w", "options": opts, "site": server.base,
          "tile_hosts": server.tile_hosts()}
    job = Job(146504, **kw)
    task = asyncio.create_task(job.run())
    while not (job.writer and job.writer.tiles_done >= 15):  # noqa: ASYNC110
        await asyncio.sleep(0.01)
    job.cancel()
    with pytest.raises(Cancelled):
        await task
    first = sum(server.hits.values())
    assert 15 <= first < g.pyramid.total_tiles
    server.delay = 0
    result = await Job(146504, **kw).run()
    # the second run fetches only what the first didn't save (+1 probe, + tiles in flight at cancel)
    assert sum(server.hits.values()) - first <= g.pyramid.total_tiles - 15 + 1 + 4
    img = pyvips.Image.new_from_file(str(result["master"]), fail_on="warning")
    assert img.crop(0, 0, 256, 256).write_to_memory() == g.full_tile_image(0, 0).tobytes()


async def test_full_resolution_only(server, tmp_path):
    opts = Options(pyramid=False, split="off", snapshots=False, concurrency=6, overview_px=1024)
    result = await Job(146504, out_root=tmp_path, work_dir=tmp_path / "w", options=opts, site=server.base,
                       tile_hosts=server.tile_hosts()).run()
    with TiffFile(result["master"]) as tif:
        assert len(tif.levels) == 2  # full size + the one level the overview needs
    assert any(o["kind"] == "overview" for o in result["outputs"])
