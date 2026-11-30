# Agent instructions

## Project overview

This repository serves a browser-based digital PTZ view for Klipper cameras.
`ptz_server.py` reads configured MJPEG sources, crops frames, and exposes the
shared stream, snapshot, health, and view API. `index.html` contains the UI and
its client-side controls. Local deployment data belongs in ignored configuration.

The camera controls must remain camera-only: **never add printer motion
commands**. The cropped stream is shared with Mainsail and Obico; preserve one
upstream connection per configured camera.

## Working in this repository

- Keep changes focused; this is a small project without a package/build system.
- The server uses Python 3, the standard library, and Pillow (`PIL`). Follow
  the existing standard-library-first style and four-space Python indentation.
- The UI is plain HTML, CSS, and JavaScript in `index.html`; there is no
  frontend framework or asset build step.
- Preserve the existing HTTP routes and stream formats unless the task
  explicitly calls for changing them. Keep view values normalized and bounded
  as they are in the server.
- Treat service files, network addresses, device paths, and absolute paths as
  deployment-specific. Keep them in ignored local configuration.
- Camera views persist under the configured state directory; avoid unrelated
  edits to runtime state files.

## Validation

Run the Docker test suite for changes to the installer, server, or UI:

```sh
docker compose -f test/docker-compose.yml --profile test run --build --rm tests
docker compose -f test/docker-compose.yml down
```

For quick Python checks, run:

```sh
python3 -m py_compile ptz_server.py
python3 ptz_server.py --help
```

For UI changes, check the page in a browser and verify the affected controls
and shared-feed behavior. End-to-end camera checks require the configured
camera and deployment hosts to be reachable.
