"""Tiled JPEG TIFF writing and reading, without decoding a single pixel.

The writer streams tiles into the file as they arrive (in any order), remembers where each
one went, and writes the directories at the end. It can checkpoint its index so an interrupted
download resumes where it stopped. Every level of GigaPan's pyramid can be kept: the full
image is the main directory and the smaller levels are reduced-resolution SubIFDs, the standard
layout for pyramidal TIFFs. Files switch to BigTIFF automatically past 4 GB.
"""

from __future__ import annotations

import base64
import json
import os
import struct
from array import array
from dataclasses import dataclass, field
from pathlib import Path

from . import jpeg
from .geometry import Level, Pyramid

# field types
BYTE, ASCII, SHORT, LONG, RATIONAL, UNDEFINED, IFD, LONG8, IFD8 = 1, 2, 3, 4, 5, 7, 13, 16, 18
_SIZE = {BYTE: 1, ASCII: 1, SHORT: 2, LONG: 4, RATIONAL: 8, UNDEFINED: 1, IFD: 4, LONG8: 8, IFD8: 8, 6: 1, 8: 2, 9: 4,
         10: 8, 11: 4, 12: 8}
_FMT = {SHORT: "H", LONG: "I", IFD: "I", LONG8: "Q", IFD8: "Q", BYTE: "B", UNDEFINED: "B", ASCII: "B"}

# tags
NEW_SUBFILE, WIDTH, HEIGHT, BPS, COMPRESSION, PHOTOMETRIC = 254, 256, 257, 258, 259, 262
DOCNAME, DESCRIPTION, SPP, XRES, YRES, PLANAR, RESUNIT = 269, 270, 277, 282, 283, 284, 296
SOFTWARE, DATETIME, ARTIST, TILE_W, TILE_H, TILE_OFF, TILE_COUNT = 305, 306, 315, 322, 323, 324, 325
SUBIFDS, JPEGTABLES, YCBCR_SUB, YCBCR_POS, REF_BW, XMP, COPYRIGHT = 330, 347, 530, 531, 532, 700, 33432

JPEG_COMPRESSION = 7
_INDEX_MAGIC = b"GROUTIDX1\n"
_CLASSIC_LIMIT = 0xFFFF_0000


class TileMismatch(ValueError):
    """The tile can't be stored as-is in this level and has to be re-encoded first."""


@dataclass
class Entry:
    tag: int
    type: int
    values: object  # list of numbers, list of (num, den), bytes, or array


def _pack(e: Entry) -> tuple[bytes, int]:
    v = e.values
    if e.type in (ASCII, BYTE, UNDEFINED):
        data = bytes(v)
        return data, len(data)
    if e.type == RATIONAL:
        flat = [n for pair in v for n in pair]
        return struct.pack(f"<{len(flat)}I", *flat), len(v)
    fmt = _FMT[e.type]
    if isinstance(v, array):
        if v.typecode != fmt:
            v = array(fmt, v)
        return v.tobytes(), len(v)
    return struct.pack(f"<{len(v)}{fmt}", *v), len(v)


def encode_ifd(entries: list[Entry], pos: int, big: bool, next_ifd: int = 0) -> tuple[bytes, int]:
    """Serialize one directory placed at ``pos``; out-of-line values follow it.

    Returns the bytes and the offset (relative to ``pos``) of its next-IFD pointer.
    """
    entries = sorted(entries, key=lambda e: e.tag)
    inline = 8 if big else 4
    head = (8 if big else 2) + len(entries) * (20 if big else 12) + (8 if big else 4)
    table = bytearray(struct.pack("<Q" if big else "<H", len(entries)))
    extra = bytearray()
    base = pos + head
    for e in entries:
        data, count = _pack(e)
        if len(data) <= inline:
            value = data.ljust(inline, b"\0")
        else:
            if (base + len(extra)) % 2:
                extra += b"\0"
            value = struct.pack("<Q" if big else "<I", base + len(extra))
            extra += data
        table += struct.pack("<HHQ" if big else "<HHI", e.tag, e.type, count) + value
    next_rel = len(table)
    table += struct.pack("<Q" if big else "<I", next_ifd)
    return bytes(table) + bytes(extra), next_rel


def _ascii(text: str) -> bytes:
    return text.encode("utf-8", "replace") + b"\0"


@dataclass
class TiffMeta:
    title: str = ""
    description: str = ""
    artist: str = ""
    software: str = ""
    datetime: str | None = None  # "YYYY:MM:DD HH:MM:SS"
    copyright: str = ""
    xmp: bytes | None = None

    def entries(self) -> list[Entry]:
        out = [Entry(XRES, RATIONAL, [(72, 1)]), Entry(YRES, RATIONAL, [(72, 1)]), Entry(RESUNIT, SHORT, [2])]
        for tag, text in ((DOCNAME, self.title), (DESCRIPTION, self.description), (ARTIST, self.artist),
                          (SOFTWARE, self.software), (COPYRIGHT, self.copyright), (DATETIME, self.datetime or "")):
            if text:
                out.append(Entry(tag, ASCII, _ascii(text)))
        if self.xmp:
            out.append(Entry(XMP, BYTE, self.xmp))
        return out


@dataclass
class LevelRef:
    """The JPEG format a level's tiles share."""

    tables: bytes
    ncomp: int
    sampling: tuple[tuple[int, int], ...]
    rgb: bool

    @property
    def photometric(self) -> int:
        return 1 if self.ncomp == 1 else (2 if self.rgb else 6)

    @property
    def subsampling(self) -> tuple[int, int]:
        if self.ncomp != 3:
            return (1, 1)
        (h0, v0), (h1, v1) = self.sampling[0], self.sampling[1]
        return (max(1, h0 // max(1, h1)), max(1, v0 // max(1, v1)))

    def accepts(self, info: jpeg.JpegInfo) -> bool:
        return info.ncomp == self.ncomp and info.sampling == self.sampling and info.is_rgb == self.rgb

    def to_json(self) -> dict:
        return {"tables": base64.b64encode(self.tables).decode(), "ncomp": self.ncomp,
                "sampling": [list(s) for s in self.sampling], "rgb": self.rgb}

    @classmethod
    def from_json(cls, d: dict) -> LevelRef:
        return cls(base64.b64decode(d["tables"]), d["ncomp"], tuple(tuple(s) for s in d["sampling"]), d["rgb"])


def level_entries(level: Level, ref: LevelRef, offsets, counts, big: bool, subfile: int) -> list[Entry]:
    spp = ref.ncomp
    offs = offsets if big else array("I", offsets)
    out = [
        Entry(NEW_SUBFILE, LONG, [subfile]),
        Entry(WIDTH, LONG, [level.width]),
        Entry(HEIGHT, LONG, [level.height]),
        Entry(BPS, SHORT, [8] * spp),
        Entry(COMPRESSION, SHORT, [JPEG_COMPRESSION]),
        Entry(PHOTOMETRIC, SHORT, [ref.photometric]),
        Entry(SPP, SHORT, [spp]),
        Entry(PLANAR, SHORT, [1]),
        Entry(TILE_W, SHORT, [level.tile]),
        Entry(TILE_H, SHORT, [level.tile]),
        Entry(TILE_OFF, LONG8 if big else LONG, offs),
        Entry(TILE_COUNT, LONG, counts),
        Entry(JPEGTABLES, UNDEFINED, jpeg.tables_blob(ref.tables)),
    ]
    if ref.photometric == 6:
        out += [Entry(YCBCR_SUB, SHORT, list(ref.subsampling)), Entry(YCBCR_POS, SHORT, [1]),
                Entry(REF_BW, RATIONAL, [(0, 1), (255, 1), (128, 1), (255, 1), (128, 1), (255, 1)])]
    return out


class _LevelState:
    def __init__(self, level: Level):
        self.level = level
        self.offsets = array("Q", bytes(8 * level.count))
        self.counts = array("I", bytes(4 * level.count))
        self.done = 0
        self.ref: LevelRef | None = None
        self.ref_jpeg: bytes | None = None  # first complete tile, for re-encoding misfits

    def has(self, i: int) -> bool:
        return self.counts[i] != 0


def _write_directories(f, pos: int, big: bool, main: list[Entry], subs: list[list[Entry]]) -> int:
    """Write SubIFDs (chained, largest first) then the main IFD; returns the main IFD offset."""
    sub_offsets: list[int] = []
    prev_next = None
    for entries in subs:
        pos += (-pos) % 8
        data, next_rel = encode_ifd(entries, pos, big)
        f.seek(pos)
        f.write(data)
        if prev_next is not None:
            f.seek(prev_next)
            f.write(struct.pack("<Q" if big else "<I", pos))
        sub_offsets.append(pos)
        prev_next = pos + next_rel
        pos += len(data)
    if sub_offsets:
        main = [*main, Entry(SUBIFDS, IFD8 if big else IFD, sub_offsets)]
    pos += (-pos) % 8
    data, _ = encode_ifd(main, pos, big)
    f.seek(pos)
    f.write(data)
    end = pos + len(data)
    f.seek(0)
    f.write(b"II+\x00" + struct.pack("<HHQ", 8, 0, pos) if big else b"II*\x00" + struct.pack("<I", pos))
    f.truncate(end)
    return pos


class TiledTiffWriter:
    """Appends tiles in arrival order and writes a (pyramidal) tiled TIFF when complete."""

    HEADER = 16  # room for a BigTIFF header, decided at the end

    def __init__(self, path: Path, pyramid: Pyramid, levels: list[int], index_path: Path | None = None,
                 force_bigtiff: bool = False):
        self.path = Path(path)
        self.part = self.path.with_name(self.path.name + ".part")
        self.index_path = Path(index_path) if index_path else None
        self.pyramid = pyramid
        self.levels = sorted(set(levels))
        self.states = {g: _LevelState(pyramid.level(g)) for g in self.levels}
        self.force_bigtiff = force_bigtiff
        self.f = None
        self.end = self.HEADER
        self.extra: dict = {}  # caller's running totals, kept with the index across restarts

    # ---- lifecycle -------------------------------------------------------------------------
    def open(self, resume: bool = True) -> int:
        """Open the partial file, resuming from the index when it matches. Returns tiles on disk."""
        self.part.parent.mkdir(parents=True, exist_ok=True)
        if resume and self.index_path and self.index_path.exists() and self.part.exists():
            try:
                if self._load_index():
                    self.f = open(self.part, "r+b")  # noqa: SIM115 - held for the writer's lifetime
                    self.f.truncate(self.end)
                    self._verify_tail()
                    self.f.seek(self.end)
                    return self.tiles_done
            except (OSError, ValueError, KeyError, json.JSONDecodeError):
                pass
            self.states = {g: _LevelState(self.pyramid.level(g)) for g in self.levels}
        self.f = open(self.part, "w+b")  # noqa: SIM115
        self.f.write(b"\0" * self.HEADER)
        self.end = self.HEADER
        return 0

    def close(self) -> None:
        if self.f:
            self.f.close()
            self.f = None

    @property
    def tiles_done(self) -> int:
        return sum(st.done for st in self.states.values())

    @property
    def tiles_total(self) -> int:
        return sum(st.level.count for st in self.states.values())

    def has(self, level: int, x: int, y: int) -> bool:
        st = self.states[level]
        return st.has(y * st.level.cols + x)

    def missing(self, level: int) -> list[tuple[int, int]]:
        st = self.states[level]
        cols = st.level.cols
        return [(i % cols, i // cols) for i, c in enumerate(st.counts) if not c]

    def done_map(self, level: int) -> bytes:
        """One byte per tile (row-major), 1 when stored."""
        return bytes(map(bool, self.states[level].counts))

    def done_bits(self, level: int) -> bytes:
        """The same map packed eight tiles to a byte, tile i at bit i % 8 of byte i // 8.

        Built from slices and big-int shifts so a 100,000-tile level takes a few milliseconds:
        it is polled while downloads run on the same event loop.
        """
        flags = self.done_map(level)
        flags += bytes(-len(flags) % 8)
        acc = 0
        for k in range(8):
            acc |= int.from_bytes(flags[k::8], "big") << k
        return acc.to_bytes(len(flags) // 8, "big")

    def ref(self, level: int) -> LevelRef | None:
        return self.states[level].ref

    def ref_jpeg(self, level: int) -> bytes | None:
        return self.states[level].ref_jpeg

    def read_tile(self, level: int, x: int, y: int) -> bytes | None:
        """A stored tile as a standalone JPEG."""
        st = self.states[level]
        i = y * st.level.cols + x
        if not st.counts[i]:
            return None
        self.f.flush()
        with open(self.part, "rb") as r:
            r.seek(st.offsets[i])
            data = r.read(st.counts[i])
        return jpeg.standalone(jpeg.tables_blob(st.ref.tables), data)

    # ---- writing ----------------------------------------------------------------------------
    def add(self, level: int, x: int, y: int, data: bytes, info: jpeg.JpegInfo | None = None) -> bool:
        st = self.states[level]
        i = y * st.level.cols + x
        if st.counts[i]:
            return False
        info = info or jpeg.parse(data)
        if (info.width, info.height) != (st.level.tile, st.level.tile) or not info.baseline \
                or info.ncomp not in (1, 3):
            raise TileMismatch(f"tile {level}/{x}/{y} is {info.width}x{info.height}, {info.ncomp} components")
        if st.ref is None:
            st.ref = LevelRef(info.tables, info.ncomp, info.sampling, info.is_rgb)
            st.ref_jpeg = info.full()
        elif not st.ref.accepts(info):
            raise TileMismatch(f"tile {level}/{x}/{y} uses a different JPEG layout")
        payload = info.body if info.tables == st.ref.tables else info.full()
        self.f.write(payload)
        st.offsets[i] = self.end
        st.counts[i] = len(payload)
        st.done += 1
        self.end += len(payload)
        if self.end % 2:
            self.f.write(b"\0")
            self.end += 1
        return True

    def checkpoint(self) -> None:
        if not self.f:
            return
        self.f.flush()
        if not self.index_path:
            return
        header = {
            "width": self.pyramid.width, "height": self.pyramid.height, "max_level": self.pyramid.max_level,
            "levels": self.levels, "end": self.end,
            "refs": {str(g): st.ref.to_json() for g, st in self.states.items() if st.ref},
            "ref_jpeg": {str(g): base64.b64encode(st.ref_jpeg).decode() for g, st in self.states.items()
                         if st.ref_jpeg},
            "extra": self.extra,
        }
        blob = json.dumps(header).encode()
        tmp = self.index_path.with_name(self.index_path.name + ".tmp")
        tmp.parent.mkdir(parents=True, exist_ok=True)
        with open(tmp, "wb") as w:
            w.write(_INDEX_MAGIC + struct.pack("<I", len(blob)) + blob)
            for g in self.levels:
                st = self.states[g]
                w.write(st.offsets.tobytes())
                w.write(st.counts.tobytes())
        os.replace(tmp, self.index_path)

    def _load_index(self) -> bool:
        raw = self.index_path.read_bytes()
        if not raw.startswith(_INDEX_MAGIC):
            return False
        p = len(_INDEX_MAGIC)
        (n,) = struct.unpack("<I", raw[p:p + 4])
        header = json.loads(raw[p + 4:p + 4 + n])
        if (header["width"], header["height"], header["max_level"], header["levels"]) != (
                self.pyramid.width, self.pyramid.height, self.pyramid.max_level, self.levels):
            return False
        if self.part.stat().st_size < header["end"]:
            return False
        p += 4 + n
        for g in self.levels:
            st = self.states[g]
            nb = 8 * st.level.count
            st.offsets = array("Q")
            st.offsets.frombytes(raw[p:p + nb])
            p += nb
            nb = 4 * st.level.count
            st.counts = array("I")
            st.counts.frombytes(raw[p:p + nb])
            p += nb
            st.done = sum(1 for c in st.counts if c)
            if str(g) in header["refs"]:
                st.ref = LevelRef.from_json(header["refs"][str(g)])
            if str(g) in header.get("ref_jpeg", {}):
                st.ref_jpeg = base64.b64decode(header["ref_jpeg"][str(g)])
        self.end = header["end"]
        self.extra = dict(header.get("extra") or {})
        return True

    def _verify_tail(self, window: int = 64 << 20) -> None:
        """After a crash the last tiles written may not have reached the disk; drop bad ones."""
        start = max(self.HEADER, self.end - window)
        for st in self.states.values():
            for i, off in enumerate(st.offsets):
                c = st.counts[i]
                if not c or off < start:
                    continue
                self.f.seek(off)
                head = self.f.read(2)
                self.f.seek(off + c - 2)
                tail = self.f.read(2)
                if head != jpeg.SOI or tail != jpeg.EOI:
                    st.counts[i] = 0
                    st.offsets[i] = 0
                    st.done -= 1

    def finalize(self, meta: TiffMeta | None = None) -> Path:
        """Write the directories, rename the .part file and drop the index."""
        for g, st in self.states.items():
            if st.done != st.level.count:
                raise ValueError(f"level {g} is missing {st.level.count - st.done} tiles")
        top = self.pyramid.max_level
        if top not in self.states:
            raise ValueError("the full-resolution level is required")
        tail_estimate = sum(st.level.count * 12 + 4096 for st in self.states.values()) + 1_000_000
        big = self.force_bigtiff or self.end + tail_estimate > _CLASSIC_LIMIT
        main_st = self.states[top]
        main = level_entries(main_st.level, main_st.ref, main_st.offsets, main_st.counts, big, 0)
        if meta:
            main += meta.entries()
        subs = [level_entries(self.states[g].level, self.states[g].ref, self.states[g].offsets,
                              self.states[g].counts, big, 1)
                for g in sorted((g for g in self.states if g != top), reverse=True)]
        self.f.flush()
        _write_directories(self.f, self.end, big, main, subs)
        self.f.flush()
        os.fsync(self.f.fileno())
        self.close()
        os.replace(self.part, self.path)
        if self.index_path and self.index_path.exists():
            self.index_path.unlink()
        return self.path

    def discard(self) -> None:
        self.close()
        for p in (self.part, self.index_path):
            if p and p.exists():
                p.unlink()


# ---- reading ------------------------------------------------------------------------------------
@dataclass
class TiffLevel:
    width: int
    height: int
    tile_w: int
    tile_h: int
    offsets: array
    counts: array
    jpegtables: bytes | None
    photometric: int
    spp: int
    compression: int
    subsampling: tuple[int, int] = (1, 1)
    tags: dict = field(default_factory=dict)

    @property
    def cols(self) -> int:
        return -(-self.width // self.tile_w)

    @property
    def rows(self) -> int:
        return -(-self.height // self.tile_h)


class TiffFile:
    """Index of a tiled TIFF: the main image and its SubIFD pyramid levels."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.levels: list[TiffLevel] = []
        self.tags: dict = {}
        with open(self.path, "rb") as f:
            head = f.read(16)
            if head[:2] == b"II":
                self.e = "<"
            elif head[:2] == b"MM":
                self.e = ">"
            else:
                raise ValueError("not a TIFF")
            magic = struct.unpack(self.e + "H", head[2:4])[0]
            if magic == 42:
                self.big = False
                first = struct.unpack(self.e + "I", head[4:8])[0]
            elif magic == 43:
                self.big = True
                first = struct.unpack(self.e + "Q", head[8:16])[0]
            else:
                raise ValueError("not a TIFF")
            self.tags = self._ifd(f, first)
            self.levels.append(self._level(self.tags))
            for off in self.tags.get(SUBIFDS, []):
                self.levels.append(self._level(self._ifd(f, off)))
        self.levels.sort(key=lambda lv: -lv.width)
        self._fd: int | None = None

    def _ifd(self, f, pos: int) -> dict:
        e, big = self.e, self.big
        f.seek(pos)
        n = struct.unpack(e + ("Q" if big else "H"), f.read(8 if big else 2))[0]
        raw = f.read(n * (20 if big else 12))
        tags = {}
        inline = 8 if big else 4
        for k in range(n):
            chunk = raw[k * (20 if big else 12):(k + 1) * (20 if big else 12)]
            if big:
                tag, typ, count = struct.unpack(e + "HHQ", chunk[:12])
                val = chunk[12:20]
            else:
                tag, typ, count = struct.unpack(e + "HHI", chunk[:8])
                val = chunk[8:12]
            size = _SIZE.get(typ, 1) * count
            if size > inline:
                (off,) = struct.unpack(e + ("Q" if big else "I"), val)
                here = f.tell()
                f.seek(off)
                val = f.read(size)
                f.seek(here)
            else:
                val = val[:size]
            tags[tag] = self._decode(typ, count, val)
        return tags

    def _decode(self, typ: int, count: int, val: bytes):
        if typ in (ASCII,):
            return val.rstrip(b"\0").decode("utf-8", "replace")
        if typ in (UNDEFINED, BYTE, 6):
            return bytes(val)
        if typ in (RATIONAL, 10):
            nums = struct.unpack(f"{self.e}{2 * count}{'I' if typ == RATIONAL else 'i'}", val)
            return [(nums[i], nums[i + 1]) for i in range(0, len(nums), 2)]
        fmt = {SHORT: "H", LONG: "I", IFD: "I", LONG8: "Q", IFD8: "Q", 8: "h", 9: "i", 11: "f", 12: "d"}.get(typ)
        if fmt is None:
            return bytes(val)
        arr = array(fmt.upper() if fmt in "hi" else fmt)
        if fmt in "hi":
            return list(struct.unpack(f"{self.e}{count}{fmt}", val))
        arr.frombytes(val)
        if self.e == ">":
            arr.byteswap()
        return arr

    @staticmethod
    def _first(v, default=0):
        if v is None:
            return default
        return v[0] if hasattr(v, "__len__") and not isinstance(v, (str, bytes)) else v

    def _level(self, t: dict) -> TiffLevel:
        if TILE_OFF not in t:
            raise ValueError("only tiled TIFFs are supported")
        offs = t[TILE_OFF]
        counts = t[TILE_COUNT]
        offs = offs if isinstance(offs, array) and offs.typecode == "Q" else array("Q", offs)
        counts = counts if isinstance(counts, array) and counts.typecode == "I" else array("I", counts)
        sub = t.get(YCBCR_SUB)
        return TiffLevel(
            width=int(self._first(t[WIDTH])), height=int(self._first(t[HEIGHT])),
            tile_w=int(self._first(t[TILE_W])), tile_h=int(self._first(t[TILE_H])),
            offsets=offs, counts=counts, jpegtables=t.get(JPEGTABLES),
            photometric=int(self._first(t.get(PHOTOMETRIC), 2)), spp=int(self._first(t.get(SPP), 1)),
            compression=int(self._first(t.get(COMPRESSION), 1)),
            subsampling=(int(sub[0]), int(sub[1])) if sub is not None else (2, 2), tags=t,
        )

    @property
    def main(self) -> TiffLevel:
        return self.levels[0]

    def raw_tile(self, level: TiffLevel, x: int, y: int) -> bytes:
        """Thread-safe (positional reads on one descriptor), so the web server can share it."""
        i = y * level.cols + x
        if self._fd is None:
            self._fd = os.open(self.path, os.O_RDONLY)
        return os.pread(self._fd, level.counts[i], level.offsets[i])

    def jpeg_tile(self, level: TiffLevel, x: int, y: int) -> bytes:
        return jpeg.standalone(level.jpegtables, self.raw_tile(level, x, y))

    def close(self) -> None:
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def write_region(src: TiffFile, tx: int, ty: int, cols: int, rows: int, out: Path,
                 meta: TiffMeta | None = None) -> Path:
    """Copy a rectangle of the main level's tiles into a new TIFF (lossless, no pyramid)."""
    lv = src.main
    if lv.compression != JPEG_COMPRESSION:
        raise ValueError("source is not JPEG-compressed")
    cols = min(cols, lv.cols - tx)
    rows = min(rows, lv.rows - ty)
    width = min(cols * lv.tile_w, lv.width - tx * lv.tile_w)
    height = min(rows * lv.tile_h, lv.height - ty * lv.tile_h)
    out = Path(out)
    part = out.with_name(out.name + ".part")
    offsets = array("Q")
    counts = array("I")
    with open(part, "w+b") as f:
        f.write(b"\0" * TiledTiffWriter.HEADER)
        pos = TiledTiffWriter.HEADER
        for y in range(ty, ty + rows):
            for x in range(tx, tx + cols):
                data = src.raw_tile(lv, x, y)
                offsets.append(pos)
                counts.append(len(data))
                f.write(data)
                pos += len(data)
                if pos % 2:
                    f.write(b"\0")
                    pos += 1
        big = pos + len(offsets) * 12 + 1_000_000 > _CLASSIC_LIMIT
        level = Level(0, width, height, cols, rows, lv.tile_w)
        tables = lv.jpegtables[2:-2] if lv.jpegtables else b""
        sampling = ((lv.subsampling[0], lv.subsampling[1]), (1, 1), (1, 1)) if lv.spp == 3 else ((1, 1),)
        ref = LevelRef(tables, lv.spp, sampling, lv.photometric == 2)
        entries = level_entries(level, ref, offsets, counts, big, 0)
        if not lv.jpegtables:
            entries = [e for e in entries if e.tag != JPEGTABLES]
        if meta:
            entries += meta.entries()
        _write_directories(f, pos, big, entries, [])
        f.flush()
        os.fsync(f.fileno())
    os.replace(part, out)
    return out
