import html
import calendar
from datetime import datetime, timezone
import json
import os
import time
from urllib.parse import urljoin

from bs4 import BeautifulSoup
import feedparser
import requests

# ================= НАСТРОЙКИ =================
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
CHANNEL_ID = os.getenv("CHANNEL_ID", "@cyberrr_news")

RSS_FEEDS = {
    "#Игры": "https://rss.stopgame.ru/rss_news.xml",
    "#Киберспорт": "https://www.goha.ru/rss/:Киберспорт",
    "#Dota2": "https://dota2.ru/news/rss/",
}

FILTERED_FEEDS = {
    "#Fortnite": {
        "urls": [
            "https://rss.stopgame.ru/rss_news.xml",
            "https://www.goha.ru/rss/:Киберспорт",
        ],
        "keywords": ("fortnite", "фортнайт"),
    },
    "#CS2": {
        "urls": [
            "https://rss.stopgame.ru/rss_news.xml",
            "https://www.goha.ru/rss/:Киберспорт",
        ],
        "keywords": ("cs2", "counter-strike", "кс2", "кс 2"),
    },
}

SEEN_FILE = "seen_news.json"
TEMP_DIR = "temp_images"
MAX_POSTS_PER_FEED = 3
MAX_BODY_CHARS = 650
MAX_IMAGES = 4
MAX_AGE_HOURS = 48
MAX_SEEN_ITEMS = 1500  # чтобы файл истории не разрастался бесконечно

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/rss+xml, application/xml, text/xml, */*",
    "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
}

JUNK_PHRASES = (
    "we use cookies",
    "accept all",
    "reject all",
    "cookie policy",
    "privacy policy",
    "non-personalized content",
    "personalized ads",
    "more options",
    "используем cookie",
    "политика конфиденциальности",
)
# =============================================


def load_seen() -> list[str]:
    if not os.path.exists(SEEN_FILE):
        return []
    try:
        with open(SEEN_FILE, "r", encoding="utf-8") as file:
            data = json.load(file)
            return data if isinstance(data, list) else []
    except Exception:
        return []


def save_seen(seen_list: list[str]) -> None:
    trimmed = seen_list[-MAX_SEEN_ITEMS:]
    with open(SEEN_FILE, "w", encoding="utf-8") as file:
        json.dump(trimmed, file, ensure_ascii=False, indent=2)


def detect_game_tag(default_tag: str, title: str, body: str) -> str:
    combined = f"{title} {body}".lower()
    if "fortnite" in combined or "фортнайт" in combined:
        return "#Fortnite"
    if any(k in combined for k in ("cs2", "counter-strike", "кс2", "кс 2")):
        return "#CS2"
    if "dota" in combined or "дота" in combined:
        return "#Dota2"
    return default_tag


def is_junk_text(text: str) -> bool:
    lower = text.lower()
    return any(phrase in lower for phrase in JUNK_PHRASES)


def extract_article_content(url: str) -> tuple[str, list[str]]:
    body_text = ""
    images: list[str] = []

    try:
        resp = requests.get(url, headers=HEADERS, timeout=15, allow_redirects=True)
        resp.raise_for_status()
        final_url = resp.url

        soup = BeautifulSoup(resp.text, "html.parser")
        container = soup.find("article") or soup

        paragraphs: list[str] = []
        current_len = 0
        for p in container.find_all("p"):
            text = " ".join(p.get_text().split())
            if len(text) < 40 or is_junk_text(text):
                continue
            paragraphs.append(text)
            current_len += len(text) + 2
            if current_len >= MAX_BODY_CHARS:
                break

        if paragraphs:
            body_text = "\n\n".join(paragraphs)[:MAX_BODY_CHARS].rstrip()
            if len(body_text) == MAX_BODY_CHARS:
                body_text += "..."

        bad_words = (
            "icon", "logo", "avatar", "svg", "sprite", "pixel",
            "button", "banner", "ads", "spinner", "emoji", "consent"
        )
        for img in container.find_all("img"):
            src = (
                img.get("src")
                or img.get("data-src")
                or img.get("data-original")
                or img.get("data-lazy-src")
            )
            if not src or src.startswith("data:"):
                continue

            full_img_url = urljoin(final_url, src.strip())
            lower_url = full_img_url.lower()

            if any(word in lower_url for word in bad_words):
                continue

            width = img.get("width")
            height = img.get("height")
            if width and width.isdigit() and int(width) < 200:
                continue
            if height and height.isdigit() and int(height) < 150:
                continue

            if full_img_url not in images:
                images.append(full_img_url)
            if len(images) >= MAX_IMAGES:
                break

    except Exception as err:
        print(f"   Не удалось разобрать статью ({url}): {err}")

    return body_text, images


def download_images(image_urls: list[str]) -> list[str]:
    os.makedirs(TEMP_DIR, exist_ok=True)
    saved_paths: list[str] = []

    for idx, img_url in enumerate(image_urls):
        try:
            resp = requests.get(img_url, headers=HEADERS, timeout=15)
            resp.raise_for_status()
            content_type = resp.headers.get("Content-Type", "").lower()

            if "image" not in content_type and not img_url.lower().endswith((".jpg", ".jpeg", ".png", ".webp")):
                continue
            if len(resp.content) < 5000:
                continue

            ext = ".jpg"
            if "png" in content_type or img_url.lower().endswith(".png"):
                ext = ".png"
            elif "webp" in content_type or img_url.lower().endswith(".webp"):
                ext = ".webp"

            file_path = os.path.join(TEMP_DIR, f"img_{int(time.time())}_{idx}{ext}")
            with open(file_path, "wb") as f:
                f.write(resp.content)
            saved_paths.append(file_path)
        except Exception:
            continue

    return saved_paths


def cleanup_files(file_paths: list[str]) -> None:
    for path in file_paths:
        try:
            if os.path.exists(path):
                os.remove(path)
        except Exception:
            pass


def build_post_text(tag: str, title: str, body: str, link: str, max_total_len: int = 4096) -> str:
    safe_tag = html.escape(tag)
    safe_title = html.escape(title)
    safe_link = html.escape(link, quote=True)

    header = f"{safe_tag}\n\n<b>{safe_title}</b>"
    footer = f'<a href="{safe_link}">Источник</a>'

    if not body:
        return f"{header}\n\n{footer}"[:max_total_len]

    safe_body = html.escape(body)
    overhead = len(header) + len(footer) + 4
    allowed_body_len = max_total_len - overhead

    if allowed_body_len <= 20:
        return f"{header}\n\n{footer}"[:max_total_len]

    if len(safe_body) > allowed_body_len:
        safe_body = safe_body[: max(0, allowed_body_len - 3)].rstrip() + "..."

    return f"{header}\n\n{safe_body}\n\n{footer}"


def send_text_message(text: str) -> bool:
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": CHANNEL_ID,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": False,
    }
    resp = requests.post(url, json=payload, timeout=20)
    if not resp.ok:
        print("   Ошибка sendMessage:", resp.text)
        return False
    return True


def send_single_photo_one_message(file_path: str, tag: str, title: str, body: str, link: str) -> bool:
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendPhoto"
    caption = build_post_text(tag, title, body, link, max_total_len=1024)
    with open(file_path, "rb") as photo_file:
        data = {"chat_id": CHANNEL_ID, "caption": caption, "parse_mode": "HTML"}
        resp = requests.post(url, data=data, files={"photo": photo_file}, timeout=30)
        if not resp.ok:
            print("   Ошибка sendPhoto:", resp.text)
            return False
        return True


def send_media_album_one_message(file_paths: list[str], tag: str, title: str, body: str, link: str) -> bool:
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMediaGroup"
    caption = build_post_text(tag, title, body, link, max_total_len=1024)
    media = []
    files = {}

    for idx, path in enumerate(file_paths):
        attach_name = f"photo_{idx}"
        item = {"type": "photo", "media": f"attach://{attach_name}"}
        if idx == 0:
            item["caption"] = caption
            item["parse_mode"] = "HTML"
        media.append(item)
        files[attach_name] = open(path, "rb")

    try:
        resp = requests.post(
            url,
            data={"chat_id": CHANNEL_ID, "media": json.dumps(media, ensure_ascii=False)},
            files=files,
            timeout=40,
        )
        if not resp.ok:
            print("   Ошибка sendMediaGroup:", resp.text)
            return False
        return True
    finally:
        for f in files.values():
            try:
                f.close()
            except Exception:
                pass


def publish_news(default_tag: str, title: str, body: str, image_urls: list[str], link: str) -> tuple[bool, int]:
    tag = detect_game_tag(default_tag, title, body)
    downloaded_paths = download_images(image_urls) if image_urls else []

    try:
        if len(downloaded_paths) >= 2:
            if send_media_album_one_message(downloaded_paths, tag, title, body, link):
                return True, len(downloaded_paths)
            if send_single_photo_one_message(downloaded_paths[0], tag, title, body, link):
                return True, 1
            return send_text_message(build_post_text(tag, title, body, link)), 0

        if len(downloaded_paths) == 1:
            if send_single_photo_one_message(downloaded_paths[0], tag, title, body, link):
                return True, 1
            return send_text_message(build_post_text(tag, title, body, link)), 0

        return send_text_message(build_post_text(tag, title, body, link)), 0
    finally:
        cleanup_files(downloaded_paths)

def is_recent_entry(entry: dict, max_age_hours: int = MAX_AGE_HOURS) -> bool:
    parsed_time = entry.get("published_parsed") or entry.get("updated_parsed")
    if not parsed_time:
        return False

    entry_ts = calendar.timegm(parsed_time)
    now_ts = datetime.now(timezone.utc).timestamp()
    age_hours = (now_ts - entry_ts) / 3600
    return age_hours <= max_age_hours

def process_entry(default_tag: str, entry: dict, seen_list: list[str], seen_set: set[str]) -> bool:
    link = entry.get("link", "").strip()
    title = entry.get("title", "").strip()

    if not link or not title:
        return False
    if link in seen_set or title in seen_set:
        return False
    if not is_recent_entry(entry):
        return False
    body, image_urls = extract_article_content(link)
    ok, photos_sent = publish_news(default_tag, title, body, image_urls, link)

    if ok:
        seen_list.extend([link, title])
        seen_set.update([link, title])
        save_seen(seen_list)
        print(f"Опубликовано: {title} (фото: {photos_sent}, символов: {len(body)})")
        time.sleep(3)
        return True
    return False


def run_once() -> None:
    seen_list = load_seen()
    seen_set = set(seen_list)
    print("Запуск проверки новостей CyberNews...")

    for default_tag, rss_url in RSS_FEEDS.items():
        try:
            resp = requests.get(rss_url, headers=HEADERS, timeout=15)
            resp.raise_for_status()
            feed = feedparser.parse(resp.text)
            print(f"[{default_tag}]: записей={len(feed.entries)}")

            for entry in reversed(feed.entries[:MAX_POSTS_PER_FEED]):
                process_entry(default_tag, entry, seen_list, seen_set)
        except Exception as err:
            print(f"Ошибка при обработке ленты {rss_url}: {err}")

    for tag, cfg in FILTERED_FEEDS.items():
        keywords = cfg["keywords"]
        matched_count = 0

        for rss_url in cfg["urls"]:
            if matched_count >= MAX_POSTS_PER_FEED:
                break
            try:
                resp = requests.get(rss_url, headers=HEADERS, timeout=15)
                resp.raise_for_status()
                feed = feedparser.parse(resp.text)

                for entry in reversed(feed.entries[:30]):
                    if matched_count >= MAX_POSTS_PER_FEED:
                        break
                    title = entry.get("title", "").strip()
                    summary = entry.get("summary", "").strip()
                    if any(kw in f"{title} {summary}".lower() for kw in keywords):
                        if process_entry(tag, entry, seen_list, seen_set):
                            matched_count += 1
            except Exception as err:
                print(f"Ошибка при обработке ленты {tag} ({rss_url}): {err}")

        print(f"[{tag}]: новых постов = {matched_count}")

    print("Проверка завершена.")


if __name__ == "__main__":
    run_once()
