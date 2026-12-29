"""Bitta videoni Telegram, Instagram va Facebook'ka joylaydi.

Avval hamma tarmoqda tayyorgarlik ko'riladi, keyin hammasi ketma-ket chiqariladi.
Tayyorgarlikda xato bo'lsa, hech qayerga hech narsa chiqmaydi.

telegram_post.py o'zgaruvchilariga qo'shimcha:
  PLATFORMS   vergul bilan: telegram,instagram,facebook
  META_TOKEN  Meta tokeni (faqat GitHub Secrets'da saqlanadi)
  META_IG_ID  Instagram biznes akkaunt raqami
"""
import json
import os
import sys
import tempfile
import time
from pathlib import Path

import requests

import telegram_post as tg
from telegram_post import MB, PostError

GRAPH = os.environ.get("META_GRAPH_BASE", "https://graph.facebook.com/v26.0")
POLL_SECONDS = 5
POLL_LIMIT = 120  # 10 daqiqa
IG_CAPTION_LIMIT = 2200


def meta(verb, url, token, unclear=False, **kwargs):
    """Meta'ga so'rov. unclear=True: javob kelmasa, post chiqqan bo'lishi mumkin."""
    if not url.startswith("http"):
        url = f"{GRAPH}/{url}"
    # Token URL'da emas, sarlavhada yuboriladi: xato matnlariga tushib qolmaydi.
    headers = {"Authorization": f"OAuth {token}", **kwargs.pop("headers", {})}
    try:
        response = requests.request(verb, url, headers=headers, timeout=(30, 600), **kwargs)
        body = response.json()
    except (requests.RequestException, ValueError):
        hint = " Qayta urinishdan oldin sahifani tekshiring: post chiqqan bo'lishi mumkin." if unclear else ""
        raise PostError("Meta tushunarli javob bermadi." + hint) from None
    if response.status_code >= 400 or "error" in body:
        error = body.get("error") or body.get("debug_info") or {}
        raise PostError(f"Meta rad etdi: {error.get('error_user_msg') or error.get('message') or 'sababi aytilmagan'}")
    return body


def upload(url, token, video):
    size = video.stat().st_size
    with open(video, "rb") as handle:
        meta("POST", url, token, data=handle, headers={"offset": "0", "file_size": str(size)})


def wait_until(check, name):
    for _ in range(POLL_LIMIT):
        if check():
            return
        time.sleep(POLL_SECONDS)
    raise PostError(f"{name} videoni juda uzoq qayta ishladi. Keyinroq urinib ko'ring.")


class Telegram:
    name = "Telegram"

    def __init__(self, env, caption):
        self.token = env.get("TELEGRAM_BOT_TOKEN", "").strip()
        self.chat = env.get("TELEGRAM_CHAT", "").strip()
        self.caption = caption
        if not self.token or not self.chat:
            raise PostError("Telegram tokeni yoki kanali ko'rsatilmagan.")
        if tg.text_length(caption) > tg.CAPTION_LIMIT:
            raise PostError(f"Telegram uchun matn uzun: chegara {tg.CAPTION_LIMIT} belgi.")

    def check(self):
        tg.check_access(self.token, self.chat)

    def prepare(self, video, info):
        self.video, self.info = video, info

    def publish(self):
        data = {"chat_id": self.chat, "caption": self.caption, "supports_streaming": "true",
                "width": self.info["width"], "height": self.info["height"],
                "duration": round(self.info["duration"])}
        with open(self.video, "rb") as handle:
            message = tg.call(self.token, "sendVideo", data, {"video": ("video.mp4", handle)})
        username = message["chat"].get("username")
        return f"https://t.me/{username}/{message['message_id']}" if username else "kanalda"


class MetaPlatform:
    def __init__(self, env, caption):
        self.user_token = env.get("META_TOKEN", "").strip()
        self.ig = env.get("META_IG_ID", "").strip()
        self.caption = caption
        if not self.user_token or not self.ig:
            raise PostError("META_TOKEN GitHub Secrets'ga qo'shilmagan yoki Instagram raqami yo'q.")

    def find_page(self):
        fields = "id,name,access_token,tasks,instagram_business_account"
        pages = meta("GET", "me/accounts", self.user_token, params={"fields": fields, "limit": 100})["data"]
        for page in pages:
            if page.get("instagram_business_account", {}).get("id") == self.ig:
                if "CREATE_CONTENT" not in page.get("tasks", ["CREATE_CONTENT"]):
                    raise PostError(f"Tokenda {page['name']} sahifasiga post joylash huquqi yo'q.")
                self.page, self.token = page["id"], page["access_token"]
                return page["name"]
        raise PostError("Token Intermed Instagram'i ulangan Facebook sahifani ko'rmayapti.")

    def require(self, *needed):
        rows = meta("GET", "me/permissions", self.user_token)["data"]
        granted = {row["permission"] for row in rows if row["status"] == "granted"}
        missing = [name for name in needed if name not in granted]
        if missing:
            raise PostError(f"Tokenda ruxsat yetishmaydi: {', '.join(missing)}")


class Instagram(MetaPlatform):
    name = "Instagram"

    def check(self):
        if len(self.caption) > IG_CAPTION_LIMIT:
            raise PostError(f"Instagram uchun matn uzun: chegara {IG_CAPTION_LIMIT} belgi.")
        self.find_page()
        self.require("instagram_basic", "instagram_content_publish")
        account = meta("GET", self.ig, self.token, params={"fields": "username"})
        print(f"Instagram: @{account['username']}, ruxsatlar joyida")

    def prepare(self, video, info):
        container = meta("POST", f"{self.ig}/media", self.token, data={
            "media_type": "REELS", "upload_type": "resumable", "caption": self.caption})
        self.container = container["id"]
        upload(container["uri"], self.token, video)

        def ready():
            state = meta("GET", self.container, self.token, params={"fields": "status_code,status"})
            if state["status_code"] in ("ERROR", "EXPIRED"):
                raise PostError(f"Instagram videoni qabul qilmadi: {state.get('status')}")
            return state["status_code"] == "FINISHED"
        wait_until(ready, self.name)

    def publish(self):
        post = meta("POST", f"{self.ig}/media_publish", self.token, unclear=True,
                    data={"creation_id": self.container})
        try:
            return meta("GET", post["id"], self.token, params={"fields": "permalink"})["permalink"]
        except (PostError, KeyError):
            return "profilda"  # Post chiqdi, faqat havolasi olinmadi.


class Facebook(MetaPlatform):
    name = "Facebook"

    def check(self):
        page = self.find_page()
        self.require("pages_show_list", "pages_read_engagement", "pages_manage_posts")
        print(f"Facebook: {page}, ruxsatlar joyida")

    def prepare(self, video, info):
        if not 3 <= info["duration"] <= 90:
            raise PostError("Facebook Reels 3-90 soniya bo'lishi kerak.")
        start = meta("POST", f"{self.page}/video_reels", self.token, data={"upload_phase": "start"})
        self.video_id = start["video_id"]
        upload(start["upload_url"], self.token, video)

    def publish(self):
        meta("POST", f"{self.page}/video_reels", self.token, unclear=True, data={
            "upload_phase": "finish", "video_id": self.video_id,
            "video_state": "PUBLISHED", "description": self.caption})

        def ready():
            status = meta("GET", self.video_id, self.token, params={"fields": "status"})["status"]
            if status.get("video_status") == "error" or any(
                    status.get(phase, {}).get("status") == "error"
                    for phase in ("processing_phase", "publishing_phase")):
                raise PostError(f"Facebook videoni chiqarmadi: {json.dumps(status)[:300]}")
            return status.get("publishing_phase", {}).get("status") == "complete"
        wait_until(ready, self.name)
        return f"https://www.facebook.com/reel/{self.video_id}"


PLATFORMS = {"telegram": Telegram, "instagram": Instagram, "facebook": Facebook}


def run(env):
    mode = env.get("MODE", "check").strip()
    if mode not in ("check", "publish"):
        raise PostError(f"Noma'lum rejim: {mode}")
    names = [name.strip() for name in env.get("PLATFORMS", "").split(",") if name.strip()]
    if not names or any(name not in PLATFORMS for name in names):
        raise PostError(f"Tarmoqlar noto'g'ri. Tanlang: {', '.join(PLATFORMS)}")
    caption = env.get("CAPTION", "").replace("\\n", "\n").strip()
    url = env.get("MEDIA_URL", "").strip()

    targets = [PLATFORMS[name](env, caption) for name in dict.fromkeys(names)]
    for target in targets:
        target.check()
    if not url:
        if mode == "publish":
            raise PostError("Joylash uchun video havolasi kerak.")
        return

    with tempfile.TemporaryDirectory() as temp:
        folder = Path(temp)
        tg.download(url, folder / "source")
        info = tg.probe(folder / "source")
        if info["photo"]:
            raise PostError("Bu dastur hozircha faqat video joylaydi.")
        if any(isinstance(target, Facebook) for target in targets) and not 3 <= info["duration"] <= 90:
            raise PostError("Facebook Reels 3-90 soniya bo'lishi kerak.")
        video = tg.prepare_video(folder / "source", info, folder)
        info = tg.probe(video)
        print(f"Video tayyor: {info['width']}x{info['height']}, {info['duration']:.0f} soniya, "
              f"{video.stat().st_size / MB:.1f} MB")
        if mode == "check":
            print("Tekshiruv o'tdi. Hech qayerga hech narsa joylanmadi.")
            return

        for target in targets:
            target.prepare(video, info)
            print(f"{target.name}: tayyor")
        failed = []
        for target in targets:
            try:
                print(f"{target.name}: joylandi {target.publish()}")
            except PostError as error:
                failed.append(target.name)
                print(f"::error::{target.name}: {error}")
        if failed:
            raise PostError(f"Chiqmadi: {', '.join(failed)}. Qayta urinishda faqat shularni tanlang.")


if __name__ == "__main__":
    try:
        run(os.environ)
    except PostError as error:
        print(f"::error::{error}")
        sys.exit(1)
