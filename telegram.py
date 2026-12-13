import json
import os
import sys
import urllib.parse
import urllib.request
from pathlib import Path

ENV_FILE = Path(__file__).resolve().parent / ".env"


def load_env():
    if not ENV_FILE.exists():
        return
    for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
        name, sep, value = line.partition("=")
        if sep and name.strip() and value.strip() and not os.environ.get(name.strip()):
            os.environ[name.strip()] = value.strip()


def call_api(method, params=None):
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    if not token:
        sys.exit("TELEGRAM_BOT_TOKEN is not set")
    data = urllib.parse.urlencode(params or {}).encode()
    request = urllib.request.Request(f"https://api.telegram.org/bot{token}/{method}", data=data)
    with urllib.request.urlopen(request, timeout=30) as response:
        body = json.loads(response.read())
    if not body.get("ok"):
        raise RuntimeError(f"Telegram {method} failed: {body.get('description')}")
    return body["result"]


def chat_ids_from(name):
    return [c.strip() for c in os.environ.get(name, "").split(",") if c.strip()]


def send_message(text, alert=False):
    chat_ids = chat_ids_from("TELEGRAM_CHAT_ID")
    if alert:
        chat_ids = chat_ids_from("TELEGRAM_ALERT_CHAT_ID") or chat_ids[:1]
    if not chat_ids:
        sys.exit("TELEGRAM_CHAT_ID is not set")
    for chat_id in chat_ids:
        call_api("sendMessage", {"chat_id": chat_id, "text": text, "disable_web_page_preview": "true"})


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    load_env()
    if len(sys.argv) > 1 and sys.argv[1] == "test":
        send_message("სატესტო შეტყობინება")
        print("Test message sent")
        return
    chats = {}
    for update in call_api("getUpdates"):
        chat = (update.get("message") or {}).get("chat")
        if chat:
            chats[chat["id"]] = chat.get("first_name") or chat.get("title") or ""
    if not chats:
        print("No messages found. Send any message to your bot in Telegram, then run this again.")
    for chat_id, name in chats.items():
        print(f"TELEGRAM_CHAT_ID={chat_id}  ({name})")


if __name__ == "__main__":
    main()
