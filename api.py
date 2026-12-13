import gzip
import json
import os
import urllib.parse
import urllib.request
import uuid
from urllib.parse import urlsplit


def site_root():
    parts = urlsplit(os.environ["WATCH_URL"])
    return f"{parts.scheme}://{parts.netloc}"


def gateway():
    parts = urlsplit(os.environ["WATCH_URL"])
    return f"{parts.scheme}://gateway.{parts.netloc}"


def api_key():
    key = os.environ.get("API_KEY")
    if not key:
        raise RuntimeError("API_KEY is not set, add it to .env or the repo secrets")
    return key


def headers():
    return {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36",
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "ka-GE,ka;q=0.9",
        "Accept-Encoding": "gzip",
        "Origin": site_root(),
        "Referer": site_root() + "/",
    }


def call(request):
    with urllib.request.urlopen(request, timeout=30) as response:
        body = response.read()
        if response.headers.get("Content-Encoding") == "gzip":
            body = gzip.decompress(body)
    return json.loads(body)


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
    return get("Shows/new", itemId=number, category="Show", accessCode="")


def seat_map(map_id):
    return get("Events/Map", mapId=map_id, orderKey="", onlyAccessCodeSeats="false")
