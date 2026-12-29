"""Soxta Telegram serveri bilan tekshiruv: haqiqiy kanalga hech narsa ketmaydi."""
import json
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))
import telegram_post as tp

FILES, SENT, MEMBER = {}, [], {}


class Fake(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, body, kind="application/json"):
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        kind, body = FILES[self.path]
        self.reply(body, kind)

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        method = self.path.rsplit("/", 1)[1]
        if method.startswith("send"):
            SENT.append((method, body))
        result = {
            "getMe": {"id": 1, "username": "test_bot"},
            "getChat": {"title": "Test"},
            "getChatMember": MEMBER,
        }.get(method, {"message_id": 7, "chat": {"username": "test"}})
        self.reply(json.dumps({"ok": True, "result": result}).encode())


class TelegramPostTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"
        tp.API = cls.base
        with tempfile.TemporaryDirectory() as temp:
            def make(name, *args):
                path = Path(temp) / name
                subprocess.run(["ffmpeg", "-v", "error", *args, str(path)], check=True)
                return path.read_bytes()
            source = ["-f", "lavfi", "-i", "testsrc2=s=1080x1920:r=30:d=3"]
            FILES["/v.mp4"] = ("video/mp4", make(
                "v.mp4", *source, "-f", "lavfi", "-i", "sine=d=3", "-pix_fmt", "yuv420p", "-c:a", "aac"))
            FILES["/v.mov"] = ("video/quicktime", make("v.mov", *source, "-c:v", "mpeg4", "-q:v", "2"))
            for name in ("p.jpg", "p.png"):
                FILES["/" + name] = ("image/jpeg", make(name, *source, "-frames:v", "1"))
        FILES["/page"] = ("text/html; charset=utf-8", b"<html>")

    def setUp(self):
        SENT.clear()
        MEMBER.clear()
        MEMBER.update(status="administrator", can_post_messages=True)

    def go(self, mode="publish", path="", caption="Salom"):
        tp.run({"TELEGRAM_BOT_TOKEN": "SECRET", "TELEGRAM_CHAT": "@test", "MODE": mode,
                "MEDIA_URL": self.base + path if path else "", "CAPTION": caption})

    def test_check_sends_nothing(self):
        self.go("check", "/v.mp4")
        self.assertEqual(SENT, [])

    def test_publish_video(self):
        self.go(path="/v.mp4", caption="Bir\\nikki")
        method, body = SENT[0]
        self.assertEqual(method, "sendVideo")
        self.assertIn("Bir\nikki".encode(), body)
        self.assertIn(b"1920", body)

    def test_other_codec_is_converted(self):
        self.go(path="/v.mov")
        self.assertIn(b"avc1", SENT[0][1])

    def test_variable_frame_rate_is_not_multiplied(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            # Birinchi kadrlar 120, qolganlari 25 kadr/soniya: iPhone videosidagi kabi.
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=108x192:r=120:d=3",
                            "-vf", "select='lt(n,4)+not(mod(n,5))'", "-fps_mode", "vfr",
                            "-c:v", "mpeg4", str(folder / "vfr.mov")], check=True)
            info = tp.probe(folder / "vfr.mov")
            self.assertGreater(info["fps"], 31)
            self.assertLess(tp.probe(tp.prepare_video(folder / "vfr.mov", info, folder))["fps"], 31)

    def test_photos_and_text(self):
        for path in ("/p.jpg", "/p.png"):
            self.go(path=path)
        self.go()
        self.assertEqual([m for m, _ in SENT], ["sendPhoto", "sendPhoto", "sendMessage"])

    def test_large_video_is_compressed(self):
        old, tp.VIDEO_LIMIT = tp.VIDEO_LIMIT, 1024 * 1024
        self.addCleanup(setattr, tp, "VIDEO_LIMIT", old)
        self.assertGreater(len(FILES["/v.mov"][1]), tp.VIDEO_LIMIT)
        self.go(path="/v.mov")
        self.assertLess(len(SENT[0][1]), tp.VIDEO_LIMIT + 5000)

    def test_refusals_send_nothing(self):
        with self.assertRaisesRegex(tp.PostError, "sahifa"):
            self.go(path="/page")
        with self.assertRaisesRegex(tp.PostError, "uzun"):
            self.go(path="/v.mp4", caption="😀" * 513)
        MEMBER["can_post_messages"] = False
        with self.assertRaisesRegex(tp.PostError, "admin"):
            self.go()
        self.assertEqual(SENT, [])

    def test_token_not_in_errors(self):
        self.addCleanup(setattr, tp, "API", tp.API)
        tp.API = "http://127.0.0.1:1"
        with self.assertRaises(tp.PostError) as caught:
            self.go()
        self.assertNotIn("SECRET", str(caught.exception))

    def test_drive_links(self):
        for link in ("https://drive.google.com/file/d/ab_C-1/view?usp=sharing",
                     "https://drive.google.com/open?id=ab_C-1"):
            self.assertIn("id=ab_C-1&", tp.direct_url(link))


if __name__ == "__main__":
    unittest.main()
