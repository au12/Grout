# Grout: notes for Claude

## Layout

- `grout/geometry.py` tile math and GigaPan's quadtree tile names; `grout/gigapan.py` links, metadata, snapshots,
  galleries, tile hosts; `grout/net.py` HTTP (GigaPan's tile servers need the relaxed cipher list there).
- `grout/tiff.py` streaming tiled-JPEG TIFF writer (resumable index, SubIFD pyramid, BigTIFF) and reader.
- `grout/engine.py` one download job; `grout/outputs.py` parts, overview, snapshot crops, metadata.
- `grout/server.py` FastAPI app, job manager, SSE; `grout/static/` the UI (plain ES modules, no build step).
- `tests/mockgigapan.py` is a faithful stand-in for gigapan.com; the end-to-end tests and `dev/demo.py` use it.
- `dev/screenshots.py --data <folder of saved NASA GigaPans>` retakes every README screenshot through `dev/demo.py`;
  rerun it after visible UI changes.

## Rules

- Never recompress tiles that can be stored as they are. Lossless repack is the point of the project.
- `/output` holds the user's files: never chown it, and only delete inside an item's own folder
  (`Manager.item_folder` checks the name ends with `GigaPan <id>`).
- Keep the JS split planner (`planParts` in `static/app.js`) in step with `outputs.plan_parts`.

## Releasing ("release vX.Y.Z")

Cloud sessions can't push tags (the GitHub proxy only accepts branch pushes). A release is a version bump on `main`:

1. Add a `## X.Y.Z` section to `CHANGELOG.md`, for users.
2. Set `__version__` in `grout/__init__.py`.
3. Push to `main`. `.github/workflows/release.yml` tags the commit, publishes the release from the changelog
   section and builds the versioned images.
