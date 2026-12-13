import json
import re
import sys
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright

FREE_STATUS = 0
NEXT_DATE = "next"
STOP = "stop"


def watch_responses(page):
    captured = {"show": None, "maps": [], "answers": []}

    def on_response(response):
        url = response.url
        try:
            if "/Booking/choose-seat" in url and response.request.method == "POST":
                captured["answers"].append(response.json())
            elif response.status != 200:
                return
            elif "/Shows/new" in url:
                captured["show"] = response.json()
            elif "/Events/Map" in url:
                captured["maps"].append(response.json())
        except Exception:
            if "/Booking/choose-seat" in url:
                captured["answers"].append({"success": False})

    page.on("response", on_response)
    return captured


def open_show_page(page, show_url):
    if show_url:
        page.goto(show_url, wait_until="domcontentloaded", timeout=90000)
        try:
            page.get_by_role("button").filter(has_text="ბილეთი").first.wait_for(timeout=30000)
        except Exception:
            print("No ticket buttons on a show page")
        page.wait_for_timeout(2000)
        consent = page.get_by_text("ვეთანხმები ყველას", exact=True)
        if consent.count() and consent.first.is_visible():
            try:
                consent.first.click(timeout=5000)
            except Exception:
                print("Cookie banner could not be clicked, continuing")
    return page.get_by_role("button").filter(has_text="ბილეთი")


def open_dates(page, show_url, captured):
    count = open_show_page(page, show_url).count()
    for i in range(count):
        buttons = open_show_page(page, show_url) if i else open_show_page(page, None)
        before = len(captured["maps"])
        try:
            buttons.nth(i).click(timeout=10000)
        except Exception:
            print(f"Could not open date {i + 1}")
            continue
        for _ in range(30):
            if len(captured["maps"]) > before:
                break
            page.wait_for_timeout(500)
        if len(captured["maps"]) == before:
            print(f"Seat map of date {i + 1} was not read")
            continue
        seat_map = captured["maps"][-1]
        event = event_for_map(captured["show"], seat_map["mapId"])
        if event is None:
            print(f"Date {i + 1} has no matching event")
            continue
        yield event, map_seats(event, seat_map)


def event_for_map(show, map_id):
    for event in (show or {}).get("events", []):
        if event.get("mapId") == map_id:
            return event
    return None


def map_seats(event, seat_map):
    prices = {str(t["id"]): t["price"]["amount"] for t in event.get("ticketTypes", [])}
    return [
        {
            "section": s["seatName"],
            "row": str(s["rowNumber"]),
            "seat": str(s["seatNumber"]),
            "free": s["status"] == FREE_STATUS and s["quantityAvailable"] > 0,
            "price": prices.get(str(s.get("ticketTypeIds", "")).split(",")[0]),
            "circle": circle_position(s.get("coordinates", "")),
        }
        for s in seat_map["seats"]
    ]


def circle_position(coordinates):
    cx = re.search(r'cx="([^"]+)"', coordinates)
    cy = re.search(r'cy="([^"]+)"', coordinates)
    if not cx or not cy:
        return None
    return cx.group(1), cy.group(1)


def scan_and_hold(browser, show_url, decide, limit):
    context = browser.new_context(locale="ka-GE", viewport={"width": 1400, "height": 1000})
    page = context.new_page()
    captured = watch_responses(page)
    try:
        for event, seats in open_dates(page, show_url, captured):
            choice = decide(event, seats)
            if choice == NEXT_DATE:
                continue
            if choice == STOP:
                return None, captured["show"]
            held, order_key = click_seats(page, captured["answers"], choice, limit)
            if not held:
                print("Hold failed: the seats were taken before the bot could click them, trying the next date")
                continue
            site = urlsplit(show_url)
            checkout_url = continue_as_guest(page) or f"{site.scheme}://{site.netloc}/checkout?orderkey={order_key}"
            return {"url": checkout_url, "seats": held, "event_id": event["id"], "date": event["date"]}, captured["show"]
        return None, captured["show"]
    finally:
        context.close()


def click_seats(page, answers, seats, limit):
    held = []
    order_key = None
    page.locator("svg circle").first.wait_for(timeout=30000)
    for seat in seats:
        if len(held) >= limit:
            break
        cx, cy = seat["circle"]
        before = len(answers)
        page.locator(f'svg circle[cx="{cx}"][cy="{cy}"]').first.click(force=True)
        for _ in range(20):
            if len(answers) > before:
                break
            page.wait_for_timeout(500)
        answer = answers[-1] if len(answers) > before else {}
        if answer.get("success") and answer.get("orderKey"):
            held.append(seat)
            order_key = answer["orderKey"]
    return held, order_key


def continue_as_guest(page):
    try:
        page.get_by_role("button").filter(has_text="გაგრძელება").last.click()
        page.get_by_text("გაგრძელება ავტორიზაციის გარეშე", exact=True).first.click(timeout=10000)
        page.wait_for_url("**/checkout?orderkey=*", timeout=20000)
        return page.url
    except Exception as error:
        print("Guest checkout step failed, using the order key link:", type(error).__name__)
        return None


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    url = sys.argv[1]
    results = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(locale="ka-GE", viewport={"width": 1400, "height": 1000})
        captured = watch_responses(page)
        try:
            for event, seats in open_dates(page, url, captured):
                free = [s for s in seats if s["free"]]
                print(event["date"], f"free {len(free)} / {len(seats)}")
                results.append({"event_id": event["id"], "date": event["date"], "seats": seats})
        finally:
            browser.close()
    if len(sys.argv) > 2:
        with open(sys.argv[2], "w", encoding="utf-8") as f:
            json.dump(results, f, ensure_ascii=False)


if __name__ == "__main__":
    main()
