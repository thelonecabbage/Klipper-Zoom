"""Deterministic 4K MJPEG source for Docker tests."""
import io
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from PIL import Image, ImageDraw


image = Image.new("RGB", (3840, 2160))
draw = ImageDraw.Draw(image)
draw.rectangle((0, 0, 1919, 1079), fill=(235, 30, 30))
draw.rectangle((1920, 0, 3839, 1079), fill=(30, 220, 30))
draw.rectangle((0, 1080, 1919, 2159), fill=(30, 30, 235))
draw.rectangle((1920, 1080, 3839, 2159), fill=(235, 220, 30))
data = io.BytesIO()
image.save(data, format="JPEG", quality=90)
FRAME = data.getvalue()


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
        self.end_headers()
        try:
            while True:
                self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: " + str(len(FRAME)).encode() + b"\r\n\r\n" + FRAME + b"\r\n")
                self.wfile.flush()
                time.sleep(0.2)
        except (BrokenPipeError, ConnectionResetError):
            pass


ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
