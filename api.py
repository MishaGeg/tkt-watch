import gzip
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from urllib.parse import urljoin, urlsplit

ENV_FILE = Path(__file__).resolve().parent / ".env"
KEY_PATTERN = re.compile(r'apiKey:"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"')
KEY_ERRORS = {"IntegrationChannelNotFound"}
override = {"key": None}


class ApiError(Exception):
    def __init__(self, status, code):
        super().__init__(f"HTTP {status} {code}")
        self.status = status
        self.code = code


class KeyRejected(Exception):
    pass


def site_root():
    parts = urlsplit(os.environ["WATCH_URL"])
    return f"{parts.scheme}://{parts.netloc}"


def gateway():
    parts = urlsplit(os.environ["WATCH_URL"])
    return f"{parts.scheme}://gateway.{parts.netloc}"


def api_key():
    key = override["key"] or os.environ.get("API_KEY")
    if not key:
        raise RuntimeError("API_KEY is not set, add it to .env or the repo secrets")
    return key


def use_key(key):
    override["key"] = key


def headers():
    return {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36",
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "ka-GE,ka;q=0.9",
        "Accept-Encoding": "gzip",
        "Origin": site_root(),
        "Referer": site_root() + "/",
    }


def read_body(response):
    body = response.read()
    return gzip.decompress(body) if body[:2] == b"\x1f\x8b" else body


def call(request):
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.loads(read_body(response))
    except urllib.error.HTTPError as error:
        try:
            code = json.loads(read_body(error)).get("code", "")
        except Exception:
            code = ""
        if code in KEY_ERRORS:
            raise KeyRejected(code) from None
        raise ApiError(error.code, code) from None


def get(path, **params):
    params["api_key"] = api_key()
    return call(urllib.request.Request(f"{gateway()}/{path}?{urllib.parse.urlencode(params)}", headers=headers()))


def choose_seat(seat):
    extra = {"Content-Type": "application/json", "api_key": api_key(), "x-meta-event-id": f"cart_{uuid.uuid4()}"}
    body = {"seats": [{"quantity": 1, "seatId": seat["seat_id"], "ticketTypeId": seat["ticket_type"]}], "accessCode": None}
    request = urllib.request.Request(
        f"{gateway()}/groot/Booking/choose-seat?api_key={api_key()}",
        data=json.dumps(body).encode(),
        headers=dict(headers(), **extra),
        method="POST",
    )
    return call(request)


def checkout_link(order_key):
    return f"{site_root()}/checkout?orderkey={order_key}"


def category_id():
    code = urlsplit(os.environ["WATCH_URL"]).path.strip("/").split("/")[0]
    for category in get("Categories"):
        if category.get("code") == code:
            return category["categoryId"]
    raise RuntimeError("No category matches the watched page path")


def list_shows():
    return [
        {"id": f"show:{s['showId']}", "number": s["showId"], "url": f"{site_root()}/show/{s['showId']}", "title": s["name"]}
        for s in get("Shows/List", categoryId=category_id()).get("shows", [])
    ]


def show_details(number):
    try:
        return get("Shows/new", itemId=number, category="Show", accessCode="")
    except ApiError as error:
        if error.code == "NotFound":
            raise KeyRejected("a listed show was not found") from None
        raise


def seat_map(map_id):
    return get("Events/Map", mapId=map_id, orderKey="", onlyAccessCodeSeats="false")


def fetch_text(url):
    request = urllib.request.Request(url, headers=dict(headers(), Accept="*/*"))
    with urllib.request.urlopen(request, timeout=30) as response:
        return read_body(response).decode("utf-8", "replace")


def find_key():
    page = fetch_text(os.environ["WATCH_URL"])
    for src in dict.fromkeys(re.findall(r'src="([^"]+\.js[^"]*)"', page)):
        match = KEY_PATTERN.search(fetch_text(urljoin(os.environ["WATCH_URL"], src)))
        if match:
            return match.group(1)
    raise RuntimeError("No API key found in the site's scripts")


def save_key_locally(key):
    lines = ENV_FILE.read_text(encoding="utf-8").splitlines() if ENV_FILE.exists() else []
    lines = [line for line in lines if not line.startswith("API_KEY=")] + [f"API_KEY={key}"]
    ENV_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")
    subprocess.run(["gh", "secret", "set", "API_KEY"], input=key, text=True, check=True, cwd=ENV_FILE.parent)


def main():
    from telegram import load_env

    sys.stdout.reconfigure(encoding="utf-8")
    load_env()
    key = find_key()
    if key == os.environ.get("API_KEY"):
        print("The API key has not changed")
        return
    save_key_locally(key)
    print("New API key saved to .env and the repo secret")


if __name__ == "__main__":
    main()
