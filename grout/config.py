"""Settings from the environment (Docker/Unraid friendly)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from .engine import Options
from .gigapan import SITE, TILE_HOSTS


def _bool(v: str | None, default: bool) -> bool:
    if v is None or v.strip() == "":
        return default
    return v.strip().lower() in ("1", "true", "yes", "on")


def _int(v: str | None, default: int, lo: int, hi: int) -> int:
    try:
        return max(lo, min(hi, int(str(v).strip())))
    except (TypeError, ValueError):
        return default


def _float(v: str | None, default: float) -> float:
    try:
        return float(str(v).strip())
    except (TypeError, ValueError):
        return default


@dataclass
class Settings:
    data_dir: Path = Path("./data")
    output_dir: Path = Path("./output")
    host: str = "0.0.0.0"
    port: int = 8080
    parallel_jobs: int = 1
    password: str = ""
    notify: str = ""
    public_url: str = ""
    site: str = SITE
    tile_hosts: tuple[str, ...] = TILE_HOSTS
    default_options: Options = field(default_factory=Options)

    @classmethod
    def from_env(cls) -> Settings:
        e = os.environ.get
        defaults = Options.from_dict({
            "concurrency": _int(e("GROUT_CONCURRENCY"), 32, 1, 128),
            "pyramid": _bool(e("GROUT_PYRAMID"), True),
            "split": (e("GROUT_SPLIT") or "auto").strip().lower(),
            "split_max_mp": _float(e("GROUT_SPLIT_MAX_MP"), 330.0),
            "split_overlap": _int(e("GROUT_SPLIT_OVERLAP"), 1280, 0, 8192),
            "parts_format": (e("GROUT_PARTS_FORMAT") or "tiff").strip().lower(),
            "overview": _bool(e("GROUT_OVERVIEW"), True),
            "overview_px": _int(e("GROUT_OVERVIEW_PX"), 4096, 512, 16384),
            "snapshots": _bool(e("GROUT_SNAPSHOTS"), True),
        })
        hosts = tuple(h.strip() for h in (e("GROUT_TILE_HOSTS") or "").split(",") if h.strip()) or TILE_HOSTS
        return cls(
            data_dir=Path(e("GROUT_DATA") or "./data"),
            output_dir=Path(e("GROUT_OUTPUT") or "./output"),
            host=e("GROUT_HOST") or "0.0.0.0",
            port=_int(e("GROUT_PORT"), 8080, 1, 65535),
            parallel_jobs=_int(e("GROUT_PARALLEL_JOBS"), 1, 1, 8),
            password=e("GROUT_PASSWORD") or "",
            notify=e("GROUT_NOTIFY") or "",
            public_url=(e("GROUT_PUBLIC_URL") or "").rstrip("/"),
            site=(e("GROUT_SITE") or SITE).rstrip("/"),
            tile_hosts=hosts,
            default_options=defaults,
        )
