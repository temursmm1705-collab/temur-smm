"""Telegram kanaliga video, rasm yoki matn joylaydi.

Sozlamalar muhit o'zgaruvchilaridan olinadi:
  TELEGRAM_BOT_TOKEN  bot tokeni (faqat GitHub Secrets'da saqlanadi)
  TELEGRAM_CHAT       kanal, masalan @intermed_innovation_uz
  MODE                "check" (faqat tekshirish) yoki "publish" (joylash)
  MEDIA_URL           video yoki rasm havolasi (ixtiyoriy)
  CAPTION             post matni
"""
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import requests

API = os.environ.get("TELEGRAM_API_BASE", "https://api.telegram.org")
MB = 1024 * 1024
VIDEO_LIMIT = 49 * MB  # Telegram bot chegarasi 50 MB, ozgina zaxira bilan
PHOTO_LIMIT = 10 * MB
DOWNLOAD_LIMIT = 2048 * MB
CAPTION_LIMIT = 1024
TEXT_LIMIT = 4096


class PostError(Exception):
    """Foydalanuvchiga ko'rsatiladigan tushunarli xato."""


def text_length(text):
    """Telegram uzunlikni UTF-16 birliklarida sanaydi (emoji 2 ta)."""
    return len(text.encode("utf-16-le")) // 2


def call(token, method, data=None, files=None):
    # Xato matnida token bo'lgan URL chiqib ketmasligi uchun asl xato yashiriladi.
    try:
        response = requests.post(
            f"{API}/bot{token}/{method}", data=data, files=files, timeout=(30, 600)
        )
        body = response.json()
    except requests.Timeout:
        raise PostError(
            "Telegram vaqtida javob bermadi. Qayta ishga tushirishdan oldin "
            "kanalni tekshiring: post chiqqan bo'lishi mumkin."
        ) from None
    except (requests.RequestException, ValueError):
        raise PostError("Telegram bilan bog'lanib bo'lmadi.") from None
    if not body.get("ok"):
        raise PostError(f"Telegram rad etdi ({method}): {body.get('description')}")
    return body["result"]


def check_access(token, chat):
    bot = call(token, "getMe")
    print(f"Bot: @{bot['username']}")
    channel = call(token, "getChat", {"chat_id": chat})
    print(f"Kanal: {channel.get('title', chat)}")
    member = call(token, "getChatMember", {"chat_id": chat, "user_id": bot["id"]})
    allowed = member["status"] == "creator" or (
        member["status"] == "administrator" and member.get("can_post_messages")
    )
    if not allowed:
        raise PostError(
            f"@{bot['username']} bu kanalga post joylay olmaydi. Uni kanalga admin "
            "qiling va xabar joylash huquqini yoqing."
        )
    print("Ruxsat: bot kanalga post joylay oladi")


def direct_url(url):
    """Google Drive havolasini to'g'ridan-to'g'ri yuklash havolasiga aylantiradi."""
    if re.match(r"https://drive\.google\.com/", url):
        match = re.search(r"/d/([\w-]+)", url) or re.search(r"[?&]id=([\w-]+)", url)
        if not match:
            raise PostError("Drive havolasi papkaniki yoki noto'g'ri. Faylning havolasini bering.")
        return (
            "https://drive.usercontent.google.com/download"
            f"?id={match.group(1)}&export=download&confirm=t"
        )
    return url


def download(url, target):
    if not url.startswith(("https://", "http://127.0.0.1")):
        raise PostError("Havola https:// bilan boshlanishi kerak.")
    try:
        with requests.get(direct_url(url), stream=True, timeout=(30, 120)) as response:
            if response.status_code != 200:
                raise PostError(f"Fayl yuklanmadi (kod {response.status_code}). Havolani tekshiring.")
            if response.headers.get("Content-Type", "").startswith("text/html"):
                raise PostError(
                    "Havola fayl emas, sahifa ochdi. Drive'da faylga "
                    "'Havolasi bor har kim ko'ra oladi' ruxsatini bering."
                )
            size = 0
            with open(target, "wb") as output:
                for chunk in response.iter_content(MB):
                    size += len(chunk)
                    if size > DOWNLOAD_LIMIT:
                        raise PostError("Fayl 2 GB dan katta.")
                    output.write(chunk)
    except requests.RequestException:
        raise PostError("Faylni yuklab bo'lmadi. Havolani tekshiring.") from None
    print(f"Fayl yuklandi: {size / MB:.1f} MB")


def frame_rate(value):
    top, _, bottom = (value or "0/1").partition("/")
    return int(top) / int(bottom) if int(bottom or 1) else 0


def probe(path):
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        raise PostError("Bu fayl video ham, rasm ham emas yoki buzilgan.")
    info = json.loads(result.stdout)
    video = next((s for s in info["streams"] if s["codec_type"] == "video"), None)
    if not video:
        raise PostError("Faylda video yoki rasm topilmadi.")
    audio = next((s for s in info["streams"] if s["codec_type"] == "audio"), None)
    format_name = info["format"]["format_name"]
    return {
        "photo": format_name.endswith("_pipe") or format_name == "image2",
        "mp4": "mp4" in format_name,
        "duration": float(info["format"].get("duration", 0)),
        "width": video["width"],
        "height": video["height"],
        "codec": video["codec_name"],
        "pixels": video.get("pix_fmt"),
        "audio": audio["codec_name"] if audio else None,
        # Telefon videosi o'rtacha 30 kadrli bo'lsa ham, 120 deb belgilangan bo'lishi mumkin.
        "fps": max(frame_rate(video.get(key)) for key in ("avg_frame_rate", "r_frame_rate")),
        "rotated": any(s.get("rotation") for s in video.get("side_data_list", [])),
    }


def ffmpeg(*args):
    result = subprocess.run(["ffmpeg", "-y", "-v", "error", *args], capture_output=True, text=True)
    if result.returncode != 0:
        raise PostError(f"Videoni tayyorlab bo'lmadi: {result.stderr.strip()[-300:]}")


def prepare_video(source, info, folder):
    """Telegram'ga mos mp4 qaytaradi: kerak bo'lsagina siqadi."""
    target = folder / "telegram.mp4"
    compatible = (
        info["mp4"] and info["codec"] == "h264" and info["pixels"] in ("yuv420p", "yuvj420p")
        and info["audio"] in (None, "aac") and not info["rotated"]
    )
    if compatible and source.stat().st_size <= VIDEO_LIMIT:
        # Sifat o'zgarmaydi, faqat video yuklanib bo'lmasdan ochiladigan qilinadi.
        ffmpeg("-i", str(source), "-map", "0:v:0", "-map", "0:a:0?", "-c", "copy",
               "-movflags", "+faststart", str(target))
        if target.stat().st_size <= VIDEO_LIMIT:
            return target

    duration = max(info["duration"], 1)
    # Chegaraning 90% i: qolgani audio va konteyner uchun zaxira.
    budget = int(VIDEO_LIMIT * 8 * 0.9 / duration) - 128_000
    if budget < 500_000:
        raise PostError("Video juda uzun: 50 MB ga siqilsa, sifati buziladi.")
    bitrate = min(budget, 8_000_000)
    print("Video Telegram uchun moslanmoqda...")
    # Ko'p kadrli video 30 ga tushiriladi: tezroq siqiladi, har kadr sifatliroq chiqadi.
    limit_fps = "fps=30," if info["fps"] > 31 else ""
    ffmpeg("-i", str(source), "-map", "0:v:0", "-map", "0:a:0?",
           "-vf", limit_fps + "scale='if(gt(iw,ih),min(1920,iw),min(1080,iw))':-2,"
                  "pad=ceil(iw/2)*2:ceil(ih/2)*2,format=yuv420p",
           "-c:v", "libx264", "-preset", "medium", "-crf", "20",
           "-maxrate", str(bitrate), "-bufsize", str(bitrate),
           "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(target))
    if target.stat().st_size > VIDEO_LIMIT:
        raise PostError("Video siqilgandan keyin ham 50 MB dan katta.")
    return target


def run(env):
    token = env.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat = env.get("TELEGRAM_CHAT", "").strip()
    mode = env.get("MODE", "check").strip()
    url = env.get("MEDIA_URL", "").strip()
    # GitHub oynasida matn bir qatorda yoziladi, shuning uchun \n yangi qator bo'ladi.
    caption = env.get("CAPTION", "").replace("\\n", "\n").strip()
    if not token:
        raise PostError("TELEGRAM_BOT_TOKEN GitHub Secrets'ga qo'shilmagan.")
    if not chat:
        raise PostError("Kanal ko'rsatilmagan.")
    if mode not in ("check", "publish"):
        raise PostError(f"Noma'lum rejim: {mode}")

    limit = CAPTION_LIMIT if url else TEXT_LIMIT
    if text_length(caption) > limit:
        raise PostError(f"Matn uzun: {text_length(caption)} belgi, chegara {limit}.")

    check_access(token, chat)
    if not url and not caption:
        if mode == "publish":
            raise PostError("Joylash uchun havola yoki matn kerak.")
        return

    with tempfile.TemporaryDirectory() as temp:
        folder = Path(temp)
        method, data, media = "sendMessage", {"chat_id": chat, "text": caption}, None
        if url:
            source = folder / "source"
            download(url, source)
            info = probe(source)
            data = {"chat_id": chat, "caption": caption}
            if info["photo"]:
                if source.stat().st_size > PHOTO_LIMIT:
                    raise PostError("Rasm 10 MB dan katta.")
                method, media = "sendPhoto", ("photo", source, "photo.jpg")
            else:
                video = prepare_video(source, info, folder)
                final = probe(video)
                data.update(width=final["width"], height=final["height"],
                            duration=round(final["duration"]), supports_streaming="true")
                method, media = "sendVideo", ("video", video, "video.mp4")
                print(f"Video tayyor: {final['width']}x{final['height']}, "
                      f"{final['duration']:.0f} soniya, {video.stat().st_size / MB:.1f} MB")

        if mode == "check":
            print("Tekshiruv o'tdi. Kanalga hech narsa joylanmadi.")
            return
        if media:
            field, path, name = media
            with open(path, "rb") as handle:
                message = call(token, method, data, {field: (name, handle)})
        else:
            message = call(token, method, data)
        username = message["chat"].get("username")
        where = f"https://t.me/{username}/{message['message_id']}" if username else "kanalda"
        print(f"Joylandi: {where}")


if __name__ == "__main__":
    try:
        run(os.environ)
    except PostError as error:
        print(f"::error::{error}")
        sys.exit(1)
