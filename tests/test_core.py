import io
import random

import pytest
import pyvips
from PIL import Image

from grout import jpeg
from grout.geometry import Pyramid, max_level_for, tile_path
from grout.gigapan import parse_listing, parse_page, parse_ref, parse_snapshot_items, safe_name
from grout.outputs import plan_parts
from grout.tiff import TiffFile, TiledTiffWriter, TileMismatch, write_region

from .mockgigapan import MockGigapan, synthetic_image


# ---- geometry ---------------------------------------------------------------------------------
def test_tile_paths_match_gigapan():
    # verified against tile146.gigapan.com for GigaPan 146504 (67,736 x 18,350)
    assert tile_path(0, 0, 0) == "r.jpg"
    assert tile_path(9, 0, 0) == "r00/000/000/r000000000.jpg"
    assert tile_path(9, 100, 30) == "r00/112/232/r001122320.jpg"
    assert tile_path(9, 264, 0) == "r10/000/100/r100001000.jpg"
    assert tile_path(9, 0, 71) == "r00/200/022/r002000222.jpg"
    assert tile_path(9, 264, 71) == "r10/200/122/r102001222.jpg"
    assert tile_path(2, 3, 1) == "r13.jpg"
    assert tile_path(3, 5, 2) == "r12/r121.jpg"


def test_pyramid_geometry():
    p = Pyramid.for_image(67736, 18350)
    assert p.max_level == 9
    assert (p.full.cols, p.full.rows) == (265, 72)
    assert p.full.count == 19080
    assert (p.level(8).width, p.level(8).height) == (33868, 9175)
    assert p.level(0).cols == 1 and p.level(0).rows == 1
    assert max_level_for(256, 100) == 0
    assert max_level_for(257, 100) == 1
    assert max_level_for(65536, 10) == 8
    assert p.level_at_least(4096).width >= 4096


# ---- links ----------------------------------------------------------------------------------------
@pytest.mark.parametrize(("text", "kind", "value"), [
    ("146504", "gigapan", "146504"),
    ("https://www.gigapan.com/gigapans/146504", "gigapan", "146504"),
    ("gigapan.com/gigapans/146504/", "gigapan", "146504"),
    ("http://gigapan.org/gigapans/146504/snapshots/1", "gigapan", "146504"),
    ("https://www.gigapan.com/galleries/11088/gigapans/146504", "gigapan", "146504"),
    ("http://share.gigapan.org/viewGigapan.php?id=6288", "gigapan", "6288"),
    ("https://tile146.gigapan.com/gigapans0/146504/tiles/r.jpg", "gigapan", "146504"),
    ("https://www.gigapan.org/embeds/vkSPpFEdu7c/", "embed", "vkSPpFEdu7c"),
    ("https://www.gigapan.com/galleries/11088/gigapans", "gallery", "11088"),
    ("https://www.gigapan.com/profiles/DISP", "profile", "DISP"),
    ("https://www.gigapan.com/profiles/DISP/gigapans?page=2", "profile", "DISP"),
])
def test_parse_ref(text, kind, value):
    r = parse_ref(text)
    assert (r.kind, r.value) == (kind, value)


@pytest.mark.parametrize("text", ["https://example.com/gigapans/1", "hello", "https://gigapan.com/about"])
def test_parse_ref_rejects(text):
    with pytest.raises(ValueError):
        parse_ref(text)


def test_safe_name():
    assert safe_name('ACC: "Duke" vs FSU / Q2?') == "ACC Duke vs FSU Q2"
    assert safe_name("   ") == "GigaPan"


def test_parse_page_and_listing():
    page = ('<title>ACC Championship - Duke vs FSU - Second Quarter</title><dt>Taken by\n</dt>\n<dd>\n'
            '<a href="/profiles/DISP">Duke Imaging and Spectroscopy Program</a></dd>'
            '<a href="/galleries/11088/gigapans">Duke vs. Florida State</a>'
            '<script>var gigapan = {"gigapan":{"id":146504,"width":67736,"height":18350,"levels":10,'
            '"tile_server_path":"http://tile146.gigapan.org/gigapans0/146504/tiles/"}};</script>')
    info = parse_page(page)
    assert info["title"].startswith("ACC Championship")
    assert info["owner"] == "Duke Imaging and Spectroscopy Program"
    assert info["galleries"] == [{"id": 11088, "name": "Duke vs. Florida State"}]
    assert info["object"]["width"] == 67736
    listing = ('<div class="gigapanBlock" id="gigapan_146378"><ul class="gigaHeader"><li>'
               '<a href="/galleries/11088/gigapans/146378">ACC Championship - First Quarter</a> by '
               '<a href="/profiles/DISP">Duke Imaging</a></li></ul></div>'
               '<div class="gigapanBlock" id="gigapan_146504"><li><a href="/galleries/11088/gigapans/146504">Q2</a>')
    items = parse_listing(listing)
    assert [(i.id, i.name, i.owner) for i in items] == [(146378, "ACC Championship - First Quarter", "Duke Imaging"),
                                                         (146504, "Q2", "")]


def test_parse_snapshots():
    raw = [[473982, {"name": "DUKE ACC 2014", "bounds": {"ymax": 10470.1, "xmax": 5262.87, "ymin": 9594.95,
                                                          "xmin": 3950.11}, "id": 473982, "views": 120,
                     "description": "1", "owner": {"username": "adamu", "first_name": "Adam",
                                                   "last_name": "Underkofler"}, "created": "2015-12-01 11:31:47"}]]
    (s,) = parse_snapshot_items(raw)
    assert s.id == 473982 and s.owner == "Adam Underkofler" and round(s.width) == 1313


# ---- jpeg -----------------------------------------------------------------------------------------
def _jpeg(img, **kw):
    buf = io.BytesIO()
    img.save(buf, "JPEG", **kw)
    return buf.getvalue()


def test_jpeg_split_roundtrip():
    img = synthetic_image(256, 256, 3)
    data = _jpeg(img, quality=85)
    info = jpeg.parse(data)
    assert info.baseline and info.ncomp == 3 and info.sampling == ((2, 2), (1, 1), (1, 1))
    assert info.subsampling == (2, 2)
    assert not jpeg.has_tables(info.body)
    rebuilt = jpeg.standalone(jpeg.tables_blob(info.tables), info.body)
    a = Image.open(io.BytesIO(data)).convert("RGB").tobytes()
    b = Image.open(io.BytesIO(rebuilt)).convert("RGB").tobytes()
    assert a == b
    assert abs(jpeg.estimate_quality(info.tables) - 85) <= 2


def test_jpeg_rejects_truncated():
    data = _jpeg(synthetic_image(256, 256), quality=80)
    with pytest.raises(jpeg.JpegError):
        jpeg.parse(data[: len(data) // 2])
    with pytest.raises(jpeg.JpegError):
        jpeg.parse(b"GIF89a")


# ---- tiff -----------------------------------------------------------------------------------------
@pytest.fixture(scope="module")
def mock():
    return MockGigapan(1234, "Writer Test", synthetic_image(1500, 700, 5)).build()


def _fill(writer, mock, levels, order_seed=7, skip=()):
    jobs = [(g, x, y) for g in levels for x, y in mock.pyramid.level(g).tiles()]
    random.Random(order_seed).shuffle(jobs)
    for g, x, y in jobs:
        if (g, x, y) in skip:
            continue
        writer.add(g, x, y, mock.tiles[tile_path(g, x, y)])


def _vips_equal_full(path, mock):
    img = pyvips.Image.new_from_file(str(path), access="random", fail_on="warning")
    assert (img.width, img.height) == (mock.width, mock.height)
    lv = mock.pyramid.full
    for x, y in lv.tiles():
        w, h = min(256, mock.width - x * 256), min(256, mock.height - y * 256)
        got = img.crop(x * 256, y * 256, w, h).write_to_memory()
        want = mock.full_tile_image(x, y).crop((0, 0, w, h)).tobytes()
        assert got == want, (x, y)
    return img


@pytest.mark.parametrize("big", [False, True])
def test_tiff_writer_pyramid(tmp_path, mock, big):
    top = mock.pyramid.max_level
    levels = list(range(top + 1))
    w = TiledTiffWriter(tmp_path / "out.tif", mock.pyramid, levels, tmp_path / "idx", force_bigtiff=big)
    w.open()
    _fill(w, mock, levels)
    path = w.finalize()
    assert path.exists() and not (tmp_path / "out.tif.part").exists()
    _vips_equal_full(path, mock)
    tif = TiffFile(path)
    assert tif.big is big
    assert [lv.width for lv in tif.levels] == [mock.pyramid.level(g).width for g in reversed(levels)]
    # every reduced level decodes through libvips' SubIFD support
    for k in range(1, len(levels)):
        sub = pyvips.Image.new_from_file(str(path), subifd=k - 1, fail_on="warning")
        assert sub.width == mock.pyramid.level(top - k).width
        sub.avg()
    tif.close()


def test_tiff_resume(tmp_path, mock):
    top = mock.pyramid.max_level
    levels = [top]
    tiles = list(mock.pyramid.full.tiles())
    first = tiles[: len(tiles) // 2]
    w = TiledTiffWriter(tmp_path / "r.tif", mock.pyramid, levels, tmp_path / "r.idx")
    w.open()
    for x, y in first:
        w.add(top, x, y, mock.tiles[tile_path(top, x, y)])
    w.checkpoint()
    w.f.write(b"garbage that never made it into the index")
    w.close()  # simulated crash
    w2 = TiledTiffWriter(tmp_path / "r.tif", mock.pyramid, levels, tmp_path / "r.idx")
    assert w2.open() == len(first)
    # the packed tilemap the UI polls: tile i at bit i % 8 of byte i // 8, row-major
    lv = mock.pyramid.full
    bits = w2.done_bits(top)
    assert len(bits) == (lv.count + 7) // 8
    done = {(x, y) for x, y in first}
    for i in range(lv.count):
        assert bool(bits[i >> 3] & (1 << (i & 7))) == ((i % lv.cols, i // lv.cols) in done)
    for x, y in tiles:
        if not w2.has(top, x, y):
            w2.add(top, x, y, mock.tiles[tile_path(top, x, y)])
    _vips_equal_full(w2.finalize(), mock)


def test_tiff_mixed_tables_and_mismatch(tmp_path):
    odd = {tile_path(2, 1, 0): {"quality": 60}, tile_path(2, 2, 1): {"quality": 85, "subsampling": 0}}
    m = MockGigapan(77, "Odd", synthetic_image(900, 500, 9), odd_tiles=odd).build()
    top = m.pyramid.max_level
    w = TiledTiffWriter(tmp_path / "m.tif", m.pyramid, [top])
    w.open()
    with pytest.raises(TileMismatch):
        # write the 4:4:4 tile right after the first one fixes the reference
        w.add(top, 0, 0, m.tiles[tile_path(top, 0, 0)])
        w.add(top, 2, 1, m.tiles[tile_path(top, 2, 1)])
    for x, y in m.pyramid.full.tiles():
        if not w.has(top, x, y) and (x, y) != (2, 1):
            w.add(top, x, y, m.tiles[tile_path(top, x, y)])
    from grout.engine import encode_like

    ref = w.ref(top)
    fixed = encode_like(Image.open(io.BytesIO(m.tiles[tile_path(top, 2, 1)])), w.ref_jpeg(top), ref.subsampling, 3)
    w.add(top, 2, 1, fixed)
    path = w.finalize()
    img = pyvips.Image.new_from_file(str(path), fail_on="warning")
    assert img.avg() > 0
    # the quality-60 tile kept its own tables and decodes exactly
    got = img.crop(256, 0, 256, 256).write_to_memory()
    assert got == m.full_tile_image(1, 0).tobytes()


def test_write_region_is_lossless(tmp_path, mock):
    top = mock.pyramid.max_level
    w = TiledTiffWriter(tmp_path / "s.tif", mock.pyramid, [top])
    w.open()
    _fill(w, mock, [top])
    src = TiffFile(w.finalize())
    out = write_region(src, 2, 1, 3, 5, tmp_path / "part.tif")
    part = pyvips.Image.new_from_file(str(out), fail_on="warning")
    assert (part.width, part.height) == (min(3 * 256, mock.width - 512), mock.height - 256)
    whole = pyvips.Image.new_from_file(str(src.path))
    diff = (part - whole.crop(512, 256, part.width, part.height)).abs().max()
    assert diff == 0


# ---- split planning ------------------------------------------------------------------------------
def test_plan_parts_auto_matches_hand_split():
    plan = plan_parts(67736, 18350, "auto", 330, 1280)
    assert [(p.x, p.width) for p in plan] == [(0, 17920), (16640, 17920), (33280, 17920), (49920, 17816)]
    assert all(p.height == 18350 for p in plan)


def test_plan_parts_variants():
    assert plan_parts(10000, 5000, "auto", 330) == []
    assert plan_parts(10000, 5000, "off") == []
    grid = plan_parts(40000, 30000, "2x3", 330, 1024)
    assert len(grid) == 6 and grid[-1].x + grid[-1].width == 40000 and grid[-1].y + grid[-1].height == 30000
    tall = plan_parts(5000, 60000, "3", 330, 1024)
    assert len(tall) == 3 and all(p.width == 5000 for p in tall)
    big = plan_parts(100000, 80000, "auto", 330, 1280)
    assert all(p.megapixels <= 330 for p in big)
    covered = {(p.x, p.y) for p in big}
    assert (0, 0) in covered and max(p.x + p.width for p in big) == 100000
