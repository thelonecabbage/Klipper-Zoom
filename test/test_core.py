"""Small unit tests for view bounds and camera configuration."""

import json
import tempfile
import unittest
from pathlib import Path

from ptz_server import CameraState, load_config, normalized_view


class CoreTests(unittest.TestCase):
    def test_view_bounds_and_rejection(self):
        self.assertEqual(normalized_view({"zoom": 2, "x": 0, "y": 1}), {"zoom": 2.0, "x": 0.25, "y": 0.75})
        self.assertEqual(normalized_view({"zoom": 20, "x": 0.5, "y": 0.5})["zoom"], 6.0)
        for bad in (True, float("nan"), "2"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                normalized_view({"zoom": bad, "x": 0.5, "y": 0.5})

    def test_camera_views_persist_independently(self):
        with tempfile.TemporaryDirectory() as directory:
            config_file = Path(directory) / "config.json"
            config_file.write_text(json.dumps({"cameras": [
                {"id": "one", "name": "One", "source_url": "http://example.test/one"},
                {"id": "two", "name": "Two", "source_url": "http://example.test/two"},
            ]}))
            cameras = load_config(config_file)["cameras"]
            first_path = Path(directory) / "one.json"
            second_path = Path(directory) / "two.json"
            CameraState(cameras[0], first_path).set_view({"zoom": 2, "x": 0.25, "y": 0.25})
            self.assertEqual(CameraState(cameras[0], first_path).view["zoom"], 2)
            self.assertEqual(CameraState(cameras[1], second_path).view["zoom"], 1)


if __name__ == "__main__":
    unittest.main()
