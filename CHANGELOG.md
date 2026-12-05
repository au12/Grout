# Changelog

## 1.0.0

The first release.

- Paste a GigaPan link, ID, embed link, gallery or profile and get the full-resolution panorama as one TIFF. GigaPan's own JPEG tiles are copied in byte for byte, so nothing is recompressed, and its zoom levels are kept inside the file.
- Big panoramas also come as overlapping parts that macOS Preview can open, as lossless TIFF or JPEG. You see where they'll be cut before you download.
- Snapshots people tagged on GigaPan are saved as full-resolution crops and marked in the viewer. Title, photographer, description and tags go into the TIFF and a JSON file next to it.
- Downloads run 64 tiles at a time and slow down by themselves when GigaPan pushes back. They fail over between four tile servers, rebuild any tile GigaPan can't serve from the level above, and resume after a restart.
- A library of everything you've saved, with a zoomable viewer and crops of any region as JPEG.
- A command line, notifications through Apprise, and an optional password.
- Docker images for amd64 and arm64, and an Unraid template.
