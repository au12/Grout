<p align="center">
  <img src="icon.png" width="128" alt="Grout icon: a dawn panorama set as nine tiles on a grout bed, the last tile still going in">
</p>

<h1 align="center">Grout</h1>

<p align="center">
  Paste a GigaPan link, get the full-resolution image.<br>
  Self-hosted, lossless, and built for Unraid.
</p>

<p align="center">
  <img src="docs/images/desktop-download.jpg" alt="A Mars panorama filling in tile by tile while Grout downloads it">
</p>

GigaPan hosts thousands of gigapixel panoramas but only lets you look at them through its zoom viewer. Grout fetches every tile of a panorama and sets them, without recompressing a single pixel, into one TIFF you can keep. Big panoramas also come as overlapping parts that macOS Preview can open, and everything you save lands in a library with a zoomable viewer.

## Highlights

- **Exactly GigaPan's pixels.** Tiles are copied byte for byte into a tiled JPEG TIFF, the same layout libtiff writes. Nothing is decoded or recompressed, so the file is pixel-for-pixel what GigaPan serves at full zoom.
- **Fast.** Async downloads over keep-alive connections, 64 at a time by default, backing off on their own when GigaPan pushes back. Tiles stream straight into the TIFF in arrival order, so there are no temporary files and no second pass. In testing it pulled about 430 tiles a second from GigaPan: a 1.2-gigapixel panorama, zoom levels included, in about a minute.
- **Picks up where it stopped.** The TIFF's index is saved every few seconds. Stop the container, lose the network or reboot the server and the download resumes from the last tile.
- **Keeps the zoom levels.** GigaPan's smaller levels are stored inside the TIFF as a standard pyramid (reduced-resolution SubIFDs), so the file is a complete archive of what GigaPan served and the viewer opens instantly.
- **Parts for macOS Preview.** Preview stops drawing images past roughly half a gigapixel and leaves the rest black. Grout cuts big panoramas into overlapping, tile-aligned parts, lossless TIFF or JPEG, that open anywhere. The cuts are previewed on the panorama before you download.
- **Snapshots come along.** The places people tagged on GigaPan are saved as full-resolution JPEG crops and marked in the viewer.
- **Galleries and profiles.** Paste a gallery or someone's profile to pick from all their panoramas and queue them at once. IDs, old `share.gigapan.org` links and embed links work too.
- **A viewer for your library.** Zoom through anything you've saved, served straight from the TIFF, and drag out any region to save it as a full-resolution JPEG.
- **Fallbacks everywhere.** Four tile servers (HTTPS and HTTP on gigapan.com and gigapan.org) with automatic failover, retries with backoff, and any tile GigaPan can't serve rebuilt from the level above instead of leaving a hole.
- **Metadata kept.** Title, photographer, description, tags and the source link go into the TIFF (TIFF tags and XMP, so photo managers read them) and into a JSON file next to it.
- **Also:** a command line, notifications through [Apprise](https://github.com/caronc/apprise), an optional password, and a layout that works on your phone.

## Screenshots

<table>
  <tr>
    <td width="50%"><img src="docs/images/desktop-lookup.jpg" alt="A looked-up GigaPan with its size, snapshots and where the Preview parts will be cut"><br><sub>Look it up: size, snapshots, and where the Preview parts will be cut</sub></td>
    <td width="50%"><img src="docs/images/desktop-download.jpg" alt="The panorama filling in tile by tile during a download"><br><sub>Downloading: the panorama fills in as the tiles land</sub></td>
  </tr>
  <tr>
    <td><img src="docs/images/desktop-item.jpg" alt="A saved GigaPan with its files and snapshots"><br><sub>Saved: the TIFF, overview, snapshot crops and metadata</sub></td>
    <td><img src="docs/images/desktop-viewer.jpg" alt="The zoom viewer with a snapshot marked"><br><sub>Explore: zoom through the whole thing, snapshots marked, crop anything</sub></td>
  </tr>
  <tr>
    <td><img src="docs/images/desktop-library.jpg" alt="The library as a shelf of panoramas"><br><sub>Library: every panorama you've saved</sub></td>
    <td><img src="docs/images/desktop-gallery.jpg" alt="Picking panoramas from a GigaPan gallery"><br><sub>Galleries and profiles: pick what to queue</sub></td>
  </tr>
</table>

<table>
  <tr>
    <td width="25%"><img src="docs/images/mobile-lookup.jpg" alt="Looking up a GigaPan on a phone"></td>
    <td width="25%"><img src="docs/images/mobile-download.jpg" alt="A download in progress on a phone"></td>
    <td width="25%"><img src="docs/images/mobile-item.jpg" alt="A saved GigaPan on a phone"></td>
    <td width="25%"><img src="docs/images/mobile-viewer.jpg" alt="The viewer on a phone"></td>
  </tr>
</table>

## Install on Unraid

1. Open a terminal on Unraid and add the template:

   ```sh
   wget -O /boot/config/plugins/dockerMan/templates-user/my-Grout.xml \
     https://raw.githubusercontent.com/au12/Grout/main/unraid/grout.xml
   ```

2. Go to **Docker → Add Container**, choose **Grout** from the template list, check the two folders and apply. The defaults put the web UI on port **47688** (GROUT on a phone keypad), downloads in `/mnt/user/downloads/GigaPan` and Grout's own data in `/mnt/user/appdata/grout`.
3. Open the web UI and paste a link.

## Docker

```sh
docker run -d --name grout --restart unless-stopped \
  -p 47688:8080 \
  -v /path/to/appdata/grout:/config \
  -v /path/to/GigaPan:/output \
  ghcr.io/au12/grout:latest
```

or with Compose:

```yaml
services:
  grout:
    image: ghcr.io/au12/grout:latest
    container_name: grout
    restart: unless-stopped
    ports:
      - "47688:8080"
    volumes:
      - ./appdata:/config
      - ./GigaPan:/output
    environment:
      - PUID=1000
      - PGID=1000
      - TZ=America/Chicago
```

Images are published for `linux/amd64` and `linux/arm64`.

## Configuration

Everything is optional; the UI lets you change the per-download options too.

| Variable | Default | What it does |
| --- | --- | --- |
| `GROUT_PASSWORD` | empty | Password for the web UI. Leave empty when only your LAN or an authenticating proxy can reach it. |
| `GROUT_CONCURRENCY` | `64` | Tiles fetched at once (1-128). Grout lowers it by itself when GigaPan refuses or slows down. |
| `GROUT_PARALLEL_JOBS` | `1` | GigaPans downloading at the same time; the rest wait in the queue. |
| `GROUT_SPLIT` | `auto` | `auto` (parts only when the image is bigger than Preview can show), `off`, a number of strips like `4`, or a grid like `2x3`. |
| `GROUT_SPLIT_MAX_MP` | `330` | Largest part `auto` makes, in megapixels. |
| `GROUT_SPLIT_OVERLAP` | `1280` | Pixels neighbouring parts share (rounded up to whole tiles). |
| `GROUT_PARTS_FORMAT` | `tiff` | `tiff` copies GigaPan's tiles as they are; `jpeg` re-saves at matching quality. |
| `GROUT_PYRAMID` | `true` | Keep GigaPan's zoom levels inside the TIFF (the viewer needs them). |
| `GROUT_OVERVIEW` / `GROUT_OVERVIEW_PX` | `true` / `4096` | Save an overview JPEG of the whole panorama, and how wide. |
| `GROUT_SNAPSHOTS` | `true` | Save every snapshot as a full-resolution JPEG crop. |
| `GROUT_NOTIFY` | empty | Apprise URLs, comma-separated, told when a download finishes or fails. |
| `GROUT_PUBLIC_URL` | empty | Your https:// address, for links in notifications. |
| `PUID` / `PGID` / `UMASK` | `99` / `100` / `002` | Who the files belong to. `/output` is never chowned. |

## What you get

One folder per panorama:

```
ACC Championship - Duke vs FSU - Second Quarter - GigaPan 146504/
├── ACC Championship - Duke vs FSU - Second Quarter - GigaPan 146504.tif            full resolution + zoom levels
├── ACC Championship - Duke vs FSU - Second Quarter - GigaPan 146504 - part 1 of 4.tif
├── … part 2 of 4.tif, part 3 of 4.tif, part 4 of 4.tif
├── ACC Championship - Duke vs FSU - Second Quarter - GigaPan 146504 - overview.jpg
├── ACC Championship - Duke vs FSU - Second Quarter - GigaPan 146504.json           metadata, snapshots, stats
└── Snapshots/
    └── DUKE ACC 2014 - 473982.jpg
```

The TIFF is a tiled, JPEG-compressed TIFF (BigTIFF past 4 GB). Photoshop, Affinity Photo, GIMP, QuPath, libvips and anything built on libtiff open it whole. macOS Preview and Photos only draw the first half gigapixel or so of very large images, which is what the parts are for.

## Command line

The image includes the same engine as a command:

```sh
docker exec grout python -m grout download https://www.gigapan.com/gigapans/146504
docker exec grout python -m grout download "https://www.gigapan.com/galleries/<id>/gigapans" --split 4 --parts-format jpeg
docker exec grout python -m grout info 146504
docker exec grout python -m grout split "/output/…/….tif" --split 2x3
```

`download` takes any mix of links, IDs, galleries and profiles, and resumes if you run it again after stopping it.

## How it works

- GigaPan's metadata comes from its JSON endpoints (`/gigapans/<id>.json` and `/beta/gigapans/<id>.json`), with the page itself as a fallback. Snapshots, galleries and profiles are read the same way.
- Previews are stitched from one of GigaPan's small zoom levels, because its thumbnail service times out or errors for many sizes, and from your own TIFF once a panorama is saved.
- Tiles live at `tile<id ÷ 1000>.gigapan.com/gigapans0/<id>/tiles/…` as a quadtree of 256 px JPEGs, named the way GigaPan's own viewer names them. Grout probes the four known tile hosts and fails over between them.
- The tile servers only speak TLS 1.2 with RSA key exchange, which Python refuses by default, so Grout re-enables OpenSSL's broader cipher list for them. Certificates are still verified.
- Each tile's quantization and Huffman tables are split off; when every tile of a level shares them (they always have so far) they're stored once in the TIFF's JPEGTables tag and each tile keeps only its compressed data, exactly as libtiff does it. Tiles that don't match keep their own tables, and any that can't be stored as they are get re-encoded with the level's own tables.
- Missing tiles are fetched again, then rebuilt from the nearest level above (cropped and scaled) so the image never has holes. The JSON file lists any that were.
- Parts are cut on tile boundaries, so lossless parts are again just copied tiles. JPEG parts and snapshot crops are cut with libvips straight from the tiled TIFF without loading it whole.

## Development

```sh
pip install -r requirements-dev.txt     # needs libvips (apt install libvips42t64, brew install vips)
pytest -q                               # unit tests plus end-to-end runs against a mock GigaPan
ruff check grout tests dev
GROUT_DATA=./data GROUT_OUTPUT=./output python -m grout serve --port 8080
python dev/demo.py --data ./output      # the UI against a mock GigaPan serving panoramas you've saved
python dev/screenshots.py --data ./output   # the README screenshots (needs Playwright)
```

The screenshots use five NASA panoramas, all public domain: `python -m grout download 25576 91673 110926 125627 182795 -o ./output`.

## Notes

- Please respect photographers: keep panoramas you're in, took, or have permission to keep. Grout only fetches what GigaPan already shows publicly; private GigaPans need their share link.
- Grout isn't affiliated with GigaPan.
- The viewer is [OpenSeadragon](https://openseadragon.github.io) (BSD-3-Clause). The typeface is [Archivo](https://github.com/Omnibus-Type/Archivo) (SIL Open Font License).

## License

MIT
