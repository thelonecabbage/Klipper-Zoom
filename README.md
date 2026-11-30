# Digital PTZ for Klipper cameras

Digital pan and zoom for an MJPEG camera. One upstream connection per configured camera produces a cropped stream and snapshot that Mainsail, Obico, or another client can share. The browser controls only the crop; it sends no printer motion commands.

## Install on a Klipper host

Requires Python 3, `python3-venv`, Git, and a systemd host with Moonraker. Clone the [public repository](https://github.com/thelonecabbage/Klipper-Zoom) to the printer host, then run:

```sh
git clone git@github.com:thelonecabbage/Klipper-Zoom.git ~/Klipper-Zoom
cd ~/Klipper-Zoom
cp config.example.json config.local.json
# Edit config.local.json: set source_url for each camera and choose bind/port.
./install.sh
```

The installer creates `.venv`, installs Pillow, validates configuration, and installs `digital-ptz.service`. It does not modify Klipper or Crowsnest. Set `PTZ_CONFIG=/absolute/path/config.json` to use a configuration file outside the checkout. The service reads that path on restart. Configuration and persisted views are ignored by Git; updates preserve them.

Open the configured address and port (default `127.0.0.1:8767`; change `bind` to a LAN address or `0.0.0.0` to reach it from another device). For each camera, the UI is at `/c/<id>/`, the cropped stream at `/c/<id>/mainsail/stream`, and the snapshot at `/c/<id>/mainsail/snapshot`. The default camera also has the original routes `/`, `/mainsail/stream`, `/mainsail/snapshot`, `/api/view`, and `/health`. Use the stream and snapshot URLs in Moonraker's webcam settings. For cameras proxied by Crowsnest, `source_url` can be `http://127.0.0.1/webcam/?action=stream` (adjust the camera path).

`config.example.json` documents `bind`, `port`, `state_dir`, optional `mainsail_url`, and the `cameras` list. Each camera needs a unique lowercase `id`, display `name`, and HTTP(S) MJPEG `source_url`; `output_size`, `max_fps`, `default_view`, and named `presets` are optional. `max_fps` defaults to 2 processed frames per second so a 4K source does not consume every available CPU cycle. The service unit also limits PTZ to one CPU core. View coordinates are normalized from 0 to 1 and zoom is clamped from 1 to 6. `state_dir` may be absolute or relative to the config file. The first camera is the default route. Keep the service on a trusted network: anyone who can access it can change the shared crop.

## Moonraker updates

When the checkout has a Git `origin`, `./install.sh` writes `moonraker-update.conf` with the checkout path, origin URL, virtualenv, requirements, and `digital-ptz` managed service. Copy that file to the Moonraker printer config directory and add `[include moonraker-update.conf]` to `moonraker.conf`, then restart Moonraker. Ensure Moonraker is allowed to manage `digital-ptz` in its service permissions. The extension should then appear in the regular Mainsail update manager. The public repository has a `main` branch and an `origin` suitable for this configuration.

The update manager configuration follows [Moonraker's `git_repo` extension format](https://moonraker.readthedocs.io/en/stable/configuration/#extension-configuration). The `virtualenv` and `requirements` entries let Moonraker update Python dependencies; `managed_services` restarts the PTZ service after code updates. Settings live in ignored `config.local.json` or an external config file, so updates do not overwrite them.

## Docker test stack

Run the automated suite inside Docker:

```sh
docker compose -f test/docker-compose.yml --profile test run --build --rm tests
docker compose -f test/docker-compose.yml down
```

The suite checks isolated installation and Moonraker update configuration, view bounds and persistence, a 3840×2160 MJPEG input, the rendered browser portal, and the Klipper-facing stream and snapshot after a portal preset changes the crop. The installer test captures systemd commands inside the container; it does not install a host service.

Run only the isolated `ptz_server.py` unit tests with:

```sh
docker compose -f test/docker-compose.yml --profile test run --build --rm tests python -m unittest discover -s test -p test_core.py -v
docker compose -f test/docker-compose.yml down
```

For manual inspection of the generated camera:

```sh
docker compose -f test/docker-compose.yml up --build -d camera ptz
curl -f http://127.0.0.1:18767/health
curl -f http://127.0.0.1:18767/mainsail/snapshot -o /tmp/ptz-snapshot.jpg
docker compose -f test/docker-compose.yml down
```

This uses a generated MJPEG source and the real PTZ server, with state in a Docker volume. The optional `klipper` profile builds the official Klipper source for integration exploration; its sample config has no physical MCU, so it cannot reach Ready. The optional `crowsnest` profile builds official Crowsnest v5 and passes through a host V4L2 camera. Start the Crowsnest to PTZ path with `TEST_CAMERA_DEVICE=/dev/videoN docker compose -f test/docker-compose.yml --profile crowsnest up --build crowsnest ptz-crowsnest`. Crowsnest is available at port 18081 and its cropped PTZ feed at port 18768. The generated camera test does not depend on a physical device or on the optional profiles.

## Existing private deployment

Host-specific service files, Crowsnest snippet, Moonraker webcam backup, and previous view state were moved to ignored `private/`. An ignored `config.local.json` holds the prior camera URL, host link, and presets. No production service was changed by this packaging work.
