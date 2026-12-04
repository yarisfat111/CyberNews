import argparse
import calendar
from datetime import datetime, timezone
import html
import json
import os
import time
from urllib.parse import urljoin

from bs4 import BeautifulSoup
import feedparser
import requests

# ================= НАСТРОЙКИ =================
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
CHANNEL_ID = os.getenv("CHANNEL_ID", "@cyberrr_news").strip()

RSS_FEEDS = {
    "#Игры": [
        "https://rss.stopgame.ru/rss_news.xml",
        "https://dtf.ru/rss/all",
    ],
    "#Киберспорт": [
        "https://www.goha.ru/rss/:Киберспорт",
    ],
    "#Dota2": [
        "https://dota2.ru/news/rss/",
    ],
    # HLTV с GitHub Actions часто отдаёт 403, поэтому оставляем резервный источник по CS2:
    "#CS2": [
        "https://www.cybersport.ru/rss/materials",
    ],
}

SEEN_FILE = "seen_news.json"
SEEN_IMAGES_FILE = "seen_images.json"
POST_STATE_FILE = "last_post_state.json"
TEMP_DIR = "temp_images"

MIN_POST_INTERVAL_MINUTES = 5
MIN_POST_INTERVAL_SECONDS = MIN_POST_INTERVAL_MINUTES * 60
MAX_POSTS_PER_RUN = 1        # строго 1 пост за один запуск, чтобы не было шквала
MAX_BODY_CHARS = 650
MAX_IMAGES = 4
MAX_AGE_HOURS = 48
MAX_SEEN_ITEMS = 1500
MAX_SEEN_IMAGES = 3000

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

BAD_IMAGE_WORDS = (
    "icon", "logo", "avatar", "svg", "sprite", "pixel",
    "button", "banner", "ads", "spinner", "emoji", "consent",
    "meme", "simpson", "reaction"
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


def load_seen_images() -> list[str]:
    if not os.path.exists(SEEN_IMAGES_FILE):
        return []
    try:
        with open(SEEN_IMAGES_FILE, "r", encoding="utf-8") as file:
            data = json.load(file)
            return data if isinstance(data, list) else []
    except Exception:
        return []


def save_seen_images(seen_images_list: list[str]) -> None:
    trimmed = seen_images_list[-MAX_SEEN_IMAGES:]
    with open(SEEN_IMAGES_FILE, "w", encoding="utf-8") as file:
        json.dump(trimmed, file, ensure_ascii=False, indent=2)


def load_last_post_timestamp() -> float:
    if not os.path.exists(POST_STATE_FILE):
        return 0.0
    try:
        with open(POST_STATE_FILE, "r", encoding="utf-8") as file:
            data = json.load(file)
            if isinstance(data, dict):
                return float(data.get("last_post_ts", 0.0))
    except Exception:
        pass
    return 0.0


def save_last_post_timestamp(ts: float) -> None:
    with open(POST_STATE_FILE, "w", encoding="utf-8") as file:
        json.dump({"last_post_ts": ts}, file, ensure_ascii=False, indent=2)


def can_publish_now(min_interval_seconds: int = MIN_POST_INTERVAL_SECONDS) -> tuple[bool, int]:
    last_ts = load_last_post_timestamp()
    if last_ts <= 0:
        return True, 0
    elapsed = time.time() - last_ts
    remaining = int(min_interval_seconds - elapsed)
    if remaining > 0:
        return False, remaining
    return True, 0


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


def smart_trim_text(text: str, max_len: int) -> str:
    text = " ".join(text.split()).strip()
    if len(text) <= max_len:
        return text

    cut = text[:max_len].rstrip()
    last_sentence_end = max(cut.rfind("."), cut.rfind("!"), cut.rfind("?"))
    if last_sentence_end >= int(max_len * 0.5):
        return cut[: last_sentence_end + 1].strip()

    last_space = cut.rfind(" ")
    if last_space > 0:
        cut = cut[:last_space].rstrip(" ,;:-")

    return cut


def extract_article_content(url: str, seen_images_set: set[str]) -> tuple[str, list[str]]:
    body_text = ""
    images: list[str] = []

    try:
        resp = requests.get(url, headers=HEADERS, timeout=15, allow_redirects=True)
        resp.raise_for_status()
        final_url = resp.url

        soup = BeautifulSoup(resp.text, "html.parser")
        container = soup.find("article") or soup

        selected_paragraphs: list[str] = []
        current_len = 0

        for p in container.find_all("p"):
            text = " ".join(p.get_text().split())
            if len(text) < 40 or is_junk_text(text):
                continue

            sep_len = 2 if selected_paragraphs else 0
            if current_len + sep_len + len(text) <= MAX_BODY_CHARS:
                selected_paragraphs.append(text)
                current_len += sep_len + len(text)
            else:
                if not selected_paragraphs:
                    trimmed_first = smart_trim_text(text, MAX_BODY_CHARS)
                    if trimmed_first:
                        selected_paragraphs.append(trimmed_first)
                break

        if selected_paragraphs:
            body_text = "\n\n".join(selected_paragraphs)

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

            if full_img_url in seen_images_set:
                continue
            if any(word in lower_url for word in BAD_IMAGE_WORDS):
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


def download_images(image_urls: list[str]) -> list[tuple[str, str]]:
    os.makedirs(TEMP_DIR, exist_ok=True)
    saved_items: list[tuple[str, str]] = []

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
            saved_items.append((file_path, img_url))
        except Exception:
            continue

    return saved_items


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

    overhead = len(header) + len(footer) + 4
    allowed_body_len = max_total_len - overhead

    if allowed_body_len <= 20:
        return f"{header}\n\n{footer}"[:max_total_len]

    trimmed_body = smart_trim_text(body, allowed_body_len)
    if not trimmed_body:
        return f"{header}\n\n{footer}"[:max_total_len]

    safe_body = html.escape(trimmed_body)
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


def publish_news(
    default_tag: str, title: str, body: str, image_urls: list[str], link: str
) -> tuple[bool, int, list[str]]:
    tag = detect_game_tag(default_tag, title, body)
    downloaded_items = download_images(image_urls) if image_urls else []
    downloaded_paths = [p for p, _ in downloaded_items]

    try:
        if len(downloaded_items) >= 2:
            if send_media_album_one_message(downloaded_paths, tag, title, body, link):
                used_urls = [u for _, u in downloaded_items]
                return True, len(downloaded_items), used_urls
            if send_single_photo_one_message(downloaded_items[0][0], tag, title, body, link):
                return True, 1, [downloaded_items[0][1]]
            return send_text_message(build_post_text(tag, title, body, link)), 0, []

        if len(downloaded_items) == 1:
            if send_single_photo_one_message(downloaded_items[0][0], tag, title, body, link):
                return True, 1, [downloaded_items[0][1]]
            return send_text_message(build_post_text(tag, title, body, link)), 0, []

        return send_text_message(build_post_text(tag, title, body, link)), 0, []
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


def process_entry(
    default_tag: str,
    entry: dict,
    seen_list: list[str],
    seen_set: set[str],
    seen_images_list: list[str],
    seen_images_set: set[str],
) -> bool:
    link = entry.get("link", "").strip()
    title = entry.get("title", "").strip()

    if not link or not title:
        return False
    if link in seen_set or title in seen_set:
        return False
    if not is_recent_entry(entry):
        return False

    body, image_urls = extract_article_content(link, seen_images_set)
    ok, photos_sent, used_image_urls = publish_news(default_tag, title, body, image_urls, link)

    if ok:
        save_last_post_timestamp(time.time())

        seen_list.extend([link, title])
        seen_set.update([link, title])
        save_seen(seen_list)

        if used_image_urls:
            new_imgs = [u for u in used_image_urls if u not in seen_images_set]
            if new_imgs:
                seen_images_list.extend(new_imgs)
                seen_images_set.update(new_imgs)
                save_seen_images(seen_images_list)

        print(f"Опубликовано: {title} (фото: {photos_sent}, символов: {len(body)})")
        return True
    return False


def run_once() -> None:
    if not BOT_TOKEN:
        raise RuntimeError("Не задан BOT_TOKEN в переменных окружения.")

    can_post, remaining_sec = can_publish_now()
    if not can_post:
        print(
            f"Пропуск отправки: с прошлого поста прошло меньше "
            f"{MIN_POST_INTERVAL_MINUTES} мин (осталось ~{remaining_sec} сек)."
        )
        return

    seen_list = load_seen()
    seen_set = set(seen_list)
    seen_images_list = load_seen_images()
    seen_images_set = set(seen_images_list)
    print("Запуск проверки новостей CyberNews...")

    total_published = 0

    for default_tag, rss_urls in RSS_FEEDS.items():
        if total_published >= MAX_POSTS_PER_RUN:
            break

        urls = [rss_urls] if isinstance(rss_urls, str) else rss_urls
        published_in_tag = 0

        for rss_url in urls:
            if total_published >= MAX_POSTS_PER_RUN:
                break
            try:
                resp = requests.get(rss_url, headers=HEADERS, timeout=15)
                resp.raise_for_status()
                feed = feedparser.parse(resp.text)
                print(f"[{default_tag} | {rss_url}]: записей={len(feed.entries)}")

                for entry in reversed(feed.entries):
                    if total_published >= MAX_POSTS_PER_RUN:
                        break
                    if process_entry(
                        default_tag,
                        entry,
                        seen_list,
                        seen_set,
                        seen_images_list,
                        seen_images_set,
                    ):
                        published_in_tag += 1
                        total_published += 1
            except Exception as err:
                print(f"Ошибка при обработке ленты {rss_url}: {err}")

        print(f"[{default_tag}]: новых постов = {published_in_tag}")

    print(f"Проверка завершена. Опубликовано постов: {total_published}.")


def run_loop(interval_minutes: int = MIN_POST_INTERVAL_MINUTES) -> None:
    interval_seconds = max(60, interval_minutes * 60)
    while True:
        try:
            run_once()
        except Exception as err:
            print(f"Ошибка во время цикла проверки: {err}")
        time.sleep(interval_seconds)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="CyberNews Telegram bot")
    parser.add_argument(
        "--loop",
        action="store_true",
        help="Запускать проверку в бесконечном цикле с интервалом MIN_POST_INTERVAL_MINUTES",
    )
    args = parser.parse_args()

    if args.loop:
        run_loop()
    else:
        run_once()
