"""Just enough JPEG parsing to repack tiles without decoding them.

A tile is split into its tables (DQT/DHT segments) and an abbreviated stream (SOI, frame
header, scan, EOI). When every tile of a level shares the same tables they are stored once in
the TIFF's JPEGTables tag, the way libtiff writes JPEG-compressed TIFFs, and each tile keeps only
its abbreviated stream. Nothing is recompressed, so the pixels are exactly GigaPan's.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass

SOI = b"\xff\xd8"
EOI = b"\xff\xd9"
SOF_MARKERS = frozenset({0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF})
BASELINE = frozenset({0xC0, 0xC1})

# IJG Annex K luminance table in natural order, for quality estimates.
_STD_LUMA = (
    16, 11, 10, 16, 24, 40, 51, 61, 12, 12, 14, 19, 26, 58, 60, 55,
    14, 13, 16, 24, 40, 57, 69, 56, 14, 17, 22, 29, 51, 87, 80, 62,
    18, 22, 37, 56, 68, 109, 103, 77, 24, 35, 55, 64, 81, 104, 113, 92,
    49, 64, 78, 87, 103, 121, 120, 101, 72, 92, 95, 98, 112, 100, 103, 99,
)
_ZIGZAG = (
    0, 1, 8, 16, 9, 2, 3, 10, 17, 24, 32, 25, 18, 11, 4, 5,
    12, 19, 26, 33, 40, 48, 41, 34, 27, 20, 13, 6, 7, 14, 21, 28,
    35, 42, 49, 56, 57, 50, 43, 36, 29, 22, 15, 23, 30, 37, 44, 51,
    58, 59, 52, 45, 38, 31, 39, 46, 53, 60, 61, 54, 47, 55, 62, 63,
)


class JpegError(ValueError):
    """The bytes are not a complete JPEG we can repack."""


@dataclass(frozen=True)
class JpegInfo:
    sof: int
    precision: int
    width: int
    height: int
    components: tuple[tuple[int, int, int, int], ...]  # (id, h, v, quant table)
    tables: bytes  # DQT + DHT segments, in stream order
    body: bytes  # SOI + frame/scan headers + entropy-coded data + EOI, without tables or APPn
    jfif: bool
    adobe_transform: int | None

    @property
    def baseline(self) -> bool:
        return self.sof in BASELINE and self.precision == 8

    @property
    def ncomp(self) -> int:
        return len(self.components)

    @property
    def sampling(self) -> tuple[tuple[int, int], ...]:
        return tuple((h, v) for _, h, v, _ in self.components)

    @property
    def subsampling(self) -> tuple[int, int]:
        """TIFF YCbCrSubSampling for a 3-component image (horizontal, vertical)."""
        if self.ncomp != 3:
            return (1, 1)
        (h0, v0), (h1, v1) = self.sampling[0], self.sampling[1]
        return (max(1, h0 // max(1, h1)), max(1, v0 // max(1, v1)))

    @property
    def is_rgb(self) -> bool:
        """An Adobe 'transform 0' JPEG stores RGB, not YCbCr."""
        return self.ncomp == 3 and self.adobe_transform == 0

    def full(self) -> bytes:
        """A standalone JPEG (tables included, APPn segments dropped)."""
        return SOI + self.tables + self.body[2:]


def parse(data: bytes) -> JpegInfo:
    n = len(data)
    if n < 4 or data[0] != 0xFF or data[1] != 0xD8:
        raise JpegError("not a JPEG (no SOI)")
    i = 2
    tables: list[bytes] = []
    keep: list[bytes] = [SOI]
    sof = precision = width = height = None
    comps: tuple[tuple[int, int, int, int], ...] = ()
    jfif = False
    adobe = None
    while True:
        if i >= n:
            raise JpegError("ran out of data before the scan")
        if data[i] != 0xFF:
            raise JpegError(f"expected a marker at byte {i}")
        j = i
        while j < n and data[j] == 0xFF:
            j += 1
        if j >= n:
            raise JpegError("truncated marker")
        m = data[j]
        if m == 0xD8 or m == 0x01 or 0xD0 <= m <= 0xD7:
            i = j + 1
            continue
        if m == 0xD9:
            raise JpegError("EOI before the scan")
        if j + 3 > n:
            raise JpegError("truncated segment header")
        length = (data[j + 1] << 8) | data[j + 2]
        end = j + 1 + length
        if length < 2 or end > n:
            raise JpegError("truncated segment")
        seg = b"\xff" + data[j:end]
        payload = data[j + 3:end]
        if m in (0xDB, 0xC4):
            tables.append(seg)
        elif 0xE0 <= m <= 0xEF:
            if m == 0xE0 and payload[:5] == b"JFIF\x00":
                jfif = True
            elif m == 0xEE and payload[:5] == b"Adobe" and len(payload) >= 12:
                adobe = payload[11]
        elif m == 0xFE:
            pass
        elif m == 0xDA:
            rest = data[j - 1:]
            k = rest.rfind(EOI)
            if k < 0 or k < len(rest) - 64:
                raise JpegError("truncated scan (no EOI)")
            keep.append(rest[:k + 2])
            break
        else:
            if m in SOF_MARKERS:
                if len(payload) < 6:
                    raise JpegError("short frame header")
                precision = payload[0]
                height, width = struct.unpack(">HH", payload[1:5])
                nf = payload[5]
                if len(payload) < 6 + 3 * nf:
                    raise JpegError("short frame header")
                comps = tuple(
                    (payload[6 + 3 * c], payload[7 + 3 * c] >> 4, payload[7 + 3 * c] & 15, payload[8 + 3 * c])
                    for c in range(nf)
                )
                sof = m
            keep.append(seg)
        i = end
    if sof is None:
        raise JpegError("no frame header")
    return JpegInfo(sof, precision, width, height, comps, b"".join(tables), b"".join(keep), jfif, adobe)


def has_tables(stream: bytes) -> bool:
    """True when a stream carries its own quantization tables (it is a complete JPEG)."""
    i, n = 2, len(stream)
    while i + 4 <= n and stream[i] == 0xFF:
        m = stream[i + 1]
        if m == 0xDB:
            return True
        if m == 0xDA:
            return False
        i += 2 + ((stream[i + 2] << 8) | stream[i + 3])
    return False


def standalone(jpegtables: bytes | None, stream: bytes) -> bytes:
    """Turn a TIFF tile stream back into a JPEG any decoder can open."""
    if not jpegtables or has_tables(stream):
        return stream
    return jpegtables[:-2] + stream[2:]


def tables_blob(tables: bytes) -> bytes:
    """The JPEGTables tag value: an abbreviated table-specification stream."""
    return SOI + tables + EOI


def estimate_quality(tables: bytes) -> int | None:
    """Rough IJG quality of the luminance table (for choosing JPEG output quality)."""
    i, n = 0, len(tables)
    while i + 4 <= n:
        if tables[i] != 0xFF:
            return None
        m = tables[i + 1]
        length = (tables[i + 2] << 8) | tables[i + 3]
        if m == 0xDB:
            p = i + 4
            end = i + 2 + length
            while p < end:
                pq, tq = tables[p] >> 4, tables[p] & 15
                size = 128 if pq else 64
                vals = (struct.unpack(">64H", tables[p + 1:p + 129]) if pq
                        else tuple(tables[p + 1:p + 65]))
                if tq == 0:
                    natural = [0] * 64
                    for k, z in enumerate(_ZIGZAG):
                        natural[z] = vals[k]
                    scale = sum(q * 100.0 / s for q, s in zip(natural, _STD_LUMA, strict=True)) / 64
                    if scale <= 1:
                        return 100
                    q = (200 - scale) / 2 if scale <= 100 else 5000 / scale
                    return max(1, min(100, round(q)))
                p += 1 + size
        i += 2 + length
    return None
