import os
import re
import sys
import json
import html
import time
import shutil
import tempfile
import uuid
import subprocess


def _auto_update_tools():
    """TikTok/Snapchat/Instagram change their sites all the time and yt-dlp / gallery-dl ship fixes within days.
    On every start the bot upgrades both to the newest version, so a redeploy/restart on Render is enough to pick up
    a fix (set AUTO_UPDATE_TOOLS=0 to switch this off). Never stops the bot from starting if it fails."""
    if os.environ.get("AUTO_UPDATE_TOOLS", "1") == "0":
        return
    try:
        proc = subprocess.run([sys.executable, "-m", "pip", "install", "-q", "--no-cache-dir", "--upgrade",
                               "yt-dlp", "gallery-dl"], capture_output=True, text=True, timeout=150)
        print("[UPDATE] yt-dlp / gallery-dl upgrade finished" if proc.returncode == 0
              else f"[UPDATE] upgrade skipped: {(proc.stderr or '')[-200:]}")
    except Exception as e:
        print(f"[UPDATE] upgrade skipped: {e}")


_auto_update_tools()

import requests
import telebot
import yt_dlp
from concurrent.futures import ThreadPoolExecutor
from flask import Flask
from threading import Thread, Event

# Show print() output in Render's logs immediately (otherwise Python holds it back and only errors appear).
try:
    sys.stdout.reconfigure(line_buffering=True)
    sys.stderr.reconfigure(line_buffering=True)
except Exception:
    pass

# Pillow is optional: it is only used to make sure every picture is in a format/size Telegram accepts.
try:
    from PIL import Image
    PIL_AVAILABLE = True
except ImportError:
    PIL_AVAILABLE = False

# --- COOKIE ENVIRONMENT CHECK ---
if os.environ.get("YOUTUBE_COOKIES"):
    with open("cookies.txt", "w") as f:
        f.write(os.environ.get("YOUTUBE_COOKIES"))

def add_instagram_session_cookie():
    """Simple Instagram login: put just the value of your Instagram 'sessionid' cookie in the INSTAGRAM_SESSIONID
    environment variable. It is added to cookies.txt (next to any cookies already there) for yt-dlp and gallery-dl."""
    session_id = (os.environ.get("INSTAGRAM_SESSIONID") or "").strip().strip('"').strip("'")
    if not session_id:
        return
    existing = ""
    if os.path.exists("cookies.txt"):
        with open("cookies.txt", "r", errors="ignore") as cf:
            existing = cf.read()
    if not existing.lstrip().startswith("#"):
        existing = "# Netscape HTTP Cookie File\n" + existing
    if not existing.endswith("\n"):
        existing += "\n"
    with open("cookies.txt", "w") as cf:
        cf.write(existing + f".instagram.com\tTRUE\t/\tTRUE\t2000000000\tsessionid\t{session_id}\n")

add_instagram_session_cookie()


def add_tiktok_session_cookie():
    """OPTIONAL: some TikTok videos ('may not be comfortable for some audiences', age-restricted ones) can only be
    opened by a logged-in visitor. Put the value of the 'sessionid' cookie of a (spare) TikTok account in the
    TIKTOK_SESSIONID environment variable and yt-dlp, gallery-dl and the TikTok page reader will use it."""
    session_id = (os.environ.get("TIKTOK_SESSIONID") or "").strip().strip('"').strip("'")
    if not session_id:
        return
    existing = ""
    if os.path.exists("cookies.txt"):
        with open("cookies.txt", "r", errors="ignore") as cf:
            existing = cf.read()
    if not existing.lstrip().startswith("#"):
        existing = "# Netscape HTTP Cookie File\n" + existing
    if not existing.endswith("\n"):
        existing += "\n"
    with open("cookies.txt", "w") as cf:
        cf.write(existing + f".tiktok.com\tTRUE\t/\tTRUE\t2000000000\tsessionid\t{session_id}\n"
                            f".tiktok.com\tTRUE\t/\tTRUE\t2000000000\tsessionid_ss\t{session_id}\n")


add_tiktok_session_cookie()

# --- KEEP ALIVE WEB SERVER (For 24/7 Cloud Hosting) ---
app = Flask('')

@app.route('/')
def home():
    return "Bot is running live 24/7!"

def run():
    port = int(os.environ.get("PORT", 8080))
    app.run(host='0.0.0.0', port=port)

def keep_alive():
    t = Thread(target=run)
    t.start()

# --- HIDDEN SECRETS & ENVIRONMENT VARIABLES ---
BOT_TOKEN = os.environ.get("BOT_TOKEN")
ADMIN_ID = os.environ.get("ADMIN_ID")
CHANNEL_ID = os.environ.get("CHANNEL_ID")
RAPIDAPI_KEY = os.environ.get("RAPIDAPI_KEY")

# --- NON-SENSITIVE CONFIGURATION ---
BOT_CAPTION = "Downloaded via @Mediagrab001_Bot"
PINTEREST_API_HOST = "pinterest-video-and-image-downloader.p.rapidapi.com"
USER_FILE = "users.txt"

bot = telebot.TeleBot(BOT_TOKEN)

HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36'
}

# --- TELEGRAM CHANNEL CLOUD STORAGE SYNC ---
def sync_from_telegram():
    """Restores users.txt from the pinned file in your Private Telegram Channel upon server start/restart."""
    if not CHANNEL_ID or CHANNEL_ID == "YOUR_CHANNEL_ID_HERE":
        print("⚠️ Channel ID not configured. Skipping cloud database restore.")
        return

    try:
        chat = bot.get_chat(CHANNEL_ID)
        if chat.pinned_message and chat.pinned_message.document:
            file_info = bot.get_file(chat.pinned_message.document.file_id)
            downloaded_file = bot.download_file(file_info.file_path)
            with open(USER_FILE, 'wb') as f:
                f.write(downloaded_file)
            print("✅ Successfully restored user database from Telegram Channel!")
    except Exception as e:
        print(f"Cloud DB restore log: {e}")

def sync_to_telegram():
    """Uploads updated users.txt database to your Private Channel and pins it."""
    if not CHANNEL_ID or CHANNEL_ID == "YOUR_CHANNEL_ID_HERE":
        return

    try:
        if os.path.exists(USER_FILE):
            with open(USER_FILE, 'rb') as doc:
                msg = bot.send_document(CHANNEL_ID, doc, caption="📦 Lifetime User Database Backup")
            bot.pin_chat_message(CHANNEL_ID, msg.message_id)
            print("☁️ Database backed up to Telegram Channel!")
    except Exception as e:
        print(f"Cloud DB backup error: {e}")

# --- HELPER FUNCTIONS FOR USER STORAGE ---
def save_user(chat_id):
    """Saves new user chat IDs automatically and syncs to cloud storage."""
    chat_id = str(chat_id)
    if not os.path.exists(USER_FILE):
        open(USER_FILE, "w").close()
        
    with open(USER_FILE, "r") as f:
        users = f.read().splitlines()
        
    if chat_id not in users:
        with open(USER_FILE, "a") as f:
            f.write(f"{chat_id}\n")
        # Back up to Telegram channel in the background
        Thread(target=sync_to_telegram).start()

def get_all_users():
    """Retrieves all saved user IDs."""
    if not os.path.exists(USER_FILE):
        return []
    with open(USER_FILE, "r") as f:
        return f.read().splitlines()

def unshorten_url(url):
    """Expands short links like pin.it cleanly."""
    try:
        response = requests.get(url, headers=HEADERS, allow_redirects=True, timeout=10)
        final = response.url
        # Some sites bounce server visitors to a login / captcha page. That address is useless, so keep the real link.
        if any(k in final.lower() for k in ("/login", "captcha", "/verify", "accounts/login")):
            return url
        return final
    except Exception:
        return url

# =====================================================================================
# --- PHOTO / SLIDESHOW ENGINE (TikTok slides, Instagram, Facebook, X/Twitter, ...) ---
# =====================================================================================
TELEGRAM_ALBUM_LIMIT = 10                 # Telegram only accepts 2-10 pictures per album
TG_PHOTO_MAX_BYTES = 10 * 1024 * 1024     # Telegram's limit for a picture sent as "photo"
TG_PHOTO_MAX_SIDES = 10000                # width + height limit for "photo"
TG_PHOTO_MAX_RATIO = 20                   # longest side / shortest side limit for "photo"
MAX_VIDEO_BYTES = 50 * 1024 * 1024        # Telegram's bot upload limit
PHOTO_EXTS = ('.jpg', '.jpeg', '.png', '.webp')
VIDEO_EXTS = ('.mp4', '.mov', '.m4v', '.webm', '.mkv')
MAX_DOWNLOAD_BYTES = 400 * 1024 * 1024    # we download up to this size; anything above 50 MB is compressed before sending


class PhotoProgress:
    """Shows 'sending photo…' at the top of the chat for as long as the work takes
    (Telegram clears that indicator after ~5s, so it is refreshed in the background),
    plus an optional small status message that is removed again when everything is sent."""

    def __init__(self, chat_id, action='upload_photo'):
        self.chat_id = chat_id
        self.action = action
        self._stop = Event()
        self._status_id = None

    def _loop(self):
        while not self._stop.is_set():
            try:
                bot.send_chat_action(self.chat_id, self.action)
            except Exception:
                pass
            self._stop.wait(4)

    def say(self, text):
        """Create (or update) the status message."""
        try:
            if self._status_id is None:
                self._status_id = bot.send_message(self.chat_id, text).message_id
            else:
                bot.edit_message_text(text, self.chat_id, self._status_id)
        except Exception:
            pass

    def __enter__(self):
        Thread(target=self._loop, daemon=True).start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        if self._status_id is not None:
            try:
                bot.delete_message(self.chat_id, self._status_id)
            except Exception:
                pass
        return False


def tg_call(func, *args, **kwargs):
    """Runs a Telegram call and politely waits + retries when Telegram answers 'too many requests' (429)."""
    for attempt in range(4):
        try:
            return func(*args, **kwargs)
        except telebot.apihelper.ApiTelegramException as e:
            if e.error_code == 429 and attempt < 3:
                wait = 5
                try:
                    wait = int(e.result_json.get("parameters", {}).get("retry_after", 5))
                except Exception:
                    pass
                time.sleep(min(wait, 30) + 1)
                continue
            raise


def sniff_image_ext(data):
    """Looks at the first bytes to tell if the download is really a picture (and which kind)."""
    if data[:3] == b'\xff\xd8\xff':
        return 'jpg'
    if data[:8] == b'\x89PNG\r\n\x1a\n':
        return 'png'
    if data[:4] == b'RIFF' and data[8:12] == b'WEBP':
        return 'webp'
    return None


def download_image(url, dest_dir, idx):
    """Downloads one picture (url can also be a list of alternatives to try in order). Returns the file path."""
    candidates = url if isinstance(url, (list, tuple)) else [url]
    last_err = None
    for attempt in range(3):
        for candidate in candidates:
            try:
                r = requests.get(candidate, headers=HEADERS, timeout=60)
                r.raise_for_status()
                ext = sniff_image_ext(r.content)
                if not ext:
                    raise ValueError("download is not a picture (blocked or expired link?)")
                path = os.path.join(dest_dir, f"photo_{idx:03d}.{ext}")
                with open(path, "wb") as f:
                    f.write(r.content)
                return path
            except Exception as e:
                last_err = e
        time.sleep(1)
    raise last_err


def download_images(urls, dest_dir):
    """Downloads many pictures at once, keeping their order. Pictures that fail are skipped (and logged)."""
    def one(item):
        idx, u = item
        try:
            return download_image(u, dest_dir, idx)
        except Exception as e:
            print(f"[PHOTO] Could not download picture {idx}: {e}")
            return None

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(one, enumerate(urls, 1)))
    return [p for p in results if p]


def download_video(url, dest_dir, idx):
    """Downloads one video file (refuses anything above Telegram's 50 MB bot limit)."""
    path = os.path.join(dest_dir, f"video_{idx:02d}.mp4")
    with requests.get(url, headers=HEADERS, stream=True, timeout=60) as r:
        r.raise_for_status()
        total = 0
        with open(path, "wb") as f:
            for chunk in r.iter_content(chunk_size=256 * 1024):
                total += len(chunk)
                if total > MAX_VIDEO_BYTES:
                    raise ValueError("video is too large for Telegram")
                f.write(chunk)
    return path


def prepare_photo(path):
    """Makes sure Telegram accepts the picture as a real photo (JPEG/PNG, <=10 MB, width+height <= 10000).
    Returns (path_to_send, send_as_file). Odd formats (WEBP etc.) are converted to JPEG and giant pictures are
    shrunk. Pictures that can't be a 'photo' at all (e.g. extremely tall) are sent as a file so nothing is lost."""
    size = os.path.getsize(path)
    if not PIL_AVAILABLE:
        return path, size > TG_PHOTO_MAX_BYTES
    try:
        with Image.open(path) as im:
            im.load()
            w, h = im.size
            fmt = im.format
            if max(w, h) / max(1, min(w, h)) > TG_PHOTO_MAX_RATIO:
                return path, True
            if fmt in ('JPEG', 'PNG') and size <= TG_PHOTO_MAX_BYTES and (w + h) <= TG_PHOTO_MAX_SIDES:
                return path, False

            if (w + h) > TG_PHOTO_MAX_SIDES:
                scale = TG_PHOTO_MAX_SIDES / (w + h) * 0.98
                im = im.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.LANCZOS)
            im = im.convert("RGB")
            out = os.path.splitext(path)[0] + "_tg.jpg"
            quality = 92
            while True:
                im.save(out, "JPEG", quality=quality, optimize=True)
                if os.path.getsize(out) <= TG_PHOTO_MAX_BYTES or quality <= 60:
                    break
                quality -= 10
            return out, os.path.getsize(out) > TG_PHOTO_MAX_BYTES
    except Exception as e:
        print(f"[PHOTO] Could not inspect {path}: {e}")
        return path, size > TG_PHOTO_MAX_BYTES


def _send_photo_chunk(chat_id, paths, caption):
    """Sends 1 photo, or 2-10 photos as one album. Files are opened here so a retry starts from a clean file."""
    handles = []
    try:
        if len(paths) == 1:
            f = open(paths[0], 'rb')
            handles.append(f)
            bot.send_photo(chat_id, f, caption=caption or None, parse_mode="HTML")
        else:
            media = []
            for idx, p in enumerate(paths):
                f = open(p, 'rb')
                handles.append(f)
                cap = caption if idx == 0 else None
                media.append(telebot.types.InputMediaPhoto(f, caption=cap or None, parse_mode="HTML"))
            bot.send_media_group(chat_id, media)
    finally:
        for f in handles:
            try:
                f.close()
            except Exception:
                pass


def _send_documents(chat_id, paths, caption):
    """Last resort for pictures Telegram refuses as 'photo': send them as files so the user still gets them."""
    for idx, p in enumerate(paths):
        with open(p, 'rb') as f:
            bot.send_document(chat_id, f, caption=(caption if idx == 0 else None) or None, parse_mode="HTML")


def _video_duration(path):
    """Length of a video in seconds (None when ffprobe is missing or cannot tell)."""
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                              "-of", "default=nw=1:nk=1", path], capture_output=True, text=True, timeout=30).stdout
        return float(out.strip())
    except Exception:
        return None


def shrink_video_for_telegram(path):
    """Telegram bots cannot send files above 50 MB. Instead of failing, re-encode the video so it fits.
    Returns the path of the smaller file, or None when that is not possible (no ffmpeg / extremely long video)."""
    if not shutil.which("ffmpeg"):
        return None
    duration = _video_duration(path)
    if not duration or duration <= 0:
        return None
    target_bits = MAX_VIDEO_BYTES * 0.92 * 8
    video_kbps = int(target_bits / duration / 1000) - 96          # 96 kbps is kept for the sound
    if video_kbps < 120:
        return None
    out = os.path.splitext(path)[0] + "_small.mp4"
    cmd = ["ffmpeg", "-y", "-i", path, "-vf", "scale='min(1280,iw)':-2", "-c:v", "libx264", "-preset", "veryfast",
           "-b:v", f"{video_kbps}k", "-maxrate", f"{int(video_kbps * 1.25)}k", "-bufsize", f"{video_kbps * 2}k",
           "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", out]
    try:
        subprocess.run(cmd, capture_output=True, timeout=420)
    except Exception as e:
        print(f"[VIDEO] compression failed: {e}")
        return None
    if os.path.exists(out) and 0 < os.path.getsize(out) <= MAX_VIDEO_BYTES:
        return out
    return None


def send_video_smart(chat_id, path):
    """Sends a video no matter what: compresses it when it is over 50 MB and, if Telegram refuses it as a 'video',
    sends the very same file as a document so the user still gets it."""
    send_path = path
    if os.path.getsize(path) > MAX_VIDEO_BYTES:
        send_path = shrink_video_for_telegram(path)
        if not send_path:
            raise ValueError("video is over Telegram's 50 MB limit and could not be compressed")
    try:
        with open(send_path, 'rb') as video:
            bot.send_video(chat_id, video, caption=BOT_CAPTION, parse_mode="HTML", supports_streaming=True)
    except telebot.apihelper.ApiTelegramException as e:
        if e.error_code == 429:
            raise
        print(f"[VIDEO] Telegram refused it as a video ({e}); sending it as a file instead.")
        with open(send_path, 'rb') as doc:
            bot.send_document(chat_id, doc, caption=BOT_CAPTION, parse_mode="HTML")


def _send_video_file(chat_id, path):
    send_video_smart(chat_id, path)


def send_photo_files(chat_id, paths, caption=BOT_CAPTION):
    """Sends ANY number of pictures, in order: albums of up to 10 (Telegram's limit), caption on the first one."""
    as_photo, as_file = [], []
    for p in paths:
        send_path, send_as_file = prepare_photo(p)
        (as_file if send_as_file else as_photo).append(send_path)

    first = True
    for i in range(0, len(as_photo), TELEGRAM_ALBUM_LIMIT):
        chunk = as_photo[i:i + TELEGRAM_ALBUM_LIMIT]
        cap = caption if first else None
        try:
            tg_call(_send_photo_chunk, chat_id, chunk, cap)
        except telebot.apihelper.ApiTelegramException as e:
            print(f"[PHOTO] Telegram refused the album ({e}); sending the pictures as files instead.")
            tg_call(_send_documents, chat_id, chunk, cap)
        first = False
        if i + TELEGRAM_ALBUM_LIMIT < len(as_photo):
            time.sleep(1)   # be gentle with Telegram's flood limits between albums

    if as_file:
        tg_call(_send_documents, chat_id, as_file, caption if first else None)


def send_media_files(chat_id, paths):
    """Sends a mixed list of downloaded files: pictures first (as albums), then videos one by one."""
    photos = [p for p in paths if p.lower().endswith(PHOTO_EXTS)]
    videos = [p for p in paths if p not in photos]
    if photos:
        bot.send_chat_action(chat_id, 'upload_photo')
        send_photo_files(chat_id, photos)
    for v_path in videos:
        bot.send_chat_action(chat_id, 'upload_video')
        tg_call(_send_video_file, chat_id, v_path)


def send_photo_urls(chat_id, image_urls):
    """Downloads every picture from a list of direct links and sends them all to the chat.
    Used for TikTok slideshows. Raises if NOTHING could be downloaded so the caller can try another engine."""
    os.makedirs("downloads", exist_ok=True)
    work_dir = tempfile.mkdtemp(prefix="photos_", dir="downloads")
    try:
        with PhotoProgress(chat_id) as progress:
            count = len(image_urls)
            progress.say(f"📸 Sending {count} photo{'s' if count != 1 else ''}, please wait...")
            paths = download_images(image_urls, work_dir)
            if not paths:
                raise Exception("none of the photos could be downloaded")
            try:
                send_photo_files(chat_id, paths)
            except Exception as e:
                # Some photos may already be delivered, so do NOT fall back to another engine (it would send duplicates).
                print(f"[PHOTO] Sending to Telegram failed: {e}")
                bot.send_message(chat_id, "⚠️ I got the photos but Telegram would not accept them. Please try again in a moment.")
                return
            if len(paths) < count:
                bot.send_message(chat_id, f"⚠️ Sent {len(paths)} of {count} photos (the rest could not be downloaded).")
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


# --- PHOTO SOURCES -------------------------------------------------------------------
def _tikwm_ok(res):
    return isinstance(res, dict) and res.get("code") == 0 and "data" in res


def _tikwm_call(host, url):
    try:
        res = requests.get(f"https://{host}/api/", params={'url': url}, headers=HEADERS, timeout=10).json()
        return res if isinstance(res, dict) else {"code": -1, "msg": "unexpected answer"}
    except Exception as e:
        return {"code": -1, "msg": f"request failed: {str(e)[:80]}"}


def tikwm_lookup(raw_url):
    """Asks TikWM about a TikTok post. Its free API allows ~1 request/second, so wait and retry if it says 'limit'."""
    # FAST on purpose: one plain request like the original bot (10 s timeout). Only two quick extra chances:
    # when TikWM says 'limit' wait ~1 s and ask again, and when it gives an empty / broken answer or does not
    # answer at all, ask its second web address (tikwm.com without www). A failed request is reported in res["msg"].
    res = _tikwm_call("www.tikwm.com", raw_url)
    if _tikwm_ok(res):
        return res
    msg = str(res.get("msg", "")).lower()
    if "limit" in msg:
        time.sleep(1.2)
        return _tikwm_call("www.tikwm.com", raw_url)
    if (not msg) or "request failed" in msg or "unexpected" in msg:
        return _tikwm_call("tikwm.com", raw_url)
    return res                                # a real answer such as 'url parsing failed' will not change on a 2nd try


def _find_key(obj, key):
    """First value stored under `key` anywhere inside nested dicts/lists (the answer's nesting differs between APIs)."""
    if isinstance(obj, dict):
        if key in obj and isinstance(obj[key], dict):
            return obj[key]
        for v in obj.values():
            found = _find_key(v, key)
            if found is not None:
                return found
    elif isinstance(obj, list):
        for v in obj:
            found = _find_key(v, key)
            if found is not None:
                return found
    return None


RAPID_TIKTOK_HOSTS = ("tiktok-scraper7.p.rapidapi.com",     # 'TikTok Scraper' by TikWM  (free plan: 300 requests/month)
                      "tiktok-api23.p.rapidapi.com")        # 'TikTok API' by Lundehund   (free plan: 100 requests/month)


def _rapid_tiktok_one(host, url, resolved_url):
    """Asks ONE RapidAPI TikTok service and returns TikWM's format {"code":0,"data":{...}} (or code -1 + msg)."""
    headers = {"x-rapidapi-host": host, "x-rapidapi-key": RAPIDAPI_KEY}
    try:
        if "scraper7" in host:                      # TikWM's own RapidAPI: answers exactly like TikWM
            r = requests.get(f"https://{host}/", params={'url': url, 'hd': 1}, headers=headers, timeout=12)
        else:                                       # TikTok API (Lundehund): needs the video id, answers in TikTok's format
            m = re.search(r'/(?:video|photo)/(\d{8,})', (resolved_url or "") + " " + url)
            if not m:
                return {"code": -1, "msg": "no video id in the link"}
            r = requests.get(f"https://{host}/api/post/detail", params={'videoId': m.group(1)}, headers=headers, timeout=12)
        if r.status_code in (401, 403):
            return {"code": -1, "msg": f"said {r.status_code} (not subscribed, wrong key, or monthly limit used up)"}
        if r.status_code == 429:
            return {"code": -1, "msg": "said 429 (rate or monthly limit reached)"}
        data = r.json()
        if "scraper7" in host:
            return data if isinstance(data, dict) else {"code": -1, "msg": "unexpected answer"}
        item = _find_key(data, "itemStruct")
        if not item:
            return {"code": -1, "msg": "no video data in the answer"}
        videos, images = _tiktok_item_media(item)
        if images:
            return {"code": 0, "data": {"images": [urls[0] for urls in images if urls]}}
        if videos:
            return {"code": 0, "data": {"play": videos[0], "hdplay": videos[1] if len(videos) > 1 else None,
                                        "wmplay": videos[2] if len(videos) > 2 else None}}
        return {"code": -1, "msg": "answer had no playable video"}
    except Exception as e:
        return {"code": -1, "msg": f"request failed: {str(e)[:80]}"}


def tiktok_rapidapi_lookup(url, resolved_url=None, errors=None):
    """OPTIONAL backups for TikTok, used ONLY when RAPIDAPI_KEY is set and TikWM / the TikTok page / yt-dlp all failed
    (so the free monthly quotas are only spent when they can help). It asks the services in order and moves on to the
    next one when a service fails or its quota is used up. One RapidAPI key works for every API you subscribed to
    (the same RAPIDAPI_KEY as Pinterest). TIKTOK_API_HOST can override the list (comma separated). Never raises."""
    if not RAPIDAPI_KEY:
        return {}
    hosts = [h.strip() for h in (os.environ.get("TIKTOK_API_HOST") or "").split(",") if h.strip()] or list(RAPID_TIKTOK_HOSTS)
    clean = (resolved_url or "").split("?")[0]
    first_url = clean if ("/video/" in clean or "/photo/" in clean) else url      # long tracking part removed
    res = {}
    for host in hosts:
        res = _rapid_tiktok_one(host, first_url, resolved_url)
        if _tikwm_ok(res):
            return res
        if errors is not None:
            errors.append(f"RapidAPI {host.split('.')[0]}: {str(res.get('msg', 'no answer'))[:100]}")
    return res


def list_media_files(folder):
    """Pictures + videos found in a folder, in the order they were downloaded (videos over 50 MB are skipped)."""
    found = []
    for root, _dirs, files in os.walk(folder):
        for name in files:
            full = os.path.join(root, name)
            low = name.lower()
            if low.endswith(PHOTO_EXTS):
                found.append(full)
            elif low.endswith(VIDEO_EXTS) and os.path.getsize(full) <= MAX_DOWNLOAD_BYTES:   # >50 MB gets compressed when sent
                found.append(full)
    found.sort(key=lambda p: (os.stat(p).st_mtime_ns, p))
    return found


def instagram_cookies_present():
    """True when cookies.txt exists and contains Instagram login cookies."""
    try:
        with open("cookies.txt", "r", errors="ignore") as cf:
            return "instagram.com" in cf.read()
    except Exception:
        return False


def run_gallery_dl(url, work_dir, timeout=150):
    """gallery-dl knows TikTok photo posts, Instagram posts/carousels, Facebook photos/albums and X/Twitter images,
    which yt-dlp cannot download. Uses cookies.txt automatically when it exists."""
    cmd = [sys.executable, "-m", "gallery_dl", "-D", work_dir, "--no-mtime",
           "-o", "extractor.tiktok.audio=false"]
    if os.path.exists("cookies.txt"):
        cmd += ["--cookies", "cookies.txt"]
    cmd.append(url)
    low_url = url.lower()
    if ("instagram.com" in low_url or "instagr.am" in low_url) and not instagram_cookies_present():
        timeout = min(timeout, 25)      # without a login Instagram just stalls gallery-dl, so do not wait 150 s
    elif "instagram.com" not in low_url and "instagr.am" not in low_url:
        timeout = min(timeout, 45)      # every other site answers within seconds or not at all
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    files = list_media_files(work_dir)
    if not files:
        tail = (proc.stderr or proc.stdout or "").strip()[-400:]
        raise Exception(f"gallery-dl found nothing (exit {proc.returncode}): {tail}")
    return files


def fetch_twitter_media(url, work_dir):
    """X/Twitter photos (and videos) through the public FxTwitter API - works without any login."""
    m = re.search(r'(?:twitter|x)\.com/([^/?#]+)/status(?:es)?/(\d+)', url, re.I) or \
        re.search(r'()/status(?:es)?/(\d+)', url)
    if not m:
        raise Exception("not a tweet link")
    screen_name = m.group(1) or "i"
    res = requests.get(f"https://api.fxtwitter.com/{screen_name}/status/{m.group(2)}", headers=HEADERS, timeout=30).json()
    media = ((res.get("tweet") or {}).get("media") or {}).get("all") or []

    photo_urls = []
    for item in media:
        if item.get("type") == "photo" and item.get("url"):
            u = item["url"]
            orig = u + ("&" if "?" in u else "?") + "name=orig"
            photo_urls.append([orig, u])          # try the original quality first, then the normal one
    files = download_images(photo_urls, work_dir)

    for idx, item in enumerate(media, 1):
        if item.get("type") in ("video", "gif") and item.get("url"):
            try:
                files.append(download_video(item["url"], work_dir, idx))
            except Exception as e:
                print(f"[TWITTER] video skipped: {e}")
    if not files:
        raise Exception("tweet has no downloadable media")
    return files


def _ig_walk(obj):
    """Yields every dict found anywhere inside a parsed JSON structure."""
    stack = [obj]
    while stack:
        cur = stack.pop()
        if isinstance(cur, dict):
            yield cur
            stack.extend(cur.values())
        elif isinstance(cur, list):
            stack.extend(cur)


def _ig_node_to_media(node):
    """One Instagram slide (any of the JSON shapes Instagram uses) -> ('video'|'photo', url) or None."""
    if not isinstance(node, dict):
        return None
    video = None
    if node.get("is_video") or node.get("video_url") or node.get("video_versions"):
        video = node.get("video_url")
        if not video:
            versions = node.get("video_versions") or []
            if versions and isinstance(versions[0], dict):
                video = versions[0].get("url")
    image = node.get("display_url")
    if not image:
        cands = (node.get("image_versions2") or {}).get("candidates") or []
        if cands and isinstance(cands[0], dict):
            image = cands[0].get("url")
    if not image:
        res = node.get("display_resources") or []
        if res and isinstance(res[-1], dict):
            image = res[-1].get("src")
    if video:
        return ("video", video)
    if image:
        return ("photo", image)
    return None


def parse_instagram_embed_media(page):
    """Reads the REAL slide list out of Instagram's embed page (the data is JSON hidden inside the page, often
    escaped twice). Returns [('photo'|'video', url), ...] in slide order, or [] when the page has no such data."""
    roots = []
    decoder = json.JSONDecoder()

    # 1) "contextJSON":"{...}"  - a JSON document stored inside a JSON string
    for m in re.finditer(r'"contextJSON"\s*:\s*"((?:[^"\\]|\\.)*)"', page):
        try:
            roots.append(json.loads(json.loads('"' + m.group(1) + '"')))
        except Exception:
            pass

    # 2) window.__additionalDataLoaded('extra', {...})
    for m in re.finditer(r'__additionalDataLoaded\s*\(\s*[^,]+,\s*', page):
        try:
            obj, _ = decoder.raw_decode(page[m.end():])
            roots.append(obj)
        except Exception:
            pass

    # 3) a plain "shortcode_media":{...} object anywhere in the page (also after removing one level of escaping)
    for text in (page, page.replace('\\"', '"').replace('\\/', '/')):
        for m in re.finditer(r'"(?:xdt_)?shortcode_media"\s*:\s*(?=\{)', text):
            try:
                obj, _ = decoder.raw_decode(text[m.end():])
                roots.append({"shortcode_media": obj})
            except Exception:
                pass

    # A carousel lists all its slides in edge_sidecar_to_children (or carousel_media): take the longest list found
    best = []
    for root in roots:
        for node in _ig_walk(root):
            slides = None
            edges = node.get("edge_sidecar_to_children")
            if isinstance(edges, dict):
                slides = [e.get("node") for e in (edges.get("edges") or []) if isinstance(e, dict)]
            elif isinstance(node.get("carousel_media"), list):
                slides = node["carousel_media"]
            if slides:
                media = [x for x in (_ig_node_to_media(s) for s in slides) if x]
                if len(media) > len(best):
                    best = media
    if best:
        return best

    # Not a carousel: a single picture or video
    for root in roots:
        for node in _ig_walk(root):
            for key in ("shortcode_media", "xdt_shortcode_media"):
                if isinstance(node.get(key), dict):
                    one = _ig_node_to_media(node[key])
                    if one:
                        return [one]
    return []


def scrape_instagram_post_images(page):
    """Last-resort scan of the raw embed page for post pictures (not profile pictures), without duplicates."""
    text = page.replace('\\/', '/').replace('\\u0026', '&').replace('&amp;', '&')
    seen, urls = set(), []
    for u in re.findall(r'https://[A-Za-z0-9.\-]*(?:cdninstagram\.com|fbcdn\.net)/[^\s"\'<>\\]+', text):
        key = u.split('?')[0]
        if '-15/' not in key or key in seen:       # '-15' = post pictures, '-19' = profile pictures
            continue
        if not key.lower().endswith(('.jpg', '.jpeg', '.png', '.webp')):
            continue
        seen.add(key)
        urls.append(u)
    return urls


def fetch_instagram_embed(url, work_dir, strict=False):
    """Best-effort without login: reads Instagram's public embed page of the post and returns ALL its slides
    (pictures and videos). With strict=True it only accepts the real slide list (never a thumbnail guess)."""
    m = re.search(r'instagram\.com/(?:[^/?#]+/)?(?:p|reel|reels|tv)/([A-Za-z0-9_-]+)', url, re.I)
    if not m:
        raise Exception("not an Instagram post link")
    r = requests.get(f"https://www.instagram.com/p/{m.group(1)}/embed/captioned/", headers=HEADERS, timeout=30)
    r.raise_for_status()
    page = r.text

    # Step 1: the real slide list hidden in the page (carousel -> every slide, in order)
    try:
        media = parse_instagram_embed_media(page)
    except Exception as e:
        print(f"[IG-EMBED] could not read the slide data: {e}")
        media = []
    print(f"[IG-EMBED] {m.group(1)}: page {len(page)} bytes, contextJSON={'contextJSON' in page}, "
          f"sidecar={'edge_sidecar_to_children' in page}, slides found={len(media)}")
    if media:
        photo_urls = [u for kind, u in media if kind == "photo"]
        files = download_images(photo_urls, work_dir) if photo_urls else []
        for idx, (kind, u) in enumerate(media, 1):
            if kind == "video":
                try:
                    files.append(download_video(u, work_dir, idx))
                except Exception as e:
                    print(f"[IG-EMBED] video slide {idx} skipped: {e}")
        if files:
            return files
    if strict:
        raise Exception("embed page had no readable slide list")

    # Step 2 (old behaviour, kept): picture links found by simple text search
    body = page.replace('\\"', '"').replace('\\/', '/')

    found = [u.replace('\\u0026', '&') for u in re.findall(r'"display_url"\s*:\s*"([^"]+)"', body)]
    if not found:
        found = [html.unescape(u) for u in re.findall(r'class="EmbeddedMediaImage"[^>]*?\ssrc="([^"]+)"', body)]
    urls = []
    for u in found:
        if u.startswith("http") and u not in urls:
            urls.append(u)

    # Step 3: if a plain scan of the page sees more post pictures than the search above, use that (more slides)
    scanned = scrape_instagram_post_images(page)
    if len(scanned) > len(urls):
        print(f"[IG-EMBED] page scan found {len(scanned)} pictures instead of {len(urls)}")
        urls = scanned

    files = download_images(urls, work_dir)
    if not files:
        raise Exception("embed page had no pictures")
    return files


def instagram_preview_slide(code, n):
    """Asks Instagram for the link-preview page of slide number n of a post (what Facebook/Telegram see, works without
    a login). Returns ('ok', image_url, video_url), ('out_of_range', None, None) or ('none', None, None)."""
    meta_headers = {
        'User-Agent': 'facebookexternalhit/1.1 (+http://www.facebook.com/externalhit_uatext.php)',
        'Accept-Language': 'en-US,en;q=0.9'
    }
    r = requests.get(f"https://www.instagram.com/p/{code}/", params={"img_index": n},
                     headers=meta_headers, timeout=30, allow_redirects=True)
    body = r.text
    if re.search(r'media number out of range', body, re.I):
        return ('out_of_range', None, None)
    image = video = None
    junk = ("rsrc.php", "static.xx.fbcdn.net", "static.cdninstagram.com")
    for tag in re.findall(r'<meta\b[^>]*>', body, flags=re.I):
        prop = re.search(r'(?:property|name)=["\']([^"\']+)["\']', tag, re.I)
        cont = re.search(r'content=["\']([^"\']+)["\']', tag, re.I)
        if not prop or not cont:
            continue
        p, u = prop.group(1).lower(), html.unescape(cont.group(1))
        if not u.startswith("http") or any(j in u for j in junk):
            continue
        if p == 'og:image' and not image:
            image = u
        elif p in ('og:video', 'og:video:secure_url', 'og:video:url') and not video:
            video = u
    if image or video:
        return ('ok', image, video)
    return ('none', None, None)


def fetch_instagram_preview_slides(url, work_dir):
    """Instagram carousels without a login: asks for slide 1, 2, 3... of the post's preview page and collects each
    slide's picture (or video) until Instagram says 'Media number out of range'."""
    m = re.search(r'instagram\.com/(?:[^/?#]+/)?p/([A-Za-z0-9_-]+)', url, re.I)
    if not m:
        raise Exception("not an Instagram photo/carousel post link")
    code = m.group(1)
    slides, seen = [], set()
    for n in range(1, 11):
        status, image, video = instagram_preview_slide(code, n)
        if status != 'ok':
            break
        key = (video or image).split('?')[0]
        if key in seen:            # Instagram ignored the slide number and showed the same thing again
            break
        seen.add(key)
        slides.append((image, video))
        time.sleep(0.4)
    print(f"[IG-PREVIEW] {code}: {len(slides)} slide(s) found through the preview pages")
    files = []
    for idx, (image, video) in enumerate(slides, 1):
        done = False
        if video:
            try:
                files.append(download_video(video, work_dir, idx))
                done = True
            except Exception as e:
                print(f"[IG-PREVIEW] slide {idx} video skipped: {e}")
        if not done and image:
            try:
                files.append(download_image(image, work_dir, idx))
            except Exception as e:
                print(f"[IG-PREVIEW] slide {idx} picture skipped: {e}")
    if not files:
        raise Exception("preview pages gave no usable slide")
    return files


def fetch_page_meta_images(url, work_dir):
    """Last resort for public photo posts (e.g. Facebook): reads the og:image picture(s) the page shows to link previews."""
    low = url.lower()
    if any(k in low for k in ("/reel", "/videos/", "/video/", "/watch", "fb.watch", "/tv/")):
        raise Exception("video link - a thumbnail would be the wrong thing to send")
    meta_headers = {
        'User-Agent': 'facebookexternalhit/1.1 (+http://www.facebook.com/externalhit_uatext.php)',
        'Accept-Language': 'en-US,en;q=0.9'
    }
    r = requests.get(url, headers=meta_headers, timeout=30, allow_redirects=True)
    body = r.text
    if re.search(r'property=["\']og:video', body, re.I):
        raise Exception("page is a video - a thumbnail would be the wrong thing to send")

    urls = []
    for tag in re.findall(r'<meta\b[^>]*>', body, flags=re.I):
        if re.search(r'(?:property|name)=["\']og:image(?::url)?["\']', tag, re.I):
            c = re.search(r'content=["\']([^"\']+)["\']', tag, re.I)
            if c:
                u = html.unescape(c.group(1))
                junk = ("rsrc.php", "static.xx.fbcdn.net", "static.cdninstagram.com")
                if u.startswith("http") and u not in urls and not any(j in u for j in junk):
                    urls.append(u)
    files = download_images(urls, work_dir)
    if not files:
        raise Exception("page has no usable picture")
    return files


def find_fuller_media_set(raw_url, resolved_url, have_files, skip_names=()):
    """MULTI-SLIDE FIX: an engine can 'succeed' while returning only part of a post (typically yt-dlp giving just
    the FIRST slide of an Instagram carousel, or only the video of a tweet that also has photos). This asks the
    other engines whether the post really holds MORE pictures/videos than `have_files`.
    Returns (files, work_dir) when a fuller set was found (caller must delete work_dir after sending),
    otherwise (None, None). Nothing is ever sent from here."""
    low = resolved_url.lower()
    is_x = "twitter.com" in low or "x.com" in low
    is_instagram = "instagram.com" in low or "instagr.am" in low
    have_count = len(have_files)
    have_video = any(not str(p).lower().endswith(PHOTO_EXTS) for p in have_files)

    engines = []
    if is_x:
        engines.append(("FxTwitter", lambda d: fetch_twitter_media(resolved_url, d)))
    elif is_instagram:
        if re.search(r'/(?:reel|reels|tv)/', low):
            return None, None          # reels are always a single video, nothing to look for
        if have_count > 1 and not instagram_cookies_present():
            return None, None          # already got several slides (and no login to find more with)
        engines.append(("gallery-dl", lambda d: run_gallery_dl(resolved_url, d)))
        if raw_url != resolved_url:
            engines.append(("gallery-dl (original link)", lambda d: run_gallery_dl(raw_url, d)))
        engines.append(("Instagram preview slides", lambda d: fetch_instagram_preview_slides(resolved_url, d)))
        if not have_video:
            engines.append(("Instagram embed", lambda d: fetch_instagram_embed(resolved_url, d)))
        else:                          # first slide is a video: only accept the embed page's real slide list (no thumbnails)
            engines.append(("Instagram embed", lambda d: fetch_instagram_embed(resolved_url, d, strict=True)))
    else:
        return None, None

    os.makedirs("downloads", exist_ok=True)
    skip_gallery = any(str(n).startswith("gallery-dl") for n in skip_names)
    for name, engine in engines:
        if name in skip_names or (skip_gallery and name.startswith("gallery-dl")):
            continue
        work_dir = tempfile.mkdtemp(prefix="more_", dir="downloads")
        try:
            files = engine(work_dir)
        except Exception as e:
            print(f"[MULTI-SLIDE] {name} could not add more for {resolved_url}: {e}")
            shutil.rmtree(work_dir, ignore_errors=True)
            continue
        if files and len(files) > have_count:
            print(f"[MULTI-SLIDE] {name} found {len(files)} item(s) instead of {have_count}")
            return files, work_dir
        shutil.rmtree(work_dir, ignore_errors=True)
    return None, None


# =====================================================================================
# --- EXTRA ENGINES: TIKTOK PAGE READER, SNAPCHAT, ANY-PAGE VIDEO, YT-DLP "BROWSER MODE" ---
# These work even when the owner switched "allow downloads" OFF: that switch only hides the download button in the
# app. The video itself is still in the public page / CDN, which is what these engines read.
# =====================================================================================
DESKTOP_HEADERS = {
    'User-Agent': HEADERS['User-Agent'],
    'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8',
    'Accept-Language': 'en-US,en;q=0.9',
}
MOBILE_HEADERS = {
    'User-Agent': 'Mozilla/5.0 (iPhone; CPU iPhone OS 17_4 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) '
                  'Version/17.4 Mobile/15E148 Safari/604.1',
    'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
    'Accept-Language': 'en-US,en;q=0.9',
}
LINK_PREVIEW_HEADERS = {
    'User-Agent': 'facebookexternalhit/1.1 (+http://www.facebook.com/externalhit_uatext.php)',
    'Accept-Language': 'en-US,en;q=0.9',
}


def looks_like_video(data):
    """True when the first bytes belong to a real video file (mp4/mov, webm/mkv, flv, avi, MPEG-TS)."""
    if len(data) < 12:
        return False
    return (data[4:8] == b'ftyp' or data[:4] == b'\x1a\x45\xdf\xa3' or data[:3] == b'FLV'
            or (data[:4] == b'RIFF' and data[8:12] == b'AVI ') or (len(data) > 188 and data[0] == 0x47 and data[188] == 0x47))


def fetch_any_media(url, dest_dir, idx=1, headers=None, session=None):
    """Downloads one link and checks what it REALLY is by looking at the first bytes (so an error page or an expired
    link is never sent as if it were a video). Pictures and videos both work. Returns the saved file path."""
    getter = session.get if session else requests.get
    last_err = None
    for attempt in range(2):
        try:
            with getter(url, headers=headers or HEADERS, stream=True, timeout=(15, 90), allow_redirects=True) as r:
                r.raise_for_status()
                chunks = r.iter_content(chunk_size=256 * 1024)
                first = next(chunks, b'')
                img_ext = sniff_image_ext(first)
                if img_ext:
                    kind, ext = 'photo', img_ext
                elif looks_like_video(first):
                    kind, ext = 'video', 'mp4'
                else:
                    raise ValueError("download is not a picture or video (blocked or expired link?)")
                path = os.path.join(dest_dir, f"{kind}_{idx:03d}_{uuid.uuid4().hex[:6]}.{ext}")
                total = len(first)
                with open(path, "wb") as f:
                    f.write(first)
                    for chunk in chunks:
                        if not chunk:
                            continue
                        total += len(chunk)
                        if total > MAX_DOWNLOAD_BYTES:
                            raise ValueError("file is too big")
                        f.write(chunk)
                return path
        except Exception as e:
            last_err = e
            time.sleep(1)
    raise last_err


def fetch_video_file(url, dest_dir, idx=1, headers=None, session=None):
    """Same as fetch_any_media but the result must be a video."""
    path = fetch_any_media(url, dest_dir, idx, headers=headers, session=session)
    if not path.lower().endswith('.mp4'):
        raise ValueError("link gave a picture, not a video")
    return path


def _clean_json_url(u):
    return html.unescape(u).replace('\\u002F', '/').replace('\\u0026', '&').replace('\\/', '/').replace('\\u003d', '=')


def _json_from_script(page, script_id):
    m = re.search(r'<script[^>]*\bid=["\']' + re.escape(script_id) + r'["\'][^>]*>(.*?)</script>', page, re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(1))
    except Exception:
        return None


def parse_tiktok_page(page):
    """Reads a TikTok web page and returns (video_urls, image_url_lists). TikTok puts the whole post - including the
    playable video address - in a JSON block of the page, whether or not downloads are allowed."""
    data = _json_from_script(page, "__UNIVERSAL_DATA_FOR_REHYDRATION__") or _json_from_script(page, "SIGI_STATE")
    videos, images = [], []
    if not isinstance(data, dict):
        return videos, images
    item = None
    scope = data.get("__DEFAULT_SCOPE__")
    if isinstance(scope, dict):
        detail = scope.get("webapp.video-detail") or {}
        item = (detail.get("itemInfo") or {}).get("itemStruct")
    if not item and isinstance(data.get("ItemModule"), dict):
        item = next(iter(data["ItemModule"].values()), None)
    if not isinstance(item, dict):
        return videos, images

    return _tiktok_item_media(item)


def _tiktok_item_media(item):
    """(video_urls, image_url_lists) of one TikTok post in TikTok's own JSON format (page data or RapidAPI answer)."""
    videos, images = [], []
    post = item.get("imagePost")
    if isinstance(post, dict):
        for im in post.get("images") or []:
            urls = [u for u in ((im.get("imageURL") or {}).get("urlList") or []) if isinstance(u, str)]
            if urls:
                images.append(urls)                      # several mirrors of the same picture: tried in order
        if images:
            return videos, images

    video = item.get("video") or {}
    cands = [video.get("playAddr"), video.get("downloadAddr")]
    for br in video.get("bitrateInfo") or []:
        cands.extend(((br.get("PlayAddr") or {}).get("UrlList")) or [])
    for c in cands:
        c = _clean_json_url(c) if isinstance(c, str) else ""
        if c.startswith("http") and c not in videos:
            videos.append(c)
    return videos, images


def fetch_tiktok_page_media(url, work_dir):
    """TikTok engine #2 (no third-party service): open the TikTok page like a browser and take the video / photos
    straight from it. Works for videos whose download button is switched off."""
    session = requests.Session()
    tt_session = (os.environ.get("TIKTOK_SESSIONID") or "").strip().strip('"').strip("'")
    if tt_session:                                  # optional login, lets the page reader open age-gated videos
        session.cookies.set("sessionid", tt_session, domain=".tiktok.com")
        session.cookies.set("sessionid_ss", tt_session, domain=".tiktok.com")
    videos, images, last_err = [], [], None
    for headers in (DESKTOP_HEADERS, MOBILE_HEADERS):
        try:
            r = session.get(url, headers=headers, timeout=12, allow_redirects=True)
            videos, images = parse_tiktok_page(r.text)
        except Exception as e:
            last_err = e
            continue
        if videos or images:
            break
    if not (videos or images):
        raise Exception(f"TikTok page had no media data ({last_err or 'blocked or login wall'})")
    if images:
        files = download_images(images, work_dir)
        if files:
            return files
        raise Exception("TikTok photo post found but its pictures could not be downloaded")
    dl_headers = dict(DESKTOP_HEADERS, Referer="https://www.tiktok.com/")
    for v in videos:
        try:
            return [fetch_video_file(v, work_dir, 1, headers=dl_headers, session=session)]
        except Exception as e:
            last_err = e
    raise Exception(f"TikTok video address found but could not be downloaded: {last_err}")


def tikwm_lookup_any(raw_url, resolved_url):
    """TikWM lookup. A long copied link (with ?_r=1&u_code=... tracking) is cleaned first; a short link is sent as it is
    (exactly like the original bot). The other form is only tried when TikWM really rejected the first one - NOT when
    TikWM was merely busy, because asking again then just makes the throttling worse. Never raises."""
    clean = (resolved_url or "").split("?")[0]
    if "?" in raw_url and "/video/" in clean:
        order = [clean, raw_url]
    else:
        order = [raw_url, clean if "/video/" in clean else None]
    res = {}
    tried = []
    for cand in order:
        if not cand or cand in tried:
            continue
        tried.append(cand)
        try:
            res = tikwm_lookup(cand)
        except Exception as e:
            print(f"[TIKWM] lookup failed for {cand}: {e}")
            return {"code": -1, "msg": f"request failed: {str(e)[:80]}"}
        if res.get("code") == 0 and "data" in res:
            return res
        msg = str(res.get("msg", "")).lower()
        if (not msg) or "limit" in msg or "request failed" in msg or "unexpected" in msg:
            break                       # TikWM busy / unreachable: another link form will not help
    return res


def parse_page_media(page):
    """Finds the media a public web page offers. Returns (story_urls, video_urls, image_urls).
    story_urls: 'mediaUrl' entries (Snapchat stories list one per snap), video_urls: og:video / contentUrl / video tags,
    image_urls: og:image (only meant for pages that have no video)."""
    stories, videos, images = [], [], []

    def add(lst, u):
        u = _clean_json_url(u)
        if u.startswith("http") and u.split('?')[0] not in [x.split('?')[0] for x in lst] \
                and not any(j in u for j in ("rsrc.php", "static.xx.fbcdn.net", "static.cdninstagram.com")):
            lst.append(u)

    for tag in re.findall(r'<meta\b[^>]*>', page, flags=re.I):
        prop = re.search(r'(?:property|name)=["\']([^"\']+)["\']', tag, re.I)
        cont = re.search(r'content=["\']([^"\']+)["\']', tag, re.I)
        if not prop or not cont:
            continue
        p = prop.group(1).lower()
        if p in ('og:video', 'og:video:url', 'og:video:secure_url', 'twitter:player:stream'):
            add(videos, cont.group(1))
        elif p in ('og:image', 'og:image:url', 'twitter:image', 'twitter:image:src'):
            add(images, cont.group(1))
    for m in re.finditer(r'<(?:video|source)\b[^>]*?\bsrc=["\']([^"\']+)["\']', page, re.I):
        add(videos, m.group(1))

    text = page.replace('\\u002F', '/').replace('\\/', '/').replace('\\u0026', '&')
    for m in re.finditer(r'"(?:contentUrl|contentURL|videoUrl|video_url|playbackUrl|streamUrl)"\s*:\s*"(https?://[^"]+)"', text):
        add(videos, m.group(1))
    for m in re.finditer(r'"(?:mediaUrl|snapMediaUrl)"\s*:\s*"(https?://[^"]+)"', text):
        add(stories, m.group(1))
    for u in re.findall(r'https://[A-Za-z0-9.\-]*sc-cdn\.net/[^\s"\'<>\\]+\.(?:mp4|m4v|mov)[^\s"\'<>\\]*', text):
        add(videos, u)
    return stories, videos, images


def fetch_snapchat_media(url, work_dir):
    """Snapchat Spotlight videos, shared snaps and stories: reads the public page and downloads the media from it."""
    session = requests.Session()
    stories, videos, images, last_err = [], [], [], None
    for headers in (DESKTOP_HEADERS, LINK_PREVIEW_HEADERS, MOBILE_HEADERS):
        try:
            r = session.get(url, headers=headers, timeout=12, allow_redirects=True)
        except Exception as e:
            last_err = e
            continue
        s, v, i = parse_page_media(r.text)
        for src, dst in ((s, stories), (v, videos), (i, images)):
            for u in src:
                if u.split('?')[0] not in [x.split('?')[0] for x in dst]:
                    dst.append(u)
        if stories or videos:
            break
    dl_headers = dict(DESKTOP_HEADERS, Referer="https://www.snapchat.com/")

    files = []
    for idx, u in enumerate(stories[:10], 1):               # a story: every snap, in order
        try:
            files.append(fetch_any_media(u, work_dir, idx, headers=dl_headers, session=session))
        except Exception as e:
            last_err = e
    if files:
        return files
    for u in videos:                                         # a single video: the first address that works
        try:
            return [fetch_any_media(u, work_dir, 1, headers=dl_headers, session=session)]
        except Exception as e:
            last_err = e
    if videos or stories:
        raise Exception(f"Snapchat video found but could not be downloaded: {last_err}")
    if images:                                               # a photo snap (no video on the page)
        files = download_images(images, work_dir)
        if files:
            return files
    raise Exception(f"Snapchat page had no media ({last_err or 'private, removed or blocked'})")


def fetch_page_video(url, work_dir):
    """Last resort for any public page (Facebook, Pinterest, ...): the video the page offers to link previews."""
    for headers in (LINK_PREVIEW_HEADERS, DESKTOP_HEADERS):
        try:
            r = requests.get(url, headers=headers, timeout=12, allow_redirects=True)
        except Exception:
            continue
        stories, videos, _images = parse_page_media(r.text)
        last_err = None
        for u in stories + videos:
            try:
                return [fetch_video_file(u, work_dir, 1, headers=DESKTOP_HEADERS)]
            except Exception as e:
                last_err = e
        if last_err:
            raise Exception(f"page video could not be downloaded: {last_err}")
    raise Exception("page offers no video")


def run_ytdlp_browser_mode(url, work_dir):
    """yt-dlp again, but pretending to be a real Chrome browser (TLS fingerprint) - gets past blocks that stop the
    plain yt-dlp request. Needs the curl_cffi package (in requirements.txt); without it this simply fails and the
    next engine is used."""
    opts = {
        'format': 'best[ext=mp4]/best',
        'outtmpl': os.path.join(work_dir, '%(id)s.%(ext)s'),
        'max_filesize': MAX_DOWNLOAD_BYTES,
        'nocheckcertificate': True,
        'quiet': True,
        'no_warnings': True,
        'retries': 1,
        'socket_timeout': 15,
        'http_headers': HEADERS,
    }
    if os.path.exists('cookies.txt'):
        opts['cookiefile'] = 'cookies.txt'
    from yt_dlp.networking.impersonate import ImpersonateTarget
    opts['impersonate'] = ImpersonateTarget('chrome')
    with yt_dlp.YoutubeDL(opts) as ydl:
        ydl.extract_info(url, download=True)
    files = list_media_files(work_dir)
    if not files:
        raise Exception("yt-dlp browser mode downloaded nothing")
    return files


def send_from_engine(chat_id, name, engine, errors=None, action='upload_video'):
    """Runs ONE engine in its own temp folder and sends what it found. True = the user got the media."""
    os.makedirs("downloads", exist_ok=True)
    work_dir = tempfile.mkdtemp(prefix="eng_", dir="downloads")
    try:
        with PhotoProgress(chat_id, action):
            try:
                files = engine(work_dir)
            except Exception as e:
                print(f"[ENGINE] {name} failed: {e}")
                if errors is not None:
                    errors.append(f"{name}: {str(e)[:200]}")
                return False
            if not files:
                return False
            try:
                send_media_files(chat_id, files)
                print(f"[ENGINE] Sent {len(files)} file(s) using {name}")
            except Exception as e:
                # Part of it may already be delivered, so stop here (another engine would send duplicates).
                print(f"[ENGINE] Sending to Telegram failed: {e}")
                if errors is not None:
                    errors.append(f"{name} (send): {str(e)[:200]}")
                bot.send_message(chat_id, "⚠️ I got the media but Telegram would not accept it. Please try again in a moment.")
            return True
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


def is_temporary_tikwm_answer(msg):
    msg = (msg or "").lower()
    return (not msg) or "limit" in msg or "request failed" in msg or "unexpected" in msg or "no answer" in msg


def is_hard_block(msg):
    """True when an error means the platform clearly refuses this video (region lock, private, removed, login wall).
    Trying more engines of the same kind would only waste the user's time."""
    msg = (msg or "").lower()
    return any(k in msg for k in ("region locked", "status code 10231", "status code 10204", "status code 10222",
                                  "not available in your country", "video not available", "log in for access",
                                  "private", "has been removed", "been deleted", "this video is unavailable"))


def send_tikwm_result(chat_id, res, errors):
    """Sends what TikWM (or its RapidAPI twin) found: a photo slideshow or the video. True = the user received it."""
    data = res["data"]

    # Handle TikTok photo slideshows: shows "sending photo...", then sends ALL photos.
    # (Telegram albums hold max 10 pictures, so long slideshows are sent as several albums in order.)
    if data.get("images"):
        try:
            send_photo_urls(chat_id, [u if u.startswith("http") else "https://www.tikwm.com" + u for u in data["images"]])
            return True
        except Exception as e:
            errors.append(f"TikWM photos: {str(e)[:150]}")
            return False

    # Handle TikTok videos. Every address is tried (no-watermark, HD, then watermarked as a last resort - a video with a
    # small watermark beats an error). Each download is checked to be a real video, in its own temp folder.
    video_urls = []
    for key in ("play", "hdplay", "wmplay"):
        u = data.get(key)
        if u:
            video_urls.append(u if u.startswith("http") else "https://www.tikwm.com" + u)
    work_dir = tempfile.mkdtemp(prefix="tt_", dir="downloads")
    try:
        for video_url in video_urls:
            try:
                dl_headers = DESKTOP_HEADERS if "tikwm.com" in video_url else dict(DESKTOP_HEADERS, Referer="https://www.tiktok.com/")
                path = fetch_video_file(video_url, work_dir, 1, headers=dl_headers)
                tg_call(_send_video_file, chat_id, path)
                return True
            except Exception as v_err:
                print(f"TikWM video address failed ({video_url[:80]}): {v_err}")
                errors.append(f"TikWM video: {str(v_err)[:150]}")
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
    return False


ADMIN_ALERTS = os.environ.get("ADMIN_ALERTS", "0") == "1"     # OFF by default. Set ADMIN_ALERTS=1 on Render only when you want failure reports in your DM
ALERT_COOLDOWN = 1800                                           # the same link is reported to the admin once per 30 min
_alerted = {}


def explain_failure(errors):
    """Turns the raw engine errors into a plain-words guess of what is wrong, for the admin report."""
    text = " ".join(errors).lower()
    hints = []
    if "region locked" in text or "10231" in text:
        hints.append("TikTok refuses this video in the SERVER's country (region lock). Only TikWM / RapidAPI (other "
                     "countries) can get it, so check the TikWM line below. Setting RAPIDAPI_KEY + the TikTok Scraper "
                     "plan gives a second source; changing the Render region can also help.")
    elif "log in for access" in text or "comfortable for some audiences" in text:
        hints.append("TikTok wants a login for this video -> set TIKTOK_SESSIONID on Render (spare account).")
    if "tikwm: request failed" in text or "tikwm: unexpected" in text or "expecting value" in text:
        hints.append("TikWM gave an empty answer (it is busy, or throttling this server's IP).")
    elif "tikwm" in text and "limit" in text:
        hints.append("TikWM said 'limit' (too many requests from this server).")
    if "instagram" in text and ("400" in text or "login" in text or "rate-limit" in text or "401" in text):
        hints.append("Instagram is refusing the server -> refresh INSTAGRAM_SESSIONID (copy a NEW sessionid from a "
                     "logged-in browser) and test with /igtest.")
    if not hints and ("private" in text or "removed" in text or "unavailable" in text or "404" in text):
        hints.append("The video may really be private or deleted.")
    return hints


def report_failure(message, raw_url, errors):
    """The 'could not download' reply. Honest wording: a failure is NOT automatically the user's fault, so it never
    claims the link is incorrect. It is only used after every engine failed on every automatic try. The admin gets ONE
    short report per link (with a plain-words guess of the cause) so the real problem can be fixed."""
    try:
        bot.send_chat_action(message.chat.id, 'typing')
    except Exception:
        pass
    bot.reply_to(
        message,
        "😕 <b>I couldn't get this one right now.</b>\n\n"
        "The link looks fine. The platform may be blocking my server for a moment, or the video was removed or is "
        "private.\n\n"
        "🔄 Please send the same link again in a minute.",
        parse_mode="HTML"
    )
    if not (ADMIN_ID and ADMIN_ALERTS):
        return
    now = time.time()
    key = raw_url.split("?")[0]
    for k in [k for k, t in _alerted.items() if now - t > ALERT_COOLDOWN]:
        _alerted.pop(k, None)
    if key in _alerted:
        return
    _alerted[key] = now
    try:
        lines, seen = [], set()
        for e in errors:
            e = re.sub(r'https?://\S+', '', e.replace("ERROR: ", "")).strip()[:140]
            if e and e not in seen and not e.startswith("---"):
                seen.add(e)
                lines.append("• " + e)
        hints = explain_failure(errors)
        text = f"🔧 Download failed\n🔗 {raw_url}\n\n"
        if hints:
            text += "Likely cause:\n" + "\n".join("→ " + h for h in hints) + "\n\n"
        text += "Details:\n" + ("\n".join(lines[-8:]) if lines else "(no engine reported an error)")
        bot.send_message(ADMIN_ID, text[:3800], disable_web_page_preview=True)
    except Exception:
        pass


def try_photo_engines(chat_id, raw_url, resolved_url, errors=None):
    """Photo-post fallbacks, used when yt-dlp could not handle the link (yt-dlp has no support for TikTok photo
    posts, Facebook photos or Instagram image posts). Returns True if something was sent to the user."""
    os.makedirs("downloads", exist_ok=True)
    low = resolved_url.lower()
    is_x = "twitter.com" in low or "x.com" in low
    is_instagram = "instagram.com" in low or "instagr.am" in low

    engines = []
    if is_x:
        engines.append(("FxTwitter", lambda d: fetch_twitter_media(resolved_url, d)))
    engines.append(("gallery-dl", lambda d: run_gallery_dl(resolved_url, d)))
    if raw_url != resolved_url and "tiktok.com" not in low:      # same TikTok post either way: do not run it twice
        engines.append(("gallery-dl (original link)", lambda d: run_gallery_dl(raw_url, d)))
    if is_instagram:
        engines.append(("Instagram embed", lambda d: fetch_instagram_embed(resolved_url, d)))
    if is_instagram:
        slide_engine = ("Instagram preview slides", lambda d: fetch_instagram_preview_slides(resolved_url, d))
        if instagram_cookies_present():
            engines.insert(len(engines) - 1 if engines and engines[-1][0] == "Instagram embed" else len(engines), slide_engine)
        else:
            engines.insert(0, slide_engine)   # no login: gallery-dl cannot work, so try the quick slide-by-slide way first
    if not is_x:
        engines.append(("page preview", lambda d: fetch_page_meta_images(resolved_url, d)))
        engines.append(("page video", lambda d: fetch_page_video(resolved_url, d)))

    # yt-dlp pretending to be a real browser: first extra try for everything except Instagram/X (which have their own
    # tuned engines above) and TikTok photo posts (yt-dlp cannot read those at all).
    if not is_instagram and not is_x and "/photo/" not in low and not is_hard_block(" ".join((errors or [])[-3:])):
        engines.insert(0, ("yt-dlp (browser mode)", lambda d: run_ytdlp_browser_mode(raw_url, d)))

    tried_engines = []      # engines already used for this link, so the "more slides?" check never repeats them
    with PhotoProgress(chat_id) as progress:
        for name, engine in engines:
            tried_engines.append(name)
            work_dir = tempfile.mkdtemp(prefix="photos_", dir="downloads")
            fuller_dir = None
            try:
                try:
                    files = engine(work_dir)
                except Exception as e:
                    print(f"[PHOTO] {name} failed for {resolved_url}: {e}")
                    if errors is not None:
                        errors.append(f"{name}: {str(e)[:200]}")
                    continue
                if not files:
                    continue

                # MULTI-SLIDE FIX: this engine may have found only the first slide - check the others for more.
                fuller_dir = None
                try:
                    fuller_files, fuller_dir = find_fuller_media_set(resolved_url=resolved_url, raw_url=raw_url,
                                                                     have_files=files, skip_names=tuple(tried_engines))
                    if fuller_files:
                        files = fuller_files
                except Exception as e:
                    print(f"[MULTI-SLIDE] check failed: {e}")

                photo_count = len([p for p in files if p.lower().endswith(PHOTO_EXTS)])
                if photo_count:
                    progress.say(f"📸 Sending {photo_count} photo{'s' if photo_count != 1 else ''}, please wait...")
                else:
                    progress.action = 'upload_video'     # only videos were found
                try:
                    send_media_files(chat_id, files)
                    print(f"[PHOTO] Sent {len(files)} file(s) using {name}")
                except Exception as e:
                    # Something may already be delivered, so stop here instead of trying another engine (duplicates).
                    print(f"[PHOTO] Sending to Telegram failed: {e}")
                    bot.send_message(chat_id, "⚠️ I got the media but Telegram would not accept it. Please try again in a moment.")
                return True
            finally:
                shutil.rmtree(work_dir, ignore_errors=True)
                if fuller_dir:
                    shutil.rmtree(fuller_dir, ignore_errors=True)
    return False

# --- COMMAND HANDLERS ---
@bot.message_handler(commands=['start'])
def send_welcome(message):
    save_user(message.chat.id)
    
    welcome_text = (
        "⚡ Welcome to your Ultimate Downloader!\n\n"
        "Send me any link from:\n"
        "• TikTok (No Watermark videos & photo slideshows)\n"
        "• Instagram (Reels & Photos)\n"
        "• Facebook (Videos & Photos)\n"
        "• Pinterest (Videos & High-Res Photos)\n"
        "• Snapchat & X (Twitter)\n\n"
        "Just paste your link below to start! 🚀"
    )
    bot.reply_to(message, welcome_text, parse_mode="HTML")

# --- ADMIN BROADCAST COMMAND ---
@bot.message_handler(commands=['broadcast'])
def broadcast_message(message):
    save_user(message.chat.id)
    
    if str(message.from_user.id) != str(ADMIN_ID):
        bot.reply_to(message, "⛔ You are not authorized to use this admin command!")
        return

    command_args = message.text.split(maxsplit=1)
    if len(command_args) < 2:
        bot.reply_to(
            message, 
            "⚠️ <b>Please include a message to broadcast.</b>\n\n"
            "<b>Example:</b>\n"
            "<code>/broadcast 🚀 Downloads for TikTok, Instagram, and Pinterest are running smoothly!</code>", 
            parse_mode="HTML"
        )
        return

    announcement = command_args[1]
    users = get_all_users()
    
    if not users:
        bot.reply_to(message, "⚠️ No registered users found in the database yet.")
        return

    bot.reply_to(message, f"📢 Starting broadcast to {len(users)} bot user(s)...")
    
    success_count = 0
    fail_count = 0

    for user_id in users:
        try:
            bot.send_message(user_id, announcement, parse_mode="HTML")
            success_count += 1
        except Exception:
            fail_count += 1

    bot.send_message(
        message.chat.id, 
        f"✅ <b>Broadcast Completed!</b>\n\n"
        f"• Successfully sent: <b>{success_count}</b>\n"
        f"• Failed/Blocked: <b>{fail_count}</b>",
        parse_mode="HTML"
    )

# --- ADMIN INSTAGRAM TEST COMMAND ---
@bot.message_handler(commands=['igtest'])
def instagram_test(message):
    """Admin only: /igtest <instagram link> - reports what Instagram gives this server for that post."""
    if str(message.from_user.id) != str(ADMIN_ID):
        bot.reply_to(message, "⛔ You are not authorized to use this admin command!")
        return
    parts = message.text.split(maxsplit=1)
    link = re.search(r'https?://\S+', parts[1]) if len(parts) > 1 else None
    if not link:
        bot.reply_to(message, "Usage: /igtest https://www.instagram.com/p/XXXXXXXX/")
        return
    raw_link = link.group(0).rstrip('.,;)]}>"\'')
    bot.reply_to(message, "🔎 Testing, this can take up to 2 minutes...")
    lines = []
    try:
        resolved = unshorten_url(raw_link)
        if os.path.exists("cookies.txt"):
            with open("cookies.txt", "r", errors="ignore") as cf:
                cookie_text = cf.read()
            lines.append(f"cookies.txt: found, has Instagram cookies: {'instagram.com' in cookie_text}")
        else:
            lines.append("cookies.txt: NOT found (YOUTUBE_COOKIES variable is empty or missing)")

        code = re.search(r'instagram\.com/(?:[^/?#]+/)?(?:p|reel|reels|tv)/([A-Za-z0-9_-]+)', resolved, re.I)
        if not code:
            lines.append("Not an Instagram post link.")
        else:
            try:
                r = requests.get(f"https://www.instagram.com/p/{code.group(1)}/embed/captioned/", headers=HEADERS, timeout=30)
                page = r.text
                media = parse_instagram_embed_media(page)
                lines.append(f"Embed page: HTTP {r.status_code}, {len(page)} bytes")
                lines.append(f"  contextJSON={'contextJSON' in page}, sidecar={'edge_sidecar_to_children' in page}, "
                             f"additionalData={'__additionalDataLoaded' in page}, picture tags={page.count('EmbeddedMediaImage')}")
                lines.append(f"  login wall words: {'login' in page.lower()}")
                lines.append(f"  slides read from page: {len(media)} "
                             f"({len([1 for k, _ in media if k == 'photo'])} photos, {len([1 for k, _ in media if k == 'video'])} videos)")
                lines.append(f"  post pictures seen by page scan: {len(scrape_instagram_post_images(page))}")
            except Exception as e:
                lines.append(f"Embed page failed: {str(e)[:300]}")

        if code:
            try:
                seen_keys, report = set(), []
                for n in range(1, 11):
                    status, image, video = instagram_preview_slide(code.group(1), n)
                    if status != 'ok':
                        report.append(f"#{n}: {status}")
                        break
                    key = (video or image).split('?')[0]
                    if key in seen_keys:
                        report.append(f"#{n}: same as an earlier one (slide number ignored)")
                        break
                    seen_keys.add(key)
                    report.append(f"#{n}: {'video' if video else 'picture'}")
                lines.append("Preview slides: " + ", ".join(report))
            except Exception as e:
                lines.append(f"Preview slides failed: {str(e)[:300]}")

        os.makedirs("downloads", exist_ok=True)
        work_dir = tempfile.mkdtemp(prefix="igtest_", dir="downloads")
        try:
            files = run_gallery_dl(resolved, work_dir)
            lines.append(f"gallery-dl: {len(files)} file(s) found")
        except Exception as e:
            lines.append(f"gallery-dl: {str(e)[:500]}")
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)
    except Exception as e:
        lines.append(f"Test crashed: {e}")
    bot.send_message(message.chat.id, "\n".join(lines))

# --- MEDIA DOWNLOAD HANDLER ---
# One pass over the engines, fast. (An earlier version repeated the whole pass 2-3 times, which made failing links take
# minutes - removed.) The ONLY repeat left: if a pass is cut short by a network error such as "Connection aborted"
# (a hiccup between the server and a site/Telegram, not a problem with the link) it is run once more after 2 seconds.
@bot.message_handler(func=lambda message: True)
def handle_download(message):
    save_user(message.chat.id)

    text = (message.text or "")
    link = re.search(r'https?://\S+', text)
    link = link.group(0).rstrip('.,;)]}>"\'') if link else text.strip()
    errors = []
    for attempt in range(2):
        try:
            outcome = _download_once(message, errors)
        except OSError as e:                       # includes requests' ConnectionError / Timeout ("Connection aborted")
            print(f"[HANDLER] network error for {link}: {e}")
            if attempt == 0:
                errors.append(f"network error, retrying: {str(e)[:120]}")
                time.sleep(2)
                continue
            errors.append(f"crash: {_crash_where(e)}")
            report_failure(message, link, errors)
            return
        except Exception as e:
            # Something unexpected. Do not retry (part of it may already have been sent): tell the user honestly,
            # and tell the admin exactly where it crashed.
            print(f"[HANDLER] unexpected error for {link}: {e}")
            errors.append(f"crash: {_crash_where(e)}")
            report_failure(message, link, errors)
            return
        if outcome == 'failed':
            report_failure(message, link, errors)
        return


def _crash_where(e):
    """'ValueError: text (in function_name line 123)' - so the admin report shows where an unexpected error happened."""
    try:
        import traceback
        last = traceback.extract_tb(e.__traceback__)[-1]
        return f"{type(e).__name__}: {str(e)[:120]} (in {last.name}, line {last.lineno})"
    except Exception:
        return f"{type(e).__name__}: {str(e)[:150]}"


def _download_once(message, errors):
    """One complete pass over the engines. Returns 'failed' when nothing could be sent (the caller then reports it),
    anything else means the user was answered (media sent, or a message such as 'unsupported link')."""
    raw_url = message.text.strip()

    # Share buttons often add text around the link (e.g. "Check out this post https://vt.tiktok.com/..."),
    # so pick the link out of the message instead of requiring the whole message to be only a link.
    link_match = re.search(r'https?://\S+', raw_url)
    if link_match:
        raw_url = link_match.group(0).rstrip('.,;)]}>"\'')

    if not raw_url.startswith("http"):
        bot.send_chat_action(message.chat.id, 'typing')
        bot.reply_to(message, "⚠️ Please send a valid social media link!")
        return

    resolved_url = unshorten_url(raw_url)   # same link with short-links expanded (original letter case kept)
    url = resolved_url.lower()

    # --- YOUTUBE MAINTENANCE BLOCK ---
    if any(yt_domain in url for yt_domain in ["youtube.com", "youtu.be", "music.youtube.com"]):
        bot.send_chat_action(message.chat.id, 'typing')
        bot.reply_to(
            message,
            "⚠️ <b>YouTube downloading is currently offline for maintenance.</b>\n\n"
            "Please send links from TikTok, Instagram, Facebook, Pinterest, Snapchat, or X (Twitter)!",
            parse_mode="HTML"
        )
        return

    # --- SUPPORTED PLATFORMS VALIDATION CHECK ---
    supported_domains = [
        "tiktok.com",
        "vt.tiktok.com",
        "vm.tiktok.com",
        "pinterest.com",
        "pin.it",
        "instagram.com",
        "instagr.am",
        "facebook.com",
        "fb.watch",
        "fb.com",
        "twitter.com",
        "x.com",
        "snapchat.com",
        "snap.com"
    ]

    if not any(domain in url for domain in supported_domains):
        bot.send_chat_action(message.chat.id, 'typing')
        bot.reply_to(
            message,
            "⚠️ <b>Unsupported Link or Platform</b>\n\n"
            "Please send a valid link from one of our supported platforms:\n"
            "• <b>TikTok</b>\n"
            "• <b>Instagram</b>\n"
            "• <b>Facebook</b>\n"
            "• <b>Pinterest</b>\n"
            "• <b>Snapchat</b>\n"
            "• <b>X (Twitter)</b>",
            parse_mode="HTML"
        )
        return

    if not os.path.exists('downloads'):
        os.makedirs('downloads')

    # --- TIKTOK ENGINE: TikWM first (one fast request, like the original bot) -> TikTok page -> yt-dlp ---
    # Every step has a short time limit and nothing is repeated that cannot work, so a failing link is given up on
    # in seconds instead of minutes.
    if "tiktok.com" in url or "vt.tiktok.com" in url or "vm.tiktok.com" in url:
        t0 = time.time()
        try:
            bot.send_chat_action(message.chat.id, 'upload_video')
        except Exception:
            pass

        tikwm_busy = False
        res = tikwm_lookup_any(raw_url, resolved_url)
        if not _tikwm_ok(res):
            tikwm_msg = str(res.get("msg", "no answer"))
            errors.append(f"TikWM: {tikwm_msg[:150]}")
            tikwm_busy = is_temporary_tikwm_answer(tikwm_msg)
        if _tikwm_ok(res) and send_tikwm_result(message.chat.id, res, errors):
            return

        # TikTok page reader: works even when the owner turned downloads off (skipped when we are already slow)
        if time.time() - t0 < 25 and send_from_engine(message.chat.id, "TikTok page reader",
                                                        lambda d: fetch_tiktok_page_media(resolved_url, d), errors):
            return

        # TikTok photo post that TikWM could not give us: yt-dlp cannot read photo posts at all,
        # so go straight to the photo engines (gallery-dl etc.) instead of wasting time on it.
        if "/photo/" in url:
            if try_photo_engines(message.chat.id, raw_url, resolved_url, errors):
                return

        # Fallback for TikTok videos using yt-dlp if TikWM fails
        hard_block = False
        gone = False        # private / removed: nothing can fetch it, so the limited RapidAPI quota is not spent on it
        try:
            bot.send_chat_action(message.chat.id, 'upload_video')
            ydl_opts = {
                'format': 'best[ext=mp4]/best',
                'outtmpl': 'downloads/%(id)s.%(ext)s',
                'max_filesize': MAX_DOWNLOAD_BYTES,
                'nocheckcertificate': True,
                'quiet': True,
                'retries': 1,
                'socket_timeout': 15,
                'http_headers': HEADERS
            }
            if os.path.exists('cookies.txt'):
                ydl_opts['cookiefile'] = 'cookies.txt'

            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(raw_url, download=True)
                filename = ydl.prepare_filename(info)

            try:
                tg_call(_send_video_file, message.chat.id, filename)
            finally:
                if os.path.exists(filename):
                    os.remove(filename)
            return
        except Exception as ydl_err:
            print("TikTok yt-dlp fallback error:", ydl_err)
            errors.append(f"yt-dlp: {str(ydl_err)[:200]}")
            hard_block = is_hard_block(str(ydl_err))
            gone = any(k in str(ydl_err).lower() for k in ("private", "removed", "deleted", "status code 10204", "status code 10222"))

        # TikWM was only busy a moment ago: one last quick try (this is what rescued the 'works when I paste it again' cases)
        if tikwm_busy and time.time() - t0 < 40:
            time.sleep(2)
            res = tikwm_lookup(raw_url)
            if _tikwm_ok(res) and send_tikwm_result(message.chat.id, res, errors):
                return

        # Optional backup source (RapidAPI, limited free quota -> only here, when everything else failed)
        if RAPIDAPI_KEY and not gone and time.time() - t0 < 40:
            res = tiktok_rapidapi_lookup(raw_url, resolved_url, errors)
            if _tikwm_ok(res) and send_tikwm_result(message.chat.id, res, errors):
                return

        # yt-dlp pretending to be Chrome - only worth it when yt-dlp's error was not a clear 'blocked / region locked /
        # private / removed' (those fail the same way again). gallery-dl is only for photo posts, never for videos.
        if not hard_block and "/photo/" not in url and time.time() - t0 < 45:
            if send_from_engine(message.chat.id, "yt-dlp (browser mode)",
                                lambda d: run_ytdlp_browser_mode(raw_url, d), errors):
                return
        return 'failed'

    # --- SNAPCHAT ENGINE (Spotlight, shared snaps, stories): read the public page first, then the generic engines ---
    if "snapchat.com" in url or "snap.com" in url:
        if send_from_engine(message.chat.id, "Snapchat reader",
                            lambda d: fetch_snapchat_media(resolved_url, d), errors):
            return

    # --- RAPIDAPI PINTEREST ENGINE ---
    if "pinterest.com" in url or "pin.it" in url:
        try:
            bot.send_chat_action(message.chat.id, 'upload_photo')
            
            api_endpoint = "https://pinterest-video-and-image-downloader.p.rapidapi.com/pinterest"
            api_headers = {
                "x-rapidapi-host": PINTEREST_API_HOST,
                "x-rapidapi-key": RAPIDAPI_KEY
            }
            
            response = requests.get(api_endpoint, headers=api_headers, params={"url": raw_url}, timeout=30)
            data = response.json()
            
            print(f"[PINTEREST API LOG] Response: {data}")

            media_url = None
            if isinstance(data, dict):
                media_url = data.get("url") or data.get("download_url") or data.get("media") or data.get("result")
                if not media_url and "data" in data:
                    if isinstance(data["data"], dict):
                        media_url = data["data"].get("url") or data["data"].get("download_url") or data["data"].get("image") or data["data"].get("video")
                    elif isinstance(data["data"], str):
                        media_url = data["data"]
                    elif isinstance(data["data"], list) and len(data["data"]) > 0:
                        media_url = data["data"][0].get("url") if isinstance(data["data"][0], dict) else data["data"][0]

            if media_url:
                is_video = ".mp4" in media_url.lower() or (isinstance(data, dict) and data.get("type") == "video")
                
                if is_video:
                    bot.send_chat_action(message.chat.id, 'upload_video')
                    v_bytes = requests.get(media_url, headers=HEADERS, timeout=60).content
                    f_path = f"downloads/pin_video_{uuid.uuid4().hex[:8]}.mp4"
                    with open(f_path, "wb") as f:
                        f.write(v_bytes)
                    try:
                        tg_call(_send_video_file, message.chat.id, f_path)
                    finally:
                        if os.path.exists(f_path):
                            os.remove(f_path)
                    return
                else:
                    bot.send_chat_action(message.chat.id, 'upload_photo')
                    i_bytes = requests.get(media_url, headers=HEADERS, timeout=30).content
                    f_path = f"downloads/pin_photo_{uuid.uuid4().hex[:8]}.jpg"
                    with open(f_path, "wb") as f:
                        f.write(i_bytes)
                    with open(f_path, "rb") as photo:
                        bot.send_photo(message.chat.id, photo, caption=BOT_CAPTION)
                    if os.path.exists(f_path):
                        os.remove(f_path)
                    return

        except Exception as p_err:
            print("[PINTEREST ERROR] RapidAPI call failed:", p_err)

    # --- UNIVERSAL YT-DLP ENGINE FOR INSTAGRAM, FACEBOOK, X, SNAPCHAT, ETC. (CAROUSEL & MULTI-PHOTO SUPPORT) ---
    bot.send_chat_action(message.chat.id, 'upload_video')

    ydl_opts = {
        'format': 'best[ext=mp4]/best',
        'outtmpl': 'downloads/%(id)s.%(ext)s',
        'max_filesize': MAX_DOWNLOAD_BYTES,      # bigger than 50 MB is fine: it is compressed before sending
        'nocheckcertificate': True,
        'quiet': True,
        'retries': 2,
        'socket_timeout': 15,
        'http_headers': HEADERS
    }

    if os.path.exists('cookies.txt'):
        ydl_opts['cookiefile'] = 'cookies.txt'

    download_done = False      # becomes True once yt-dlp really has the file(s), so a later Telegram error is not mistaken for a bad link
    downloaded_files = []
    fuller_dir = None          # temp folder of the "all slides" set (see find_fuller_media_set), removed after sending
    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(raw_url, download=True)

            entries = info.get('entries') if info else None
            downloaded_files = []

            if entries:
                for entry in entries:
                    if entry:
                        fname = ydl.prepare_filename(entry)
                        if os.path.exists(fname):
                            downloaded_files.append(fname)
            else:
                filename = ydl.prepare_filename(info)
                if os.path.exists(filename):
                    downloaded_files.append(filename)

            if not downloaded_files:
                raise Exception("No media files found after download.")

            # MULTI-SLIDE FIX: yt-dlp often returns only the FIRST slide of an Instagram carousel (or only the video of
            # a tweet that also has photos). Ask the other engines whether the post has more, and send the fullest set.
            try:
                with PhotoProgress(message.chat.id, 'upload_photo'):
                    fuller_files, fuller_dir = find_fuller_media_set(raw_url, resolved_url, downloaded_files)
                if fuller_files:
                    for f_path in downloaded_files:
                        if os.path.exists(f_path):
                            os.remove(f_path)
                    downloaded_files = fuller_files
            except Exception as multi_err:
                print(f"[MULTI-SLIDE] check failed, sending what yt-dlp found: {multi_err}")

            download_done = True

            # Pictures go out as albums of up to 10 (any number of pictures works), videos one by one
            photo_count = len([f for f in downloaded_files if f.lower().endswith(PHOTO_EXTS)])
            if photo_count:
                with PhotoProgress(message.chat.id) as progress:
                    progress.say(f"📸 Sending {photo_count} photo{'s' if photo_count != 1 else ''}, please wait...")
                    send_media_files(message.chat.id, downloaded_files)
            else:
                send_media_files(message.chat.id, downloaded_files)

            # Cleanup all downloaded files
            for f_path in downloaded_files:
                if os.path.exists(f_path):
                    os.remove(f_path)
            if fuller_dir:
                shutil.rmtree(fuller_dir, ignore_errors=True)

    except Exception as e:
        print(f"[SERVER LOG] Download failed for {raw_url}: {str(e)}")
        errors.append(f"yt-dlp: {str(e)[:250]}")

        # Whatever was downloaded must not be left behind on the server
        for f_path in downloaded_files:
            if os.path.exists(f_path):
                os.remove(f_path)
        if fuller_dir:
            shutil.rmtree(fuller_dir, ignore_errors=True)

        if download_done:
            # The download worked but Telegram refused the upload (for example the file is too big).
            bot.reply_to(
                message,
                "⚠️ <b>I downloaded it, but Telegram would not accept the file.</b>\n\n"
                "It may be too large to send. Please try again in a moment.",
                parse_mode="HTML"
            )
            return

        # yt-dlp cannot read photo posts (TikTok photos, Facebook photos, Instagram image posts...),
        # so before giving up try the photo engines: FxTwitter (X), gallery-dl, Instagram embed, page preview.
        if try_photo_engines(message.chat.id, raw_url, resolved_url, errors):
            return

        # Everything failed on this pass: handle_download retries, and only reports after the last try.
        return 'failed'

# --- STARTUP SYNC & BOT POLLING ---
keep_alive()

# Restore user database from Telegram Channel before starting bot
sync_from_telegram()

print("⚡ Professional Downloader Bot is live! Press Ctrl+C to stop.")
bot.infinity_polling()
