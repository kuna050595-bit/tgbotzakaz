"""Бот-искатель заказов в Telegram.

Читает чаты и группы, в которых ты состоишь, и при сообщении вида
«нужен сайт / кто сделает бота / ищу разработчика приложения»
присылает тебе уведомление через твоего бота (с ссылкой на сообщение и автором).

Сам он никому не пишет: отвечаешь ты, вручную.

Команды:
  python tg_leads.py login            — первый вход в аккаунт (один раз)
  python tg_leads.py login_qr         — вход по QR-коду, если код не приходит
  python tg_leads.py listen           — работать в реальном времени (комп включён)
  python tg_leads.py scan 60          — один проход по последним 60 минутам (для GitHub Actions)
  python tg_leads.py history 72       — разово прочесать последние 72 часа (найти лиды сразу)
  python tg_leads.py chats            — показать, какие чаты бот видит
  python tg_leads.py test "текст"     — проверить, поймает ли фильтр такое сообщение
"""
import asyncio
import hashlib
import html
import json
import os
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from telethon import TelegramClient, events
from telethon.sessions import StringSession
from telethon.tl.types import Channel, Chat

import lead_filter

try:  # чтобы эмодзи и кириллица нормально печатались в консоли Windows
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

BASE = Path(__file__).resolve().parent
ENV_FILE = BASE / ".env"
SEEN_FILE = BASE / "seen.json"
HEARTBEAT_FILE = BASE / "heartbeat.txt"  # дата последнего отчёта «бот работает»


# ---------- настройки ----------
def load_env():
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def save_env_value(key, value):
    lines = ENV_FILE.read_text(encoding="utf-8").splitlines() if ENV_FILE.exists() else []
    lines = [l for l in lines if not l.strip().startswith(key + "=")]
    lines.append(f"{key}={value}")
    ENV_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")


load_env()
API_ID = os.environ.get("TG_API_ID", "").strip()
API_HASH = os.environ.get("TG_API_HASH", "").strip()
SESSION = os.environ.get("TG_SESSION", "").strip()
BOT_TOKEN = os.environ.get("NOTIFY_BOT_TOKEN", "").strip()
NOTIFY_CHAT = os.environ.get("NOTIFY_CHAT_ID", "").strip()
# id чатов через запятую, которые НЕ читать (свои каналы, семейные чаты и т.п.)
EXCLUDE = {x.strip() for x in os.environ.get("EXCLUDE_CHATS", "").split(",") if x.strip()}
# читать ли каналы (не группы). По умолчанию нет — там в основном реклама; включить: WATCH_CHANNELS=1
WATCH_CHANNELS = os.environ.get("WATCH_CHANNELS", "0") == "1"


def need(*names):
    missing = [n for n in names if not os.environ.get(n, "").strip()]
    if missing:
        sys.exit("Не заполнено в .env: " + ", ".join(missing))


def make_client():
    need("TG_API_ID", "TG_API_HASH")
    return TelegramClient(StringSession(SESSION), int(API_ID), API_HASH,
                          device_model="tg-leads", app_version="1.0")


# ---------- уведомления ----------
def bot_api(method, params):
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/{method}"
    data = urllib.parse.urlencode(params).encode()
    with urllib.request.urlopen(url, data=data, timeout=20) as r:
        return json.loads(r.read().decode())


def ensure_notify_chat():
    """Если NOTIFY_CHAT_ID пуст — ищем его по сообщениям, которые ты написал боту."""
    global NOTIFY_CHAT
    if NOTIFY_CHAT or not BOT_TOKEN:
        return
    try:
        res = bot_api("getUpdates", {})
    except Exception as e:
        print("Бот не отвечает, проверь NOTIFY_BOT_TOKEN в .env:", e)
        return
    for upd in reversed(res.get("result", [])):
        chat = (upd.get("message") or {}).get("chat") or {}
        if chat.get("type") == "private":
            NOTIFY_CHAT = str(chat["id"])
            save_env_value("NOTIFY_CHAT_ID", NOTIFY_CHAT)
            print("Нашёл твой чат с ботом, уведомления пойдут туда.")
            return
    print("!!! Не нашёл чат с ботом. Открой своего бота, напиши ему «привет» и запусти снова.")


def send_notify(text):
    ensure_notify_chat()
    if not BOT_TOKEN or not NOTIFY_CHAT:
        if not os.environ.get("GITHUB_ACTIONS"):
            print("\n" + text + "\n")  # без бота просто печатаем в консоль (только на компе)
        return
    try:
        bot_api("sendMessage", {"chat_id": NOTIFY_CHAT, "text": text,
                                "parse_mode": "HTML", "disable_web_page_preview": "true"})
        return True
    except Exception as e:  # noqa
        print("Не удалось отправить уведомление:", type(e).__name__)
    return False


# ---------- память, чтобы не слать одно и то же ----------
def load_seen():
    try:
        return json.loads(SEEN_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_seen(seen):
    # храним последние 3000 записей
    items = sorted(seen.items(), key=lambda kv: kv[1])[-3000:]
    SEEN_FILE.write_text(json.dumps(dict(items), ensure_ascii=False), encoding="utf-8")


def text_key(text):
    norm = " ".join(text.lower().split())[:300]
    return hashlib.md5(norm.encode()).hexdigest()


# ---------- разбор сообщения ----------
def chat_allowed(chat):
    if chat is None:
        return False
    if str(chat.id) in EXCLUDE or f"-100{chat.id}" in EXCLUDE:
        return False
    if isinstance(chat, Chat):
        return True
    if isinstance(chat, Channel):
        return chat.megagroup or WATCH_CHANNELS
    return False  # личные переписки не читаем


def msg_link(chat, msg_id):
    if getattr(chat, "username", None):
        return f"https://t.me/{chat.username}/{msg_id}"
    if isinstance(chat, Channel):
        return f"https://t.me/c/{chat.id}/{msg_id}"
    return ""


def author_line(sender):
    if sender is None:
        return "автор скрыт"
    name = " ".join(filter(None, [getattr(sender, "first_name", None),
                                  getattr(sender, "last_name", None)])) \
        or getattr(sender, "title", None) or "без имени"
    name = html.escape(name)
    if getattr(sender, "username", None):
        return f'{name} — <a href="https://t.me/{sender.username}">@{sender.username}</a>'
    return f'{name} — <a href="tg://user?id={sender.id}">открыть профиль</a>'


def format_lead(chat, msg, sender, reason):
    text = msg.message or ""
    short = text if len(text) <= 900 else text[:900] + "…"
    local = msg.date.astimezone(timezone(timedelta(hours=5))).strftime("%d.%m %H:%M")
    link = msg_link(chat, msg.id)
    parts = [
        "🔥 <b>Похоже на заказ</b>",
        f"💬 {html.escape(getattr(chat, 'title', '') or 'чат')} · {local}",
        f"👤 {author_line(sender)}",
        "",
        html.escape(short),
        "",
        f"<i>почему: {html.escape(reason)}</i>",
    ]
    if link:
        parts.append(f'<a href="{link}">➡️ Открыть сообщение</a>')
    return "\n".join(parts)


async def handle(chat, msg, seen):
    if not msg or not msg.message or msg.out:
        return False
    ok, reason = lead_filter.check(msg.message)
    if not ok:
        return False
    key = text_key(msg.message)
    if key in seen:
        return False
    try:
        sender = await msg.get_sender()
    except Exception:
        sender = None
    if sender is not None and getattr(sender, "bot", False):
        return False
    if send_notify(format_lead(chat, msg, sender, reason)):
        seen[key] = int(msg.date.timestamp())  # запоминаем только реально отправленные
        return True
    return False


# ---------- команды ----------
async def cmd_login():
    need("TG_API_ID", "TG_API_HASH")
    client = TelegramClient(StringSession(), int(API_ID), API_HASH,
                            device_model="tg-leads", app_version="1.0")
    await client.start()  # спросит номер телефона, код из Telegram и пароль 2FA, если есть
    me = await client.get_me()
    save_env_value("TG_SESSION", client.session.save())
    print(f"\nГотово, вошёл как {me.first_name} (@{me.username}). Сессия сохранена в .env")
    print("ВАЖНО: строку TG_SESSION никому не показывай — это доступ к твоему аккаунту.")
    if BOT_TOKEN and not NOTIFY_CHAT:
        await find_notify_chat()
    await client.disconnect()


async def cmd_login_qr():
    """Вход по QR-коду: сканируешь телефоном, код из сообщения не нужен."""
    import getpass
    import webbrowser
    import qrcode
    import qrcode.image.svg
    from telethon.errors import SessionPasswordNeededError
    need("TG_API_ID", "TG_API_HASH")
    client = TelegramClient(StringSession(), int(API_ID), API_HASH,
                            device_model="tg-leads", app_version="1.0")
    await client.connect()
    qr = await client.qr_login()
    page = BASE / "qr_login.html"

    def show(url):
        img = qrcode.make(url, image_factory=qrcode.image.svg.SvgPathImage, box_size=14)
        svg = img.to_string(encoding="unicode")
        page.write_text(
            "<html><head><meta charset='utf-8'><title>Вход</title></head>"
            "<body style='font-family:sans-serif;text-align:center;padding:30px'>"
            "<h2>Отсканируй телефоном</h2>"
            "<p>Telegram на телефоне → Настройки → Устройства → <b>Подключить устройство</b></p>"
            f"<div style='display:inline-block;background:#fff;padding:20px'>{svg}</div>"
            "<p>Код живёт ~30 секунд. Если устарел — обнови страницу (F5), новый уже готов.</p>"
            "</body></html>", encoding="utf-8")

    show(qr.url)
    webbrowser.open(page.as_uri())
    print("Открыл QR-код в браузере. Сканируй: Telegram на телефоне → Настройки → Устройства → Подключить устройство")
    while True:
        try:
            await qr.wait(timeout=25)
            break
        except asyncio.TimeoutError:
            await qr.recreate()
            show(qr.url)
            print("QR обновился — нажми F5 на странице в браузере")
        except SessionPasswordNeededError:
            pwd = getpass.getpass("Пароль двухэтапной проверки (символы не видны): ")
            await client.sign_in(password=pwd)
            break
    try:
        page.unlink()
    except Exception:
        pass
    me = await client.get_me()
    save_env_value("TG_SESSION", client.session.save())
    print(f"\nГотово, вошёл как {me.first_name} (@{me.username}). Сессия сохранена в .env")
    print("ВАЖНО: строку TG_SESSION никому не показывай — это доступ к твоему аккаунту.")
    if BOT_TOKEN and not NOTIFY_CHAT:
        await find_notify_chat()
    await client.disconnect()


async def find_notify_chat():
    """Находит твой chat_id: нужно один раз написать /start своему боту."""
    try:
        res = bot_api("getUpdates", {})
    except Exception as e:
        print("Не смог обратиться к боту, проверь NOTIFY_BOT_TOKEN:", e)
        return
    for upd in reversed(res.get("result", [])):
        m = upd.get("message") or {}
        chat = m.get("chat") or {}
        if chat.get("type") == "private":
            save_env_value("NOTIFY_CHAT_ID", str(chat["id"]))
            print(f"Нашёл твой чат с ботом: NOTIFY_CHAT_ID={chat['id']} (сохранено в .env)")
            return
    print("Не нашёл чат с ботом. Открой своего бота в Telegram, нажми Start и запусти login ещё раз.")


async def cmd_listen(minutes=None):
    need("TG_SESSION")
    client = make_client()
    await client.start()
    seen = load_seen()

    @client.on(events.NewMessage(incoming=True))
    async def on_msg(event):
        if event.is_private:
            return
        chat = await event.get_chat()
        if not chat_allowed(chat):
            return
        if await handle(chat, event.message, seen):
            save_seen(seen)
            print(datetime.now().strftime("%H:%M"), "лид отправлен")

    stats = {"msgs": 0}

    @client.on(events.NewMessage(incoming=True))
    async def count_msg(event):
        if not event.is_private:
            stats["msgs"] += 1

    # раз в сутки — короткий отчёт, что бот жив
    today = (datetime.now(timezone.utc) + timedelta(hours=5)).strftime("%Y-%m-%d")
    last = HEARTBEAT_FILE.read_text().strip() if HEARTBEAT_FILE.exists() else ""
    if minutes is not None and last != today:
        n_chats = 0
        async for d in client.iter_dialogs():
            if chat_allowed(d.entity):
                n_chats += 1
        sent_24h = sum(1 for ts in seen.values() if ts > datetime.now(timezone.utc).timestamp() - 86400)
        send_notify(f"✅ Бот работает. Слежу за группами: {n_chats}. Заказов за сутки: {sent_24h}.")
        HEARTBEAT_FILE.write_text(today)

    print("Слушаю чаты. Окно не закрывай. Ctrl+C — остановить.")
    if minutes is None:
        send_notify("✅ Поиск заказов запущен")
        await client.run_until_disconnected()
    else:
        try:
            await asyncio.wait_for(client.run_until_disconnected(), timeout=minutes * 60)
        except asyncio.TimeoutError:
            pass
        save_seen(seen)
        await client.disconnect()
        print(f"Слушал {minutes} мин, сообщений в группах: {stats['msgs']}. Выхожу, следующая смена продолжит")


async def scan_period(minutes):
    need("TG_SESSION")
    client = make_client()
    await client.start()
    seen = load_seen()
    since = datetime.now(timezone.utc) - timedelta(minutes=minutes)
    found = checked_chats = 0
    async for dialog in client.iter_dialogs():
        chat = dialog.entity
        if not chat_allowed(chat):
            continue
        if dialog.date and dialog.date < since:
            continue  # в чате с тех пор ничего не писали
        checked_chats += 1
        try:
            async for msg in client.iter_messages(chat, limit=500):
                if msg.date < since:
                    break
                if await handle(chat, msg, seen):
                    found += 1
        except Exception as e:
            print("пропускаю один чат:", type(e).__name__)
        await asyncio.sleep(0.5)  # бережём аккаунт от лимитов Telegram
    save_seen(seen)
    await client.disconnect()
    print(f"Проверено чатов: {checked_chats}, найдено заказов: {found}")


async def cmd_chats():
    need("TG_SESSION")
    client = make_client()
    await client.start()
    n = 0
    async for dialog in client.iter_dialogs():
        chat = dialog.entity
        if isinstance(chat, (Chat, Channel)):
            kind = "группа" if isinstance(chat, Chat) or chat.megagroup else "канал"
            mark = "✅" if chat_allowed(chat) else "⛔"
            print(f"{mark} {kind:6} id={chat.id:<14} {dialog.name}")
            n += 1
    print(f"\nВсего групп и каналов: {n}. ⛔ = исключён. Чтобы исключить чат, "
          "добавь его id в EXCLUDE_CHATS в .env через запятую.")
    await client.disconnect()


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return
    cmd = sys.argv[1]
    if cmd == "test":
        ok, reason = lead_filter.check(" ".join(sys.argv[2:]))
        print(("✅ ПОЙМАЕТ" if ok else "❌ пропустит") + " —", reason)
    elif cmd == "login":
        asyncio.run(cmd_login())
    elif cmd == "login_qr":
        asyncio.run(cmd_login_qr())
    elif cmd == "listen":
        asyncio.run(cmd_listen())
    elif cmd == "listen_for":
        asyncio.run(cmd_listen(int(sys.argv[2]) if len(sys.argv) > 2 else 340))
    elif cmd == "scan":
        asyncio.run(scan_period(int(sys.argv[2]) if len(sys.argv) > 2 else 60))
    elif cmd == "history":
        asyncio.run(scan_period(60 * (int(sys.argv[2]) if len(sys.argv) > 2 else 72)))
    elif cmd == "chats":
        asyncio.run(cmd_chats())
    else:
        print(__doc__)


if __name__ == "__main__":
    main()
