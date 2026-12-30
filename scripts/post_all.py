"""Video, rasm yoki rasmli karuselni Telegram, Instagram va Facebook'ka joylaydi.

Avval hamma tarmoqda tayyorgarlik ko'riladi, keyin hammasi ketma-ket chiqariladi.
Tayyorgarlikda xato bo'lsa, hech qayerga hech narsa chiqmaydi.

telegram_post.py o'zgaruvchilariga qo'shimcha:
  MODE        yana bitta rejim: "sinov" — fayllar tarmoqlarga yuklanadi, lekin chiqarilmaydi
  MEDIA_URL   karusel uchun bir nechta fayl havolasi yoki bitta Drive papka havolasi
  PLATFORMS   vergul bilan: telegram,instagram,facebook,youtube
  TITLE       YouTube sarlavhasi (bo'sh bo'lsa, matnning birinchi qatori)
  YT_CLIENT_ID, YT_CLIENT_SECRET, YT_REFRESH_TOKEN  YouTube kaliti (GitHub Secrets)
  META_TOKEN  Meta tokeni (faqat GitHub Secrets'da saqlanadi)
  META_IG_ID  Instagram biznes akkaunt raqami
"""
import html
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path

import requests
from PIL import Image, ImageOps

import telegram_post as tg
from telegram_post import MB, PostError

GRAPH = os.environ.get("META_GRAPH_BASE", "https://graph.facebook.com/v26.0")
POLL_SECONDS = 5
POLL_LIMIT = 120  # 10 daqiqa
IG_CAPTION_LIMIT = 2200
GOOGLE_TOKEN = os.environ.get("GOOGLE_TOKEN_BASE", "https://oauth2.googleapis.com/token")
YOUTUBE = os.environ.get("YOUTUBE_API_BASE", "https://www.googleapis.com")
SHORTS_SECONDS = 180
MAX_PHOTOS = 10
PHOTO_WIDTH = 1440
DRIVE_FOLDER = os.environ.get("DRIVE_FOLDER_BASE", "https://drive.google.com/embeddedfolderview")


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
    raise PostError(f"{name} faylni juda uzoq qayta ishladi. Keyinroq urinib ko'ring.")


def natural(name):
    """2.jpg fayli 10.jpg dan oldin turishi uchun."""
    return [int(part) if part.isdigit() else part.lower() for part in re.split(r"(\d+)", name)]


def folder_files(url):
    """Ochiq Drive papkasidagi fayllar, nomi bo'yicha tartiblangan."""
    folder = re.search(r"/folders/([\w-]+)", url).group(1)
    try:
        page = requests.get(DRIVE_FOLDER, params={"id": folder}, timeout=(30, 60))
    except requests.RequestException:
        raise PostError("Drive papkasini ochib bo'lmadi.") from None
    found = re.findall(r'id="entry-([\w-]+)".*?flip-entry-title">([^<]*)<', page.text, re.S)
    if page.status_code != 200 or not found:
        raise PostError("Drive papkasi bo'sh yoki yopiq. Papkaga 'Havolasi bor har kim "
                        "ko'ra oladi' ruxsatini bering.")
    files = sorted(((html.unescape(name), key) for key, name in found), key=lambda f: natural(f[0]))
    print("Papkadagi tartib: " + ", ".join(name for name, _ in files))
    return [f"https://drive.google.com/file/d/{key}/view" for _, key in files]


def media_links(text):
    links = [link for link in re.split(r"[\s,]+", text) if link]
    if len(links) == 1 and re.search(r"drive\.google\.com/.*/folders/", links[0]):
        links = folder_files(links[0])
    if len(links) > MAX_PHOTOS:
        raise PostError(f"Karuselda ko'pi bilan {MAX_PHOTOS} ta rasm bo'ladi, sizda {len(links)} ta.")
    return links


def prepare_photo(source, target):
    """Hamma tarmoqqa mos JPEG: to'g'ri burilgan, shaffof joyi oq, eni 1440 gacha."""
    try:
        with Image.open(source) as opened:
            image = ImageOps.exif_transpose(opened).convert("RGBA")
    except (OSError, Image.DecompressionBombError):
        raise PostError("Rasm ochilmadi. JPG yoki PNG formatida saqlang.") from None
    canvas = Image.new("RGB", image.size, "white")
    canvas.paste(image, mask=image.getchannel("A"))
    if canvas.width > PHOTO_WIDTH:
        height = round(canvas.height * PHOTO_WIDTH / canvas.width)
        canvas = canvas.resize((PHOTO_WIDTH, height), Image.LANCZOS)
    canvas.save(target, "JPEG", quality=95, subsampling=0)
    return canvas.size


def load_media(text, folder):
    """{"photos": [...]} yoki {"video": yo'l, "info": {...}} qaytaradi."""
    links = media_links(text)
    photos, sizes = [], []
    for number, link in enumerate(links, 1):
        source = folder / f"source{number}"
        tg.download(link, source)
        info = tg.probe(source)
        if not info["photo"]:
            if len(links) > 1:
                raise PostError(f"{number}-fayl rasm emas. Karuselda hozircha faqat rasm bo'ladi.")
            video = tg.prepare_video(source, info, folder)
            info = tg.probe(video)
            print(f"Video tayyor: {info['width']}x{info['height']}, {info['duration']:.0f} soniya, "
                  f"{video.stat().st_size / MB:.1f} MB")
            return {"video": video, "info": info, "source": source}
        photo = folder / f"photo{number}.jpg"
        sizes.append(prepare_photo(source, photo))
        photos.append(photo)
        print(f"{number}-rasm tayyor: {sizes[-1][0]}x{sizes[-1][1]}")
    ratios = [width / height for width, height in sizes]
    if max(ratios) - min(ratios) > 0.01:
        print("::warning::Rasmlar o'lchami har xil. Instagram hammasini birinchi rasmga qarab qirqadi.")
    return {"photos": photos, "ratios": ratios}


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

    def prepare(self, media):
        self.media = media

    def publish(self):
        if "photos" in self.media:
            message = self.send_photos(self.media["photos"])
        else:
            info = self.media["info"]
            data = {"chat_id": self.chat, "caption": self.caption, "supports_streaming": "true",
                    "width": info["width"], "height": info["height"],
                    "duration": round(info["duration"])}
            with open(self.media["video"], "rb") as handle:
                message = tg.call(self.token, "sendVideo", data, {"video": ("video.mp4", handle)})
        username = message["chat"].get("username")
        return f"https://t.me/{username}/{message['message_id']}" if username else "kanalda"

    def send_photos(self, photos):
        files = {f"photo{n}": (photo.name, photo.read_bytes()) for n, photo in enumerate(photos)}
        if len(photos) == 1:
            return tg.call(self.token, "sendPhoto", {"chat_id": self.chat, "caption": self.caption},
                           {"photo": files["photo0"]})
        album = [{"type": "photo", "media": f"attach://{name}"} for name in files]
        album[0]["caption"] = self.caption
        return tg.call(self.token, "sendMediaGroup",
                       {"chat_id": self.chat, "media": json.dumps(album)}, files)[0]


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

    def upload_photo(self, photo):
        """Rasmni sahifaga chiqarmasdan yuklaydi va raqamini qaytaradi."""
        with open(photo, "rb") as handle:
            return meta("POST", f"{self.page}/photos", self.token, data={"published": "false"},
                        files={"source": (photo.name, handle, "image/jpeg")})["id"]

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

    def prepare(self, media):
        if "photos" in media:
            return self.prepare_photos(media)
        container = meta("POST", f"{self.ig}/media", self.token, data={
            "media_type": "REELS", "upload_type": "resumable", "caption": self.caption})
        self.container = container["id"]
        upload(container["uri"], self.token, media["video"])
        self.wait_container(self.container)

    def prepare_photos(self, media):
        if not all(0.74 <= ratio <= 1.92 for ratio in media["ratios"]):
            raise PostError("Instagram uchun rasm juda uzun yoki juda keng. 1080x1350 o'lchamni ishlating.")
        # Instagram rasmni faqat ochiq havoladan oladi, shuning uchun u avval
        # sahifaga yashirin yuklanadi va Meta bergan havola ishlatiladi.
        urls = []
        for photo in media["photos"]:
            images = meta("GET", self.upload_photo(photo), self.token, params={"fields": "images"})["images"]
            urls.append(max(images, key=lambda image: image["width"])["source"])
        if len(urls) == 1:
            data = {"image_url": urls[0], "caption": self.caption}
        else:
            children = [meta("POST", f"{self.ig}/media", self.token,
                             data={"image_url": url, "is_carousel_item": "true"})["id"] for url in urls]
            for child in children:
                self.wait_container(child)
            data = {"media_type": "CAROUSEL", "children": ",".join(children), "caption": self.caption}
        self.container = meta("POST", f"{self.ig}/media", self.token, data=data)["id"]
        self.wait_container(self.container)

    def wait_container(self, container):
        def ready():
            state = meta("GET", container, self.token, params={"fields": "status_code,status"})
            if state["status_code"] in ("ERROR", "EXPIRED"):
                raise PostError(f"Instagram faylni qabul qilmadi: {state.get('status')}")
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

    def prepare(self, media):
        self.photos = [self.upload_photo(photo) for photo in media.get("photos", [])]
        if self.photos:
            return
        if not 3 <= media["info"]["duration"] <= 90:
            raise PostError("Facebook Reels 3-90 soniya bo'lishi kerak.")
        start = meta("POST", f"{self.page}/video_reels", self.token, data={"upload_phase": "start"})
        self.video_id = start["video_id"]
        upload(start["upload_url"], self.token, media["video"])

    def publish(self):
        if self.photos:
            attached = json.dumps([{"media_fbid": photo} for photo in self.photos])
            post = meta("POST", f"{self.page}/feed", self.token, unclear=True,
                        data={"message": self.caption, "attached_media": attached})
            return f"https://www.facebook.com/{post['id']}"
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


class YouTube:
    name = "YouTube"

    def __init__(self, env, caption):
        keys = ("YT_CLIENT_ID", "YT_CLIENT_SECRET", "YT_REFRESH_TOKEN")
        self.keys = [env.get(key, "").strip() for key in keys]
        missing = [key for key, value in zip(keys, self.keys) if not value]
        if missing:
            raise PostError(f"GitHub Secrets'da yo'q: {', '.join(missing)}")
        self.caption = caption
        first_line = caption.split("\n")[0]
        # YouTube sarlavha va tavsifda < va > belgilarini qabul qilmaydi.
        self.title = re.sub("[<>]", "", env.get("TITLE", "").strip() or first_line)
        self.video_id = None

    def call(self, verb, path, unclear=False, **kwargs):
        url = path if path.startswith("http") else f"{YOUTUBE}/{path}"
        headers = {"Authorization": f"Bearer {self.token}", **kwargs.pop("headers", {})}
        try:
            response = requests.request(verb, url, headers=headers, timeout=(30, 900), **kwargs)
            body = response.json() if response.content else {}
        except (requests.RequestException, ValueError):
            hint = " Qayta urinishdan oldin kanalni tekshiring." if unclear else ""
            raise PostError("YouTube tushunarli javob bermadi." + hint) from None
        if response.status_code >= 400:
            message = body.get("error", {}).get("message", "sababi aytilmagan")
            raise PostError(f"YouTube rad etdi: {message}")
        return response, body

    def check(self):
        client, secret, refresh = self.keys
        try:
            body = requests.post(GOOGLE_TOKEN, timeout=(30, 60), data={
                "client_id": client, "client_secret": secret,
                "refresh_token": refresh, "grant_type": "refresh_token"}).json()
        except (requests.RequestException, ValueError):
            raise PostError("Google bilan bog'lanib bo'lmadi.") from None
        if "access_token" not in body:
            raise PostError(f"Google YouTube kalitini qabul qilmadi: {body.get('error')}. "
                            "Kalitni qaytadan olish kerak bo'lishi mumkin.")
        self.token = body["access_token"]
        _, channels = self.call("GET", "youtube/v3/channels", params={"part": "snippet", "mine": "true"})
        if not channels.get("items"):
            raise PostError("Bu Google akkauntida YouTube kanal topilmadi.")
        print(f"YouTube: {channels['items'][0]['snippet']['title']}, ruxsatlar joyida")

    def check_media(self, media):
        if "photos" in media:
            raise PostError("YouTube faqat video qabul qiladi.")
        if not self.title or len(self.title) > 100:
            raise PostError("YouTube sarlavhasi 1-100 belgi bo'lishi kerak. TITLE maydonini to'ldiring.")
        info = media["info"]
        if info["width"] > info["height"] or info["duration"] > SHORTS_SECONDS:
            print("::warning::Video Shorts emas, oddiy video bo'lib chiqadi.")

    def prepare(self, media):
        """Asl sifatdagi videoni yopiq holatda yuklaydi, publish() uni ochadi."""
        source = media["source"]
        resource = {
            "snippet": {"title": self.title, "description": re.sub("[<>]", "", self.caption),
                        "categoryId": "22"},
            "status": {"privacyStatus": "private", "selfDeclaredMadeForKids": False}}
        start, _ = self.call(
            "POST", "upload/youtube/v3/videos", json=resource,
            params={"uploadType": "resumable", "part": "snippet,status"},
            headers={"X-Upload-Content-Type": "video/*",
                     "X-Upload-Content-Length": str(source.stat().st_size)})
        with open(source, "rb") as handle:
            _, video = self.call("PUT", start.headers["Location"], data=handle,
                                 headers={"Content-Type": "video/*"})
        self.video_id = video["id"]

        def ready():
            _, found = self.call("GET", "youtube/v3/videos", params={"part": "status", "id": self.video_id})
            status = found["items"][0]["status"] if found.get("items") else {}
            if status.get("uploadStatus") in ("failed", "rejected"):
                raise PostError("YouTube videoni qabul qilmadi: "
                                f"{status.get('failureReason') or status.get('rejectionReason')}")
            return status.get("uploadStatus") == "processed"
        wait_until(ready, self.name)

    def publish(self):
        status = {"privacyStatus": "public", "selfDeclaredMadeForKids": False}
        _, video = self.call("PUT", "youtube/v3/videos", unclear=True, params={"part": "status"},
                             json={"id": self.video_id, "status": status})
        link = f"https://www.youtube.com/watch?v={self.video_id}"
        self.video_id = None
        if video["status"]["privacyStatus"] != "public":
            raise PostError(f"video yuklandi, lekin yopiq qoldi: {link}")
        return link

    def discard(self):
        """Chiqarilmagan yopiq nusxani kanaldan o'chiradi."""
        if self.video_id:
            self.call("DELETE", "youtube/v3/videos", params={"id": self.video_id})
            self.video_id = None


PLATFORMS = {"telegram": Telegram, "instagram": Instagram, "facebook": Facebook, "youtube": YouTube}


def discard(targets):
    for target in targets:
        if isinstance(target, YouTube):
            try:
                target.discard()
            except PostError as error:
                print(f"::warning::Yopiq nusxa YouTube'da qoldi: {error}")


def run(env):
    mode = env.get("MODE", "check").strip()
    if mode not in ("check", "sinov", "publish"):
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
        if mode != "check":
            raise PostError("Video yoki rasm havolasi kerak.")
        return

    with tempfile.TemporaryDirectory() as temp:
        media = load_media(url, Path(temp))
        duration = media["info"]["duration"] if "info" in media else None
        if duration and "facebook" in names and not 3 <= duration <= 90:
            raise PostError("Facebook Reels 3-90 soniya bo'lishi kerak.")
        for target in targets:
            if isinstance(target, YouTube):
                target.check_media(media)
        if mode == "check":
            print("Tekshiruv o'tdi. Hech qayerga hech narsa joylanmadi.")
            return

        try:
            for target in targets:
                target.prepare(media)
                print(f"{target.name}: tayyor")
        except PostError:
            discard(targets)
            raise
        if mode == "sinov":
            discard(targets)
            print("Sinov o'tdi: tarmoqlar faylni qabul qildi. Hech narsa chiqarilmadi.")
            return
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
