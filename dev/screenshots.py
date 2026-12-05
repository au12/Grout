"""Take the README screenshots.

    python dev/screenshots.py --data path/to/GigaPan [--out docs/images] [--only desktop-download,...]

Starts dev/demo.py on the panoramas in --data, drives the UI with Playwright and saves desktop
(1440 x 960) and phone (390 x 844) JPEGs. The README uses five NASA GigaPans (public domain) saved
with Grout:

    python -m grout download 25576 91673 110926 125627 182795 -o path/to/GigaPan

Needs Playwright (`pip install playwright`) and Chrome or Chromium (`playwright install chromium`,
or pass --chrome).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

from PIL import Image
from playwright.sync_api import Page, sync_playwright

ROOT = Path(__file__).resolve().parents[1]

DESKTOP = {"viewport": {"width": 1440, "height": 960}, "device_scale_factor": 2}
PHONE = {"viewport": {"width": 390, "height": 844}, "device_scale_factor": 3, "is_mobile": True, "has_touch": True}
SAVE_WIDTH = {"desktop": 2160, "mobile": 780}  # 1.5x and 2x

SEED = (91673, 110926)  # in the library before the shots; more are added while they're taken
LOOKUP = 25576  # big enough that auto makes Preview parts, and it has a snapshot
DOWNLOAD = 182795  # downloaded (again) while the download shots are taken
ITEM = 91673
SNAPSHOT = 333918  # "Interesting erosion pattern", on ITEM
GALLERY = "https://www.gigapan.com/galleries/9001/gigapans"
REAL_SPEED = 0.15  # seconds per tile at the mock; 64 requests at once gives GigaPan's ~430 tiles/s

SHOTS = ("desktop-lookup", "mobile-lookup", "desktop-download", "mobile-download", "desktop-item", "mobile-item",
         "desktop-viewer", "mobile-viewer", "desktop-library", "desktop-gallery")


class Demo:
    """dev/demo.py in a subprocess."""

    def __init__(self, data: Path, port: int):
        self.work = Path(tempfile.mkdtemp(prefix="grout-shots-"))
        self.proc = subprocess.Popen(
            [sys.executable, str(ROOT / "dev" / "demo.py"), "--data", str(data), "--port", str(port),
             "--work", str(self.work), "--seed", ",".join(map(str, SEED))],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, cwd=ROOT,
        )
        self.base = f"http://127.0.0.1:{port}"
        self.mock = ""
        for line in self.proc.stdout:
            print("  demo:", line.rstrip())
            if m := re.match(r"mock GigaPan (\S+)", line):
                self.mock = m.group(1)
            if line.startswith("ready"):
                break
        else:
            raise SystemExit("dev/demo.py stopped before it was ready")
        threading.Thread(target=lambda: [None for _ in self.proc.stdout], daemon=True).start()

    def api(self, path: str, method: str = "GET", body: dict | None = None):
        req = urllib.request.Request(self.base + path, method=method, data=json.dumps(body).encode() if body else None,
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read() or b"null")

    def delay(self, seconds: float) -> None:
        urllib.request.urlopen(f"{self.mock}/__demo/delay?s={seconds}", timeout=10).read()

    def forget(self, gid: int) -> None:
        """Remove a GigaPan and its files, so it can be downloaded again."""
        try:
            self.api(f"/api/items/{gid}?files=true", method="DELETE")
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise

    def ensure_saved(self, gid: int) -> None:
        if not any(i["id"] == gid and i["state"] == "done" for i in self.api("/api/items")["items"]):
            self.delay(0)
            self.api("/api/resolve", method="POST", body={"text": str(gid)})
            self.api("/api/items", method="POST", body={"ids": [gid]})
            self.wait_done(gid)

    def wait_done(self, gid: int, timeout: float = 300) -> None:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            it = self.api(f"/api/items/{gid}")
            if it["state"] in ("done", "error"):
                if it["state"] == "error":
                    raise SystemExit(f"{gid} failed: {it.get('error')}")
                return
            time.sleep(0.3)
        raise SystemExit(f"{gid} didn't finish")

    def close(self) -> None:
        self.proc.terminate()
        self.proc.wait(10)
        shutil.rmtree(self.work, ignore_errors=True)


def settle(page: Page, ms: int = 600) -> None:
    page.evaluate("document.fonts.ready")
    page.wait_for_function(  # lazy images below the fold never load, so only the visible ones count
        """Array.from(document.images)
             .filter((i) => i.loading !== "lazy" || i.getBoundingClientRect().top < innerHeight)
             .every((i) => i.complete)""",
        timeout=30000,
    )
    page.wait_for_timeout(ms)


def shoot(page: Page, out: Path, name: str) -> None:
    raw = out / f".{name}.png"
    page.screenshot(path=str(raw))
    img = Image.open(raw).convert("RGB")
    w = SAVE_WIDTH[name.split("-")[0]]
    img = img.resize((w, round(img.height * w / img.width)), Image.LANCZOS)
    img.save(out / f"{name}.jpg", quality=84, optimize=True, progressive=True)
    raw.unlink()
    print(f"  {name}.jpg  {img.width}x{img.height}  {(out / f'{name}.jpg').stat().st_size // 1024} KB")


def paste_under_bar(page: Page) -> None:
    """Scroll the home page so the paste box sits just under the top bar."""
    page.evaluate("""() => {
      const bar = document.querySelector('.bar').offsetHeight;
      const y = document.querySelector('#paste-form').getBoundingClientRect().top + scrollY;
      window.scrollTo(0, Math.max(0, y - bar - 16));
    }""")
    page.wait_for_timeout(250)


def look_up(page: Page, demo: Demo, text: str, wait_for: str) -> None:
    page.goto(demo.base + "/")
    page.fill("#paste", text)
    page.click("#lookup")
    page.wait_for_selector(wait_for, timeout=60000)
    settle(page)


MOSAIC_FILL = """(lo) => {
  const m = document.querySelector('.sheet')?.mosaic?.mosaic;
  if (!m || !m.bits || !m.img) return false;
  let n = 0;
  for (const b of m.bits) for (let x = b; x; x >>= 1) n += x & 1;
  const f = n / (m.cols * m.rows);
  return f >= lo ? f : false;
}"""


def download_shot(page: Page, demo: Demo, out: Path, name: str, lo: float = 0.4, hi: float = 0.7) -> None:
    """Start DOWNLOAD from the home page and shoot once the mosaic is between lo and hi full."""
    for attempt in range(8):
        demo.forget(DOWNLOAD)
        demo.delay(0)
        look_up(page, demo, f"https://www.gigapan.com/gigapans/{DOWNLOAD}", ".sheet .strip img")
        paste_under_bar(page)
        demo.delay(REAL_SPEED)
        page.evaluate("document.querySelector('[data-act=download]').click()")  # no scrolling to it
        page.wait_for_selector(".sheet canvas")
        paste_under_bar(page)  # the options fold away once it starts
        fill = page.wait_for_function(MOSAIC_FILL, arg=lo, polling=20, timeout=120000).json_value()
        page.evaluate("""() => {  // the "Added … to the queue" toast
          const t = document.querySelector('#toast');
          if (t) { t.style.transition = 'none'; t.classList.remove('show'); }
        }""")
        shoot(page, out, name)
        if fill <= hi:
            break
        print(f"  mosaic was {fill:.0%} full, again ({attempt + 1})")
    demo.delay(0)
    demo.wait_done(DOWNLOAD)


def run(demo: Demo, out: Path, only: set[str], chrome: str | None) -> None:
    want = lambda n: not only or n in only  # noqa: E731
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=chrome, args=["--no-sandbox"] if os.geteuid() == 0 else [])
        desk = browser.new_context(**DESKTOP, color_scheme="dark").new_page()
        phone = browser.new_context(**PHONE, color_scheme="dark").new_page()
        for pg in (desk, phone):
            pg.on("pageerror", lambda e: print("  page error:", e))

        demo.forget(LOOKUP)
        for pg, name in ((desk, "desktop-lookup"), (phone, "mobile-lookup")):
            if want(name):
                look_up(pg, demo, f"https://www.gigapan.com/gigapans/{LOOKUP}", ".sheet .strip img")
                paste_under_bar(pg)
                shoot(pg, out, name)

        for pg, name in ((desk, "desktop-download"), (phone, "mobile-download")):
            if want(name):
                download_shot(pg, demo, out, name)
        demo.ensure_saved(DOWNLOAD)  # the library and gallery shots expect it

        for pg, name in ((desk, "desktop-item"), (phone, "mobile-item")):
            if want(name):
                pg.goto(f"{demo.base}/item/{ITEM}")
                pg.wait_for_selector(".item .hero-strip img")
                settle(pg)
                shoot(pg, out, name)

        for pg, name in ((desk, "desktop-viewer"), (phone, "mobile-viewer")):
            if want(name):
                pg.goto(f"{demo.base}/view/{ITEM}#snap-{SNAPSHOT}")
                pg.wait_for_selector(".vsnap", state="attached", timeout=30000)
                pg.wait_for_timeout(1500)  # the fly-to
                pg.wait_for_load_state("networkidle")
                pg.wait_for_timeout(800)
                shoot(pg, out, name)

        # the last pair is a little shorter, so the library ends inside its second panorama
        desk.set_viewport_size({"width": 1440, "height": 900})
        if want("desktop-library"):
            desk.goto(f"{demo.base}/library")
            desk.wait_for_selector(".pano img")
            settle(desk)
            shoot(desk, out, "desktop-library")

        if want("desktop-gallery"):
            look_up(desk, demo, GALLERY, ".picker img")
            paste_under_bar(desk)
            settle(desk)
            shoot(desk, out, "desktop-gallery")

        browser.close()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--data", type=Path, required=True, help="folder with the demo GigaPans saved by Grout")
    ap.add_argument("--out", type=Path, default=ROOT / "docs" / "images")
    ap.add_argument("--only", default="", help=f"comma-separated: {', '.join(SHOTS)}")
    ap.add_argument("--port", type=int, default=8099)
    ap.add_argument("--chrome", default=shutil.which("google-chrome") or shutil.which("chromium"),
                    help="Chrome or Chromium to use (default: one on PATH, else Playwright's own)")
    args = ap.parse_args()
    only = {s.strip() for s in args.only.split(",") if s.strip()}
    if unknown := only - set(SHOTS):
        raise SystemExit(f"unknown shots: {', '.join(sorted(unknown))}")
    args.out.mkdir(parents=True, exist_ok=True)
    demo = Demo(args.data, args.port)
    try:
        run(demo, args.out, only, args.chrome)
    finally:
        demo.close()


if __name__ == "__main__":
    main()
