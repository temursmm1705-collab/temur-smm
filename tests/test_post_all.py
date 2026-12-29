"""Soxta Meta va Telegram serveri: haqiqiy sahifalarga hech narsa ketmaydi."""
import json
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))
import post_all
import telegram_post as tp

ALL = ["instagram_basic", "instagram_content_publish", "pages_show_list",
       "pages_read_engagement", "pages_manage_posts"]
CALLS, STATE = [], {}


class Fake(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def handle_any(self):
        path = urlparse(self.path).path
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        form = {k: v[0] for k, v in parse_qs(body.decode("latin1")).items()} if len(body) < 5000 else {}
        base = f"http://127.0.0.1:{self.server.server_port}"
        CALLS.append((self.command, path, form, self.headers.get("Authorization")))
        method = path.rsplit("/", 1)[1]
        code, kind = 200, "application/json"
        page = {"id": "PAGE", "name": "Klinika", "access_token": "PAGETOKEN", "tasks": ["CREATE_CONTENT"],
                "instagram_business_account": {"id": "IG"}}
        reply = {
            "getMe": {"ok": True, "result": {"id": 1, "username": "b"}},
            "getChat": {"ok": True, "result": {"title": "T"}},
            "getChatMember": {"ok": True, "result": {"status": "creator"}},
            "sendVideo": {"ok": True, "result": {"message_id": 7, "chat": {"username": "t"}}},
            "accounts": {"data": [page]},
            "permissions": {"data": [{"permission": p, "status": "granted"} for p in STATE["granted"]]},
            "IG": {"username": "intermed"},
            "media": {"id": "BOX", "uri": base + "/up-ig"},
            "up-ig": {"success": True},
            "up-fb": {"success": True},
            "BOX": {"status_code": STATE["ig"], "status": "s"},
            "media_publish": {"id": "POST"},
            "POST": {"permalink": "https://instagram.com/reel/x"},
            "video_reels": {"video_id": "VID", "upload_url": base + "/up-fb", "success": True},
            "VID": {"status": {"publishing_phase": {"status": "complete"}}},
        }.get(method)
        if method == STATE.get("fail"):
            code, reply = 400, {"error": {"message": "yo'q"}}
        data = STATE["video"] if method == "v.mp4" else json.dumps(reply).encode()
        self.send_response(code)
        self.send_header("Content-Type", "video/mp4" if method == "v.mp4" else kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = handle_any


class PostAllTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        server = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{server.server_port}"
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "v.mp4"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=108x192:r=30:d=4",
                            "-pix_fmt", "yuv420p", str(path)], check=True)
            cls.video = path.read_bytes()

    def setUp(self):
        CALLS.clear()
        STATE.clear()
        STATE.update(granted=ALL, ig="FINISHED", video=self.video)
        for module, name, value in ((tp, "API", self.base), (post_all, "GRAPH", self.base)):
            self.addCleanup(setattr, module, name, getattr(module, name))
            setattr(module, name, value)

    def go(self, mode="publish", platforms="telegram,instagram,facebook"):
        post_all.run({"MODE": mode, "PLATFORMS": platforms, "CAPTION": "Bir\\nikki",
                      "MEDIA_URL": self.base + "/v.mp4", "TELEGRAM_BOT_TOKEN": "T", "TELEGRAM_CHAT": "@t",
                      "META_TOKEN": "USERTOKEN", "META_IG_ID": "IG"})

    def published(self):
        return [path.rsplit("/", 1)[1] for _, path, form, _ in CALLS
                if path.endswith(("sendVideo", "media_publish")) or form.get("upload_phase") == "finish"]

    def test_check_only_reads(self):
        self.go("check")
        meta_posts = [c for c in CALLS if c[0] == "POST" and "/botT/" not in c[1]]
        self.assertEqual(meta_posts, [])
        self.assertEqual(self.published(), [])

    def test_publish_everywhere(self):
        self.go()
        self.assertEqual(self.published(), ["sendVideo", "media_publish", "video_reels"])
        container = next(c for c in CALLS if c[1] == "/IG/media")
        self.assertEqual(container[2]["caption"], "Bir\nikki")
        self.assertEqual(container[3], "OAuth PAGETOKEN")

    def test_preparation_failure_publishes_nothing(self):
        STATE["ig"] = "ERROR"
        with self.assertRaisesRegex(tp.PostError, "qabul qilmadi"):
            self.go()
        self.assertEqual(self.published(), [])

    def test_missing_permission(self):
        STATE["granted"] = ALL[:1]
        with self.assertRaisesRegex(tp.PostError, "instagram_content_publish"):
            self.go()
        self.assertEqual(self.published(), [])

    def test_one_failure_does_not_stop_others(self):
        STATE["fail"] = "media_publish"
        with self.assertRaisesRegex(tp.PostError, "Chiqmadi: Instagram"):
            self.go()
        self.assertEqual(self.published(), ["sendVideo", "media_publish", "video_reels"])

    def test_single_platform(self):
        self.go(platforms="facebook")
        self.assertEqual(self.published(), ["video_reels"])


if __name__ == "__main__":
    unittest.main()
