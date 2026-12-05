"""GigaPan pyramid geometry and tile naming.

GigaPan stores every panorama as a quadtree of 256 px JPEG tiles. Level 0 is the whole
image shrunk into one tile; each level doubles the size until the last level is the
full-resolution image, laid out from the top-left corner. Edge tiles are always 256 x 256,
padded past the image's right and bottom edges.

A tile's file name spells its path down the quadtree ("r" followed by one digit per level,
0-3 for which quadrant), split into folders of three characters, exactly like GigaPan's own
viewer (``org.gigapan.seadragon.GigapanTileSource.getTileUrl``).
"""

from __future__ import annotations

from dataclasses import dataclass

TILE = 256


def max_level_for(width: int, height: int, tile: int = TILE) -> int:
    """Deepest level for an image of this size (0 when it fits in a single tile)."""
    longest = max(int(width), int(height), 1)
    level = 0
    while (tile << level) < longest:
        level += 1
    return level


def tile_name(level: int, x: int, y: int) -> str:
    name = ["r"]
    bit = (1 << level) >> 1
    while bit:
        name.append(str((1 if x & bit else 0) + (2 if y & bit else 0)))
        bit >>= 1
    return "".join(name)


def tile_path(level: int, x: int, y: int) -> str:
    """Path of a tile below the ``tiles`` folder, e.g. ``r00/112/232/r001122320.jpg``."""
    name = tile_name(level, x, y)
    dirs = [name[i:i + 3] for i in range(0, len(name) - 3, 3)]
    return "/".join([*dirs, name + ".jpg"])


@dataclass(frozen=True)
class Level:
    index: int
    width: int
    height: int
    cols: int
    rows: int
    tile: int = TILE

    @property
    def count(self) -> int:
        return self.cols * self.rows

    def tiles(self):
        for y in range(self.rows):
            for x in range(self.cols):
                yield x, y


@dataclass(frozen=True)
class Pyramid:
    width: int
    height: int
    max_level: int
    tile: int = TILE

    @classmethod
    def for_image(cls, width: int, height: int, max_level: int | None = None) -> Pyramid:
        """Seadragon's convention (what GigaPan's viewer uses) unless a probed level is given."""
        top = max_level_for(width, height) if max_level is None else int(max_level)
        return cls(int(width), int(height), top)

    def level(self, index: int) -> Level:
        if not 0 <= index <= self.max_level:
            raise ValueError(f"level {index} outside 0..{self.max_level}")
        scale = 1 << (self.max_level - index)
        w = -(-self.width // scale)
        h = -(-self.height // scale)
        return Level(index, w, h, -(-w // self.tile), -(-h // self.tile), self.tile)

    @property
    def full(self) -> Level:
        return self.level(self.max_level)

    @property
    def levels(self) -> list[Level]:
        return [self.level(i) for i in range(self.max_level + 1)]

    def level_at_least(self, width: int) -> Level:
        """Smallest level whose width is at least ``width`` (or the full level)."""
        for lvl in self.levels:
            if lvl.width >= width:
                return lvl
        return self.full

    @property
    def total_tiles(self) -> int:
        return sum(lvl.count for lvl in self.levels)
