"""End-to-end tests against the Docker MJPEG source and PTZ service."""

import io
import json
import time
import unittest
import urllib.error
import urllib.request

from PIL import Image
from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait


PTZ = "http://ptz:8767"
CAMERA = "http://camera:8080"
FULL = {"zoom": 1, "x": 0.5, "y": 0.5}
TOP_LEFT = {"zoom": 2, "x": 0.25, "y": 0.25}


def get_json(path):
    with urllib.request.urlopen(PTZ + path, timeout=10) as response:
        return json.load(response)


def post_view(view):
    request = urllib.request.Request(
        PTZ + "/api/view", data=json.dumps(view).encode(),
        headers={"Content-Type": "application/json", "Origin": PTZ}, method="POST",
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.load(response)


def first_mjpeg_frame(url):
    with urllib.request.urlopen(url, timeout=15) as response:
        while not response.readline().startswith(b"--"):
            pass
        headers = {}
        while line := response.readline():
            if line in (b"\r\n", b"\n"):
                break
            key, value = line.decode("ascii").split(":", 1)
            headers[key.lower()] = value.strip()
        return Image.open(io.BytesIO(response.read(int(headers["content-length"])))).convert("RGB")


def wait_for(predicate, timeout=15):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            result = predicate()
        except (urllib.error.URLError, ConnectionError):
            result = False
        if result:
            return result
        time.sleep(0.2)
    raise AssertionError("condition did not become true")


class PTZTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        wait_for(lambda: get_json("/health")["online"], timeout=30)

    def setUp(self):
        post_view(FULL)
        # A frame already being cropped may still use the previous view.
        wait_for(lambda: self.snapshot().getpixel((560, 80))[1] > 150)

    def test_high_resolution_source_and_output(self):
        source = first_mjpeg_frame(CAMERA + "/?action=stream")
        self.assertEqual(source.size, (3840, 2160))
        output = self.snapshot()
        self.assertEqual(output.size, (640, 360))
        self.assert_red(output.getpixel((80, 80)))
        self.assert_green(output.getpixel((560, 80)))
        self.assert_blue(output.getpixel((80, 280)))

    def test_portal_changes_klipper_facing_stream(self):
        options = webdriver.ChromeOptions()
        options.add_argument("--headless=new")
        options.add_argument("--no-sandbox")
        options.add_argument("--disable-dev-shm-usage")
        options.page_load_strategy = "eager"
        driver = webdriver.Chrome(options=options)
        try:
            driver.get(PTZ + "/")
            WebDriverWait(driver, 20).until(lambda d: d.title == "Test camera PTZ")
            self.assertIn("mainsail/stream", driver.find_element(By.ID, "stream").get_attribute("src"))
            self.assertTrue(WebDriverWait(driver, 20).until(
                lambda d: d.execute_script("return document.getElementById('stream').naturalWidth > 0")
            ))
            driver.execute_script("""
                const image = document.createElement('img');
                image.id = 'klipper-view';
                image.src = '/mainsail/stream';
                document.body.append(image);
            """)
            sample = """
                const image = document.getElementById('klipper-view');
                if (!image || !image.naturalWidth) return null;
                const canvas = document.createElement('canvas');
                canvas.width = 640;
                canvas.height = 360;
                const context = canvas.getContext('2d');
                context.drawImage(image, 0, 0, 640, 360);
                return [...context.getImageData(560, 80, 1, 1).data].slice(0, 3);
            """
            self.assertTrue(WebDriverWait(driver, 20).until(
                lambda d: (pixel := d.execute_script(sample)) and pixel[1] > 150 and pixel[0] < 80
            ))
            driver.find_element(By.XPATH, "//button[normalize-space()='Top left']").click()
            wait_for(lambda: get_json("/api/view")["zoom"] == 2)
            self.assertTrue(WebDriverWait(driver, 20).until(
                lambda d: (pixel := d.execute_script(sample)) and pixel[0] > 180 and pixel[1] < 80
            ))
        finally:
            driver.quit()

        start = get_json("/health")["frame_id"]
        wait_for(lambda: get_json("/health")["frame_id"] > start)
        self.assertEqual(get_json("/api/view"), {key: float(value) for key, value in TOP_LEFT.items()})
        snapshot = self.snapshot()
        self.assert_red(snapshot.getpixel((320, 180)))
        stream_frame = first_mjpeg_frame(PTZ + "/mainsail/stream")
        self.assertEqual(stream_frame.size, (640, 360))
        self.assert_red(stream_frame.getpixel((320, 180)))

    def snapshot(self):
        with urllib.request.urlopen(PTZ + "/mainsail/snapshot", timeout=10) as response:
            self.assertEqual(response.headers["Content-Type"], "image/jpeg")
            return Image.open(io.BytesIO(response.read())).convert("RGB")

    def assert_red(self, pixel):
        self.assertGreater(pixel[0], 180)
        self.assertLess(pixel[1], 80)
        self.assertLess(pixel[2], 80)

    def assert_green(self, pixel):
        self.assertGreater(pixel[1], 150)
        self.assertLess(pixel[0], 80)

    def assert_blue(self, pixel):
        self.assertGreater(pixel[2], 180)
        self.assertLess(pixel[0], 80)


if __name__ == "__main__":
    unittest.main()
