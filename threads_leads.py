"""Поиск заказов в Threads через Apify (easyapi/threads-search-scraper).

Раз в день ищет свежие посты по ключевым фразам, пропускает их через тот же
фильтр, что и Telegram (lead_filter.py), и шлёт подходящие в бота «Мои заказы».

Нужно в .env / секретах GitHub: APIFY_TOKEN, NOTIFY_BOT_TOKEN, NOTIFY_CHAT_ID
Запуск вручную:  python threads_leads.py
"""
import hashlib
import html
import json
import os
import sys
import urllib.parse
import urllib.request
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

BASE = Path(__file__).resolve().parent
ENV_FILE = BASE / ".env"
SEEN_FILE = BASE / "threads_seen.json"
LAST_RUN_FILE = BASE / "threads_last_run.txt"  # дата последнего поиска

if ENV_FILE.exists():
    for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.strip().startswith("#"):
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())

import lead_filter  # noqa: E402

APIFY_TOKEN = os.environ.get("APIFY_TOKEN", "").strip()
BOT_TOKEN = os.environ.get("NOTIFY_BOT_TOKEN", "").strip()
CHAT_ID = os.environ.get("NOTIFY_CHAT_ID", "").strip()
ACTOR = "easyapi~threads-search-scraper"

# Что ищем. Каждая фраза ≈ 10 постов ≈ $0.05 за запуск. Можно править.
KEYWORDS = [
    "ищу разработчика сайта",
    "кто сделает сайт",
    "посоветуйте разработчика",
    "ищу программиста",
    "кто делает телеграм ботов",
    "нужен разработчик приложения",
]
POSTS_PER_KEYWORD = 10
FRESH = "2 days"  # берём только посты за последние 2 дня


def run_apify():
    url = (f"https://api.apify.com/v2/acts/{ACTOR}/run-sync-get-dataset-items"
           f"?token={urllib.parse.quote(APIFY_TOKEN)}&timeout=280")
    body = json.dumps({
        "keywords": KEYWORDS,
        "sortBy": "recent",
        "maxPostsPerKeyword": POSTS_PER_KEYWORD,
        "postedAfter": FRESH,
    }).encode()
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=300) as r:
        return json.loads(r.read().decode())


def notify(text):
    if not BOT_TOKEN or not CHAT_ID:
        if not os.environ.get("GITHUB_ACTIONS"):
            print(text)
        return False
    data = urllib.parse.urlencode({"chat_id": CHAT_ID, "text": text, "parse_mode": "HTML",
                                   "disable_web_page_preview": "true"}).encode()
    try:
        urllib.request.urlopen(f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
                               data=data, timeout=20)
        return True
    except Exception as e:
        print("Не удалось отправить:", type(e).__name__)
        return False


def pick(item, *names):
    for n in names:
        v = item.get(n)
        if v:
            return str(v)
    return ""


def main():
    if not APIFY_TOKEN:
        sys.exit("Нет APIFY_TOKEN (в .env или в секретах GitHub)")
    import datetime as _dt
    today = (_dt.datetime.utcnow() + _dt.timedelta(hours=5)).strftime("%Y-%m-%d")  # дата по Астане
    if "--daily" in sys.argv:
        hour = (_dt.datetime.utcnow() + _dt.timedelta(hours=5)).hour
        last = LAST_RUN_FILE.read_text().strip() if LAST_RUN_FILE.exists() else ""
        if last == today or hour < 9:
            print("Threads: сегодня уже искали или ещё рано (до 9:00) — пропуск")
            return
    LAST_RUN_FILE.write_text(today)
    try:
        seen = json.loads(SEEN_FILE.read_text(encoding="utf-8"))
    except Exception:
        seen = {}
    items = run_apify()
    sent = 0
    for it in items:
        text = pick(it, "text", "caption")
        url = pick(it, "postUrl", "url")
        key = hashlib.md5((url or text[:300]).encode()).hexdigest()
        if not text or key in seen:
            continue
        ok, reason = lead_filter.check(text, strict=True)
        if not ok:
            continue
        user = pick(it, "handle", "username").lstrip("@")
        when = pick(it, "publishedAtDisplay", "publishedAt", "timestamp")[:16]
        short = text if len(text) <= 900 else text[:900] + "…"
        msg = "\n".join(x for x in [
            "🧵 <b>Threads: похоже на заказ</b>",
            f"👤 <a href=\"https://www.threads.com/@{html.escape(user)}\">@{html.escape(user)}</a> · {html.escape(when)}" if user else None,
            "",
            html.escape(short),
            "",
            f"<i>почему: {html.escape(reason)}</i>",
            f'<a href="{html.escape(url)}">➡️ Открыть пост</a>' if url else None,
        ] if x is not None)
        if notify(msg):
            seen[key] = 1
            sent += 1
    keep = dict(list(seen.items())[-3000:])
    SEEN_FILE.write_text(json.dumps(keep), encoding="utf-8")
    print(f"Постов из Threads: {len(items)}, отправлено заказов: {sent}")


if __name__ == "__main__":
    main()
