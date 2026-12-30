"""Soxta Meta va Telegram serveri: haqiqiy sahifalarga hech narsa ketmaydi."""
import io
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
from PIL import Image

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
            "sendPhoto": {"ok": True, "result": {"message_id": 9, "chat": {"username": "t"}}},
            "sendMediaGroup": {"ok": True, "result": [{"message_id": 8, "chat": {"username": "t"}}]},
            "photos": {"id": "PHOTO"},
            "PHOTO": {"images": [{"width": 100, "source": "small"}, {"width": 1080, "source": "big"}]},
            "feed": {"id": "PAGE_1"},
            "token": {"access_token": "YT"} if STATE.get("google", True) else {"error": "invalid_grant"},
            "channels": {"items": [{"snippet": {"title": "Klinika"}}]},
            "up-yt": {"id": "YTID"},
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
        if method == "videos":
            state = json.loads(body)["status"]["privacyStatus"] if self.command == "PUT" else "private"
            reply = {"status": {"privacyStatus": state},
                     "items": [{"status": {"uploadStatus": STATE.get("yt", "processed")}}]}
        if method == STATE.get("fail"):
            code, reply = 400, {"error": {"message": "yo'q"}}
        data = STATE["video"] if method == "v.mp4" else json.dumps(reply).encode()
        if method.endswith(".png"):
            data, kind = STATE["photo"], "image/png"
        if method == "folder":
            data, kind = STATE["folder"].encode(), "text/html"
        self.send_response(code)
        self.send_header("Content-Type", "video/mp4" if method == "v.mp4" else kind)
        self.send_header("Location", base + "/up-yt")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = do_PUT = do_DELETE = handle_any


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
        picture = io.BytesIO()
        Image.new("RGBA", (2160, 2700), (255, 0, 0, 0)).save(picture, "PNG")
        cls.photo = picture.getvalue()

    def setUp(self):
        CALLS.clear()
        STATE.clear()
        STATE.update(granted=ALL, ig="FINISHED", video=self.video, photo=self.photo)
        for module, name, value in ((tp, "API", self.base), (post_all, "GRAPH", self.base),
                                    (post_all, "YOUTUBE", self.base),
                                    (post_all, "GOOGLE_TOKEN", self.base + "/token")):
            self.addCleanup(setattr, module, name, getattr(module, name))
            setattr(module, name, value)

    def go(self, mode="publish", platforms="telegram,instagram,facebook", media="/v.mp4"):
        post_all.run({"MODE": mode, "PLATFORMS": platforms, "CAPTION": "Bir\\nikki",
                      "MEDIA_URL": " ".join(self.base + part for part in media.split()), "TELEGRAM_BOT_TOKEN": "T", "TELEGRAM_CHAT": "@t",
                      "YT_CLIENT_ID": "I", "YT_CLIENT_SECRET": "S", "YT_REFRESH_TOKEN": "R",
                      "META_TOKEN": "USERTOKEN", "META_IG_ID": "IG"})

    def published(self):
        return [path.rsplit("/", 1)[1] for _, path, form, _ in CALLS
                if path.endswith(("sendVideo", "sendMediaGroup", "sendPhoto", "media_publish", "feed")) or form.get("upload_phase") == "finish"]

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

    def test_carousel_everywhere(self):
        self.go(media="/1.png /2.png /3.png")
        self.assertEqual(self.published(), ["sendMediaGroup", "media_publish", "feed"])
        boxes = [form for _, path, form, _ in CALLS if path == "/IG/media"]
        self.assertEqual([box.get("image_url") for box in boxes], ["big"] * 3 + [None])
        self.assertEqual(boxes[-1]["children"], "BOX,BOX,BOX")
        self.assertEqual(boxes[-1]["caption"], "Bir\nikki")
        feed = next(form for _, path, form, _ in CALLS if path == "/PAGE/feed")
        self.assertEqual(len(json.loads(feed["attached_media"])), 3)

    def test_single_photo(self):
        self.go(media="/1.png")
        self.assertEqual(self.published(), ["sendPhoto", "media_publish", "feed"])

    def test_rehearsal_publishes_nothing(self):
        for media in ("/1.png /2.png", "/v.mp4"):
            self.go("sinov", media=media)
        self.assertEqual(self.published(), [])
        self.assertTrue(any(path == "/IG/media" for _, path, _, _ in CALLS))

    def test_carousel_limits(self):
        with self.assertRaisesRegex(tp.PostError, "11 ta"):
            self.go(media=" ".join(["/1.png"] * 11))
        with self.assertRaisesRegex(tp.PostError, "2-fayl rasm emas"):
            self.go(media="/1.png /v.mp4")
        self.assertEqual(self.published(), [])

    def test_photo_is_flattened_and_resized(self):
        with tempfile.TemporaryDirectory() as temp:
            source, target = Path(temp) / "a", Path(temp) / "b.jpg"
            source.write_bytes(self.photo)
            self.assertEqual(post_all.prepare_photo(source, target), (1440, 1800))
            self.assertEqual(Image.open(target).getpixel((5, 5)), (255, 255, 255))

    def youtube_calls(self):
        return [verb for verb, path, _, _ in CALLS if path.endswith("/videos") and verb != "GET"]

    def test_youtube_uploads_private_then_opens(self):
        self.go(platforms="telegram,youtube")
        self.assertEqual(self.youtube_calls(), ["POST", "PUT"])
        self.assertIn("/up-yt", [path for _, path, _, _ in CALLS])

    def test_youtube_rehearsal_and_failure_remove_private_copy(self):
        self.go("sinov", platforms="youtube")
        self.assertEqual(self.youtube_calls(), ["POST", "DELETE"])
        CALLS.clear()
        STATE["yt"] = "rejected"
        with self.assertRaisesRegex(tp.PostError, "qabul qilmadi"):
            self.go(platforms="youtube,telegram")
        self.assertEqual(self.youtube_calls(), ["POST", "DELETE"])
        self.assertEqual(self.published(), [])

    def test_youtube_refuses_photo_and_bad_key(self):
        with self.assertRaisesRegex(tp.PostError, "faqat video"):
            self.go(platforms="youtube", media="/1.png")
        STATE["google"] = False
        with self.assertRaisesRegex(tp.PostError, "invalid_grant"):
            self.go(platforms="youtube")

    def test_folder_order(self):
        STATE["folder"] = "".join(
            f'<div class="flip-entry" id="entry-{key}"><div class="flip-entry-title">{name}</div></div>'
            for key, name in (("C", "10.jpg"), ("A", "1.jpg"), ("B", "2.jpg")))
        self.addCleanup(setattr, post_all, "DRIVE_FOLDER", post_all.DRIVE_FOLDER)
        post_all.DRIVE_FOLDER = self.base + "/folder"
        links = post_all.media_links("https://drive.google.com/drive/folders/XYZ?usp=sharing")
        self.assertEqual([link.split("/")[5] for link in links], ["A", "B", "C"])


if __name__ == "__main__":
    unittest.main()
