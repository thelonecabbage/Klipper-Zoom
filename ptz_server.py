#!/usr/bin/env python3
"""Serve digital PTZ views and shared MJPEG feeds for configured cameras.

Each camera owns one capture thread and one latest cropped JPEG frame. Browser
controls update that camera's normalized crop; stream and snapshot clients read
the same frame without opening additional upstream camera connections.
"""

from __future__ import annotations

import argparse
import io
import json
import math
import os
import re
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from PIL import Image


ROOT = Path(__file__).resolve().parent
BOUNDARY = b"ptzframe"
DEFAULT_VIEW = {"zoom": 1.0, "x": 0.5, "y": 0.5}
CAMERA_ID = re.compile(r"^[a-z][a-z0-9_-]*$")


def load_config(path: Path) -> dict:
    """Validate camera settings and resolve the writable state directory.

The first camera is the default for routes without a ``/c/<id>/`` prefix.
IDs also form URL segments and persisted state filenames, so they are limited
to unique lowercase names.
"""
    config = json.loads(path.read_text())
    if not isinstance(config, dict):
        raise ValueError("config must be an object")
    cameras = config.get("cameras")
    if not isinstance(cameras, list) or not cameras:
        raise ValueError("config needs at least one camera")
    seen = set()
    for camera in cameras:
        if not isinstance(camera, dict):
            raise ValueError("each camera must be an object")
        identifier = camera.get("id")
        if not isinstance(identifier, str) or not CAMERA_ID.fullmatch(identifier) or identifier in seen:
            raise ValueError("camera IDs must be unique lowercase names")
        seen.add(identifier)
        if not isinstance(camera.get("name"), str) or not camera["name"].strip():
            raise ValueError(f"camera {identifier} needs a name")
        source = camera.get("source_url")
        if not isinstance(source, str) or urlsplit(source).scheme not in ("http", "https") or not urlsplit(source).netloc:
            raise ValueError(f"camera {identifier} needs an HTTP source_url")
        size = camera.get("output_size", [960, 540])
        if not isinstance(size, list) or len(size) != 2 or any(type(n) is not int or n < 1 or n > 4096 for n in size):
            raise ValueError(f"camera {identifier} has invalid output_size")
        camera["output_size"] = tuple(size)
        max_fps = camera.get("max_fps", 2)
        if isinstance(max_fps, bool) or not isinstance(max_fps, (int, float)) or not math.isfinite(max_fps) or not 0.1 <= max_fps <= 30:
            raise ValueError(f"camera {identifier} has invalid max_fps")
        camera["max_fps"] = float(max_fps)
        camera["default_view"] = normalized_view(camera.get("default_view", DEFAULT_VIEW))
        camera["presets"] = camera.get("presets", {})
        if not isinstance(camera["presets"], dict):
            raise ValueError(f"camera {identifier} has invalid presets")
        camera["presets"] = {name: normalized_view(view) for name, view in camera["presets"].items() if isinstance(name, str)}
    state_dir = Path(config.get("state_dir", path.parent / "state")).expanduser()
    if not state_dir.is_absolute():
        state_dir = (path.parent / state_dir).resolve()
    config["state_dir"] = state_dir
    config["bind"] = config.get("bind", "127.0.0.1")
    config["port"] = config.get("port", 8767)
    if not isinstance(config["bind"], str) or type(config["port"]) is not int or not 0 < config["port"] < 65536:
        raise ValueError("invalid bind or port")
    return config


def normalized_view(value: object) -> dict[str, float]:
    """Return a finite crop with zoom 1..6 and its center inside the source.

``x`` and ``y`` are fractions of the source frame. At larger zoom levels the
center can move closer to an edge while keeping the crop inside the image.
"""
    if not isinstance(value, dict):
        raise ValueError("view must be an object")
    result = {}
    for key in ("zoom", "x", "y"):
        number = value.get(key)
        if isinstance(number, bool) or not isinstance(number, (int, float)) or not math.isfinite(number):
            raise ValueError(f"invalid {key}")
        result[key] = float(number)
    zoom = max(1.0, min(6.0, result["zoom"]))
    minimum = 0.5 / zoom
    return {
        "zoom": zoom,
        "x": max(minimum, min(1.0 - minimum, result["x"])),
        "y": max(minimum, min(1.0 - minimum, result["y"])),
    }


def crop_frame(source: bytes, view: dict[str, float], output_size: tuple[int, int]) -> bytes:
    """Crop a source JPEG around the normalized center and encode a fixed-size JPEG."""
    with Image.open(io.BytesIO(source)) as image:
        image = image.convert("RGB")
        width, height = image.size
        crop_width = width / view["zoom"]
        crop_height = height / view["zoom"]
        center_x = view["x"] * width
        center_y = view["y"] * height
        left = round(center_x - crop_width / 2)
        top = round(center_y - crop_height / 2)
        right = round(center_x + crop_width / 2)
        bottom = round(center_y + crop_height / 2)
        cropped = image.crop((left, top, right, bottom))
        cropped = cropped.resize(output_size, Image.Resampling.LANCZOS)
        output = io.BytesIO()
        cropped.save(output, format="JPEG", quality=84)
        return output.getvalue()


class CameraState:
    """Keep one camera's shared view, latest frame, and stream-client counters."""

    def __init__(self, config: dict, state_path: Path):
        """Load a persisted view when valid, otherwise use the configured default."""
        self.config = config
        self.state_path = state_path
        self.condition = threading.Condition()
        self.view = config["default_view"].copy()
        self.frame: bytes | None = None
        self.frame_id = 0
        self.last_frame_at = 0.0
        self.last_error = ""
        self.stream_clients = 0
        try:
            self.view = normalized_view(json.loads(state_path.read_text()))
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            pass

    def set_view(self, value: object) -> dict[str, float]:
        """Publish a bounded view to readers and atomically persist it on disk."""
        view = normalized_view(value)
        with self.condition:
            self.view = view
            self.condition.notify_all()
        temporary = self.state_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(view) + "\n")
        os.replace(temporary, self.state_path)
        return view

    def capture_loop(self) -> None:
        """Read MJPEG frames from one upstream connection, reconnecting on errors.

Only this thread performs the expensive crop. All HTTP clients consume its
latest result, so opening another viewer does not multiply 4K source traffic.
"""
        next_frame_at = 0.0
        while True:
            try:
                with urllib.request.urlopen(self.config["source_url"], timeout=10) as response:
                    while True:
                        line = response.readline(256)
                        if not line:
                            raise ConnectionError("camera stream ended")
                        if not line.startswith(b"--"):
                            continue
                        headers: dict[str, str] = {}
                        while True:
                            line = response.readline(1024)
                            if not line:
                                raise ConnectionError("camera frame header ended")
                            if line in (b"\r\n", b"\n"):
                                break
                            name, _, value = line.partition(b":")
                            headers[name.decode("ascii", "ignore").lower()] = value.strip().decode("ascii", "ignore")
                        length = int(headers.get("content-length", "0"))
                        if not 0 < length <= 2_000_000:
                            raise ValueError("invalid camera frame length")
                        source = response.read(length)
                        if len(source) != length:
                            raise ConnectionError("camera frame incomplete")
                        # Read every MJPEG part to keep the connection synchronized,
                        # but decode only frames needed for the configured output rate.
                        if time.monotonic() < next_frame_at:
                            continue
                        with self.condition:
                            view = self.view.copy()
                        output = crop_frame(source, view, self.config["output_size"])
                        with self.condition:
                            self.frame = output
                            self.frame_id += 1
                            self.last_frame_at = time.monotonic()
                            next_frame_at = self.last_frame_at + 1.0 / self.config["max_fps"]
                            self.last_error = ""
                            self.condition.notify_all()
            except Exception as error:
                with self.condition:
                    self.last_error = str(error)
                    self.condition.notify_all()
                time.sleep(1)


class Handler(BaseHTTPRequestHandler):
    """Expose the portal, view API, health data, snapshot, and MJPEG stream."""

    server: "PTZServer"

    def log_message(self, format_string: str, *args: object) -> None:
        if not self.path.startswith("/mainsail/"):
            super().log_message(format_string, *args)

    def send_data(self, code: int, content_type: str, content: bytes, *, cors: bool = False) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        if cors:
            self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(content)

    def send_json(self, code: int, value: object) -> None:
        self.send_data(code, "application/json", json.dumps(value).encode())

    def camera_route(self) -> tuple[CameraState | None, str]:
        """Resolve a camera-prefixed route or fall back to the first camera."""
        path = urlsplit(self.path).path
        if path.startswith("/c/"):
            parts = path.split("/", 3)
            if len(parts) < 4:
                return None, path
            return self.server.cameras.get(parts[2]), "/" + parts[3]
        return self.server.cameras[self.server.default_id], path

    def do_GET(self) -> None:
        """Serve the portal and the latest shared camera data.

The legacy unprefixed paths remain aliases for the first configured camera.
"""
        camera, path = self.camera_route()
        if camera is None:
            self.send_data(404, "text/plain", b"Camera not found")
            return
        if path in ("/", "/index.html"):
            self.send_data(200, "text/html; charset=utf-8", (ROOT / "index.html").read_bytes())
        elif path == "/api/config":
            self.send_json(200, {
                "id": camera.config["id"],
                "name": camera.config["name"],
                "mainsail_url": self.server.mainsail_url,
                "presets": camera.config["presets"],
                "cameras": [{"id": item["id"], "name": item["name"]} for item in self.server.camera_configs],
            })
        elif path == "/api/view":
            with camera.condition:
                view = camera.view.copy()
            self.send_json(200, view)
        elif path == "/health":
            with camera.condition:
                age = time.monotonic() - camera.last_frame_at if camera.frame else None
                self.send_json(200, {
                    "online": age is not None and age < 3,
                    "frame_age_seconds": round(age, 2) if age is not None else None,
                    "frame_id": camera.frame_id,
                    "clients": camera.stream_clients,
                    "view": camera.view,
                    "source_error": camera.last_error,
                })
        elif path == "/mainsail/snapshot":
            with camera.condition:
                if camera.frame is None:
                    camera.condition.wait(timeout=3)
                frame = camera.frame if time.monotonic() - camera.last_frame_at < 3 else None
            if frame is None:
                self.send_data(503, "text/plain", b"Camera source unavailable", cors=True)
            else:
                self.send_data(200, "image/jpeg", frame, cors=True)
        elif path == "/mainsail/stream":
            self.send_stream()
        else:
            self.send_data(404, "text/plain", b"Not found")

    def do_POST(self) -> None:
        """Persist view changes, rejecting browser origins that differ from Host."""
        camera, path = self.camera_route()
        if camera is None or path != "/api/view":
            self.send_data(404, "text/plain", b"Not found")
            return
        origin = self.headers.get("Origin")
        if origin and (urlsplit(origin).scheme not in ("http", "https") or urlsplit(origin).netloc != self.headers.get("Host")):
            self.send_data(403, "text/plain", b"Origin not allowed")
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 2048:
                raise ValueError("invalid request size")
            value = json.loads(self.rfile.read(length))
            view = camera.set_view(value)
        except (OSError, ValueError, TypeError, json.JSONDecodeError) as error:
            self.send_json(400, {"error": str(error)})
            return
        self.send_json(200, view)

    def send_stream(self) -> None:
        """Send new shared JPEG frames as multipart MJPEG until the feed goes stale."""
        camera, _ = self.camera_route()
        self.send_response(200)
        self.send_header("Content-Type", f"multipart/x-mixed-replace; boundary={BOUNDARY.decode()}")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        with camera.condition:
            camera.stream_clients += 1
        last_id = -1
        try:
            while True:
                with camera.condition:
                    camera.condition.wait_for(
                        lambda: camera.frame is not None and camera.frame_id != last_id,
                        timeout=5,
                    )
                    age = time.monotonic() - camera.last_frame_at
                    if camera.frame is None or age > 5:
                        break
                    frame = camera.frame
                    last_id = camera.frame_id
                self.wfile.write(
                    b"--" + BOUNDARY + b"\r\n"
                    + b"Content-Type: image/jpeg\r\n"
                    + f"Content-Length: {len(frame)}\r\n\r\n".encode()
                    + frame + b"\r\n"
                )
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass
        finally:
            with camera.condition:
                camera.stream_clients -= 1


class PTZServer(ThreadingHTTPServer):
    """Hold camera routing and portal metadata shared by request threads."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], cameras: dict[str, CameraState], camera_configs: list[dict], mainsail_url: str):
        self.cameras = cameras
        self.camera_configs = camera_configs
        self.default_id = camera_configs[0]["id"]
        self.mainsail_url = mainsail_url
        super().__init__(address, Handler)


def main() -> None:
    """Load configuration, start one capture thread per camera, and serve HTTP."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, default=Path(os.environ.get("PTZ_CONFIG", ROOT / "config.local.json")))
    parser.add_argument("--port", type=int, help="override configured port")
    parser.add_argument("--bind", help="override configured bind address")
    args = parser.parse_args()
    config = load_config(args.config.resolve())
    config["state_dir"].mkdir(parents=True, exist_ok=True)
    cameras = {}
    for item in config["cameras"]:
        camera = CameraState(item, config["state_dir"] / (item["id"] + ".json"))
        cameras[item["id"]] = camera
        threading.Thread(target=camera.capture_loop, daemon=True, name=item["id"] + "-capture").start()
    PTZServer((args.bind or config["bind"], args.port or config["port"]), cameras, config["cameras"], config.get("mainsail_url", "")).serve_forever(poll_interval=0.2)


if __name__ == "__main__":
    main()
