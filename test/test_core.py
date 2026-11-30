"""Isolated unit tests for ptz_server.py; no camera or printer is required."""

import io
import json
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw

from ptz_server import CameraState, PTZServer, crop_frame, load_config, normalized_view


CAMERAS = [
    {"id": "one", "name": "Camera One", "source_url": "http://example.test/one"},
    {"id": "two", "name": "Camera Two", "source_url": "http://example.test/two"},
]


def jpeg_quadrants(size=(400, 200)):
    image = Image.new("RGB", size)
    draw = ImageDraw.Draw(image)
    width, height = size
    draw.rectangle((0, 0, width // 2 - 1, height // 2 - 1), fill=(240, 20, 20))
    draw.rectangle((width // 2, 0, width - 1, height // 2 - 1), fill=(20, 220, 20))
    draw.rectangle((0, height // 2, width // 2 - 1, height - 1), fill=(20, 20, 240))
    draw.rectangle((width // 2, height // 2, width - 1, height - 1), fill=(240, 220, 20))
    output = io.BytesIO()
    image.save(output, format="JPEG", quality=95)
    return output.getvalue()


class ConfigAndViewTests(unittest.TestCase):
    def test_config_defaults_and_camera_specific_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            path.write_text(json.dumps({"state_dir": "views", "cameras": [
                CAMERAS[0],
                {**CAMERAS[1], "output_size": [320, 180],
                 "default_view": {"zoom": 2, "x": 0.25, "y": 0.25},
                 "presets": {"Bed": {"zoom": 3, "x": 0.5, "y": 0.5}}},
            ]}))
            config = load_config(path)
            self.assertEqual(config["state_dir"], Path(directory) / "views")
            self.assertEqual((config["bind"], config["port"]), ("127.0.0.1", 8767))
            self.assertEqual(config["cameras"][0]["output_size"], (960, 540))
            self.assertEqual(config["cameras"][0]["max_fps"], 2)
            self.assertEqual(config["cameras"][1]["output_size"], (320, 180))
            self.assertEqual(config["cameras"][1]["default_view"]["x"], 0.25)
            self.assertEqual(config["cameras"][1]["presets"]["Bed"]["zoom"], 3)

    def test_config_rejects_unsafe_or_invalid_camera_data(self):
        cases = {
            "no cameras": {"cameras": []},
            "duplicate id": {"cameras": [CAMERAS[0], CAMERAS[0]]},
            "unsafe id": {"cameras": [{**CAMERAS[0], "id": "../one"}]},
            "missing name": {"cameras": [{**CAMERAS[0], "name": " "}]},
            "bad source": {"cameras": [{**CAMERAS[0], "source_url": "file:///secret"}]},
            "bad size": {"cameras": [{**CAMERAS[0], "output_size": [0, 480]}]},
            "bad fps": {"cameras": [{**CAMERAS[0], "max_fps": 0}]},
            "bad port": {"cameras": CAMERAS, "port": 70000},
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            for name, value in cases.items():
                with self.subTest(name=name):
                    path.write_text(json.dumps(value))
                    with self.assertRaises(ValueError):
                        load_config(path)

    def test_view_bounds_and_rejection(self):
        self.assertEqual(normalized_view({"zoom": 2, "x": 0, "y": 1}), {"zoom": 2.0, "x": 0.25, "y": 0.75})
        self.assertEqual(normalized_view({"zoom": 20, "x": 0.5, "y": 0.5})["zoom"], 6.0)
        self.assertEqual(normalized_view({"zoom": -1, "x": 0, "y": 1}), {"zoom": 1.0, "x": 0.5, "y": 0.5})
        for bad in (True, float("nan"), float("inf"), "2", None):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                normalized_view({"zoom": bad, "x": 0.5, "y": 0.5})

    def test_crop_selects_region_and_output_dimensions(self):
        view = normalized_view({"zoom": 2, "x": 0.25, "y": 0.25})
        cropped = crop_frame(jpeg_quadrants(), view, (160, 90))
        with Image.open(io.BytesIO(cropped)) as image:
            self.assertEqual((image.format, image.size), ("JPEG", (160, 90)))
            red, green, blue = image.convert("RGB").getpixel((80, 45))
            self.assertGreater(red, 180)
            self.assertLess(green, 80)
            self.assertLess(blue, 80)


class CameraStateTests(unittest.TestCase):
    def test_views_persist_independently_and_reject_invalid_updates(self):
        with tempfile.TemporaryDirectory() as directory:
            first_path = Path(directory) / "one.json"
            second_path = Path(directory) / "two.json"
            config = {"default_view": normalized_view({"zoom": 1, "x": 0.5, "y": 0.5})}
            first = CameraState(config, first_path)
            second = CameraState(config, second_path)
            expected = {"zoom": 2.0, "x": 0.25, "y": 0.25}
            self.assertEqual(first.set_view({"zoom": 2, "x": 0, "y": 0}), expected)
            self.assertEqual(json.loads(first_path.read_text()), expected)
            self.assertEqual(CameraState(config, first_path).view, expected)
            self.assertEqual(second.view["zoom"], 1)
            self.assertFalse(second_path.exists())
            with self.assertRaises(ValueError):
                first.set_view({"zoom": float("nan"), "x": 0.5, "y": 0.5})
            self.assertEqual(json.loads(first_path.read_text()), expected)

    def test_corrupt_state_falls_back_to_configured_default(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "one.json"
            path.write_text('{"zoom": "invalid"}')
            default = normalized_view({"zoom": 3, "x": 0.5, "y": 0.5})
            self.assertEqual(CameraState({"default_view": default}, path).view, default)

    def test_capture_uses_one_upstream_connection_for_shared_frame(self):
        frame = jpeg_quadrants()
        payload = (b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                   + str(len(frame)).encode() + b"\r\n\r\n" + frame + b"\r\n")
        response = io.BytesIO(payload + payload)
        with tempfile.TemporaryDirectory() as directory:
            config = {"source_url": "http://example.test/stream", "output_size": (160, 90), "max_fps": 0.1,
                      "default_view": normalized_view({"zoom": 2, "x": 0.25, "y": 0.25})}
            camera = CameraState(config, Path(directory) / "one.json")
            with patch("ptz_server.urllib.request.urlopen", return_value=response) as upstream, \
                 patch("ptz_server.time.sleep", side_effect=InterruptedError):
                with self.assertRaises(InterruptedError):
                    camera.capture_loop()
            upstream.assert_called_once_with("http://example.test/stream", timeout=10)
            self.assertEqual(camera.frame_id, 1)
            self.assertIsNotNone(camera.frame)
            self.assertEqual(Image.open(io.BytesIO(camera.frame)).size, (160, 90))
            self.assertEqual(camera.stream_clients, 0)


class RouteTests(unittest.TestCase):
    def test_default_and_named_routes_return_independent_camera_views(self):
        with tempfile.TemporaryDirectory() as directory:
            configs = [{**camera, "default_view": normalized_view({"zoom": 1, "x": 0.5, "y": 0.5}),
                        "presets": {}} for camera in CAMERAS]
            cameras = {item["id"]: CameraState(item, Path(directory) / (item["id"] + ".json")) for item in configs}
            server = PTZServer(("127.0.0.1", 0), cameras, configs, "http://mainsail.test/")
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{server.server_port}"
            try:
                self.assertEqual(self.get_json(base + "/api/config")["id"], "one")
                self.assertEqual(self.get_json(base + "/c/two/api/config")["id"], "two")
                self.assertEqual(self.get_json(base + "/api/config")["mainsail_url"], "http://mainsail.test/")
                self.assertEqual(self.get_json(base + "/c/two/api/view")["zoom"], 1)
                with self.assertRaises(urllib.error.HTTPError) as missing:
                    urllib.request.urlopen(base + "/c/missing/api/view")
                self.assertEqual(missing.exception.code, 404)

                body = json.dumps({"zoom": 2, "x": 0.25, "y": 0.25}).encode()
                self.post(base + "/c/two/api/view", body, base)
                self.assertEqual(self.get_json(base + "/c/two/api/view")["zoom"], 2)
                self.assertEqual(self.get_json(base + "/api/view")["zoom"], 1)
                with self.assertRaises(urllib.error.HTTPError) as wrong_origin:
                    self.post(base + "/api/view", body, "http://other.test")
                self.assertEqual(wrong_origin.exception.code, 403)
                with self.assertRaises(urllib.error.HTTPError) as bad_view:
                    self.post(base + "/api/view", b"{}", base)
                self.assertEqual(bad_view.exception.code, 400)
            finally:
                server.shutdown()
                thread.join(timeout=5)
                server.server_close()

    @staticmethod
    def get_json(url):
        with urllib.request.urlopen(url, timeout=5) as response:
            return json.load(response)

    @staticmethod
    def post(url, body, origin):
        request = urllib.request.Request(url, data=body, method="POST",
                                         headers={"Content-Type": "application/json", "Origin": origin})
        with urllib.request.urlopen(request, timeout=5) as response:
            return json.load(response)


if __name__ == "__main__":
    unittest.main()
