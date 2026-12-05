import asyncio
import io
import threading
import time

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from grout.config import Settings
from grout.engine import Options
from grout.geometry import tile_path
from grout.server import create_app

from .mockgigapan import MockGigapan, MockGigaPanServer, synthetic_image

SNAPS = [{"id": 5, "name": "Section 104", "bounds": {"xmin": 300, "ymin": 200, "xmax": 700, "ymax": 500}}]


@pytest.fixture(scope="module")
def mock():
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    g = MockGigapan(146504, "Stadium Test", synthetic_image(2600, 700, 4), galleries=[(7, "Games")],
                    snapshots=SNAPS).build()
    g2 = MockGigapan(146378, "Warmup", synthetic_image(600, 300, 8), galleries=[(7, "Games")]).build()
    srv = MockGigaPanServer([g, g2], galleries={7: "Games"})
    asyncio.run_coroutine_threadsafe(srv.start(), loop).result(10)
    yield srv
    asyncio.run_coroutine_threadsafe(srv.stop(), loop).result(10)
    loop.call_soon_threadsafe(loop.stop)


def settings(tmp_path, mock, **kw):
    return Settings(data_dir=tmp_path / "data", output_dir=tmp_path / "out", site=mock.base,
                    tile_hosts=tuple(mock.tile_hosts()),
                    default_options=Options(concurrency=8, split_max_mp=0.4, split_overlap=256), **kw)


def wait_state(client, gid, want=("done", "error"), timeout=60):
    t0 = time.time()
    while time.time() - t0 < timeout:
        it = client.get(f"/api/items/{gid}").json()
        if it["state"] in want:
            return it
        time.sleep(0.1)
    raise AssertionError(f"{gid} stuck in {it['state']}")


def test_full_flow(tmp_path, mock):
    app = create_app(settings(tmp_path, mock))
    with TestClient(app) as c:
        assert c.get("/api/health").json()["ok"]
        cfg = c.get("/api/config").json()
        assert cfg["defaults"]["split"] == "auto"

        r = c.post("/api/resolve", json={"text": "https://www.gigapan.com/gigapans/146504\n"
                                                 "gigapan.com/galleries/7/gigapans nonsense"}).json()["results"]
        assert [x["kind"] for x in r] == ["gigapan", "collection", "error"]
        assert r[0]["name"] == "Stadium Test" and r[0]["tiles_full"] == 33 and r[0]["snapshots"][0]["name"] == "Section 104"
        assert sorted(i["id"] for i in r[1]["items"]) == [146378, 146504]

        items = c.post("/api/items", json={"ids": [146504], "options": {"parts_format": "tiff", "split": "2"}}).json()["items"]
        assert items[0]["state"] in ("queued", "running")
        it = wait_state(c, 146504)
        assert it["state"] == "done", it
        kinds = [o["kind"] for o in it["outputs"]]
        assert kinds.count("master") == 1 and kinds.count("part") >= 2 and "overview" in kinds and "snapshot" in kinds
        assert it["zoom"] is True

        listed = c.get("/api/items").json()["items"]
        assert listed[0]["id"] == 146504 and listed[0]["parts"] >= 2

        v = c.get("/api/items/146504/viewer").json()
        g = mock.gigapans[146504]
        top = g.pyramid.max_level
        assert (v["width"], v["height"], v["top"], v["pyramid"]) == (2600, 700, top, True)
        assert v["maxLevel"] - v["offset"] == top and v["minLevel"] == v["offset"]
        t = c.get(f"/api/items/146504/tiles/{top}/1_1.jpg")
        assert t.status_code == 200 and t.headers["content-type"] == "image/jpeg"
        assert Image.open(io.BytesIO(t.content)).convert("RGB").tobytes() == g.full_tile_image(1, 1).tobytes()
        assert c.get("/api/items/146504/tiles/0/0_0.jpg").status_code == 200
        assert c.get(f"/api/items/146504/tiles/{top}/99_0.jpg").status_code == 404

        crop = c.get("/api/items/146504/crop.jpg?x=10&y=20&w=300&h=200&download=1")
        assert crop.status_code == 200 and "attachment" in crop.headers["content-disposition"]
        assert Image.open(io.BytesIO(crop.content)).size == (300, 200)

        master = next(o for o in it["outputs"] if o["kind"] == "master")
        f = c.get(master["url"])
        assert f.status_code == 200 and len(f.content) == master["size"]
        assert c.get("/api/items/146504/files/../../etc/passwd").status_code == 404
        assert c.get("/api/items/146504/thumb.jpg").status_code == 200

        # remake the extras without parts: old parts disappear
        c.post("/api/items/146504/extras", json={"options": {"split": "off"}})
        it = wait_state(c, 146504)
        folder = tmp_path / "out" / it["dir"]
        assert not list(folder.glob("* - part *"))
        assert [o["kind"] for o in it["outputs"]].count("part") == 0

        assert c.get("/library").headers["content-type"].startswith("text/html")
        assert c.get("/view/146504").status_code == 200

        assert c.delete("/api/items/146504?files=true").json()["ok"]
        assert not folder.exists()
        assert c.get("/api/items/146504").status_code == 404


def test_pause_and_resume(tmp_path, mock):
    mock.delay = 0.25
    try:
        app = create_app(settings(tmp_path, mock))
        with TestClient(app) as c:
            c.post("/api/resolve", json={"text": "146504"})
            c.post("/api/items", json={"ids": [146504], "options": {"split": "off", "snapshots": False}})
            wait_state(c, 146504, ("running",))
            while not c.get("/api/items/146504").json()["progress"].get("tiles_done"):
                time.sleep(0.05)
            it = c.post("/api/items/146504/pause").json()
            assert it["state"] == "paused"
            tm = c.get("/api/items/146504/tilemap").json()
            assert tm["active"] is False
            mock.delay = 0
            c.post("/api/items/146504/resume")
            assert wait_state(c, 146504)["state"] == "done"
    finally:
        mock.delay = 0


def test_previews(tmp_path, mock):
    app = create_app(settings(tmp_path, mock))
    with TestClient(app) as c:
        # before it's saved: stitched from GigaPan's tiles, in fixed widths
        r = c.get("/api/preview/146504.jpg?w=500")
        assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
        im = Image.open(io.BytesIO(r.content))
        assert im.width == 640 and abs(im.width / im.height - 2600 / 700) < 0.05
        assert Image.open(io.BytesIO(c.get("/api/preview/146504.jpg?w=99999").content)).width == 2000
        assert c.get("/api/preview/999999.jpg").status_code == 404

        # once saved: made from the TIFF, without asking GigaPan
        c.post("/api/resolve", json={"text": "146504"})
        c.post("/api/items", json={"ids": [146504], "options": {"split": "off", "snapshots": False}})
        assert wait_state(c, 146504)["state"] == "done"
        tiles_before = sum(mock.hits.values())
        im = Image.open(io.BytesIO(c.get("/api/preview/146504.jpg?w=960").content))
        assert im.width == 960
        assert sum(mock.hits.values()) == tiles_before


def test_password(tmp_path, mock):
    app = create_app(settings(tmp_path, mock, password="hunter2"))
    with TestClient(app) as c:
        assert c.get("/api/health").status_code == 200
        assert c.get("/api/items").status_code == 401
        assert c.post("/api/login", json={"password": "nope"}).status_code == 401
        assert c.post("/api/login", json={"password": "hunter2"}).status_code == 200
        assert c.get("/api/items").status_code == 200


def test_tilemap_while_running(tmp_path, mock):
    mock.delay = 0.02
    try:
        app = create_app(settings(tmp_path, mock))
        with TestClient(app) as c:
            c.post("/api/items", json={"ids": [146378], "options": {"split": "off"}})
            seen = False
            t0 = time.time()
            while time.time() - t0 < 30:
                tm = c.get("/api/items/146378/tilemap").json()
                if tm.get("active") and tm["cols"] == 3:
                    seen = True
                    break
                time.sleep(0.02)
            assert seen
            assert wait_state(c, 146378)["state"] == "done"
    finally:
        mock.delay = 0
    assert tile_path(0, 0, 0) == "r.jpg"
