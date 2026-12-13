import html
import json
import os
import re
import sys
from urllib.parse import urlsplit
from datetime import datetime, timedelta, timezone
from pathlib import Path

from playwright.sync_api import sync_playwright

from seats import NEXT_DATE, STOP, scan_and_hold
from telegram import load_env, send_message

STATE_FILE = Path(__file__).resolve().parent / "state.json"
ALERT_AFTER_FAILURES = 3
HOLD_MINUTES = 10
MIN_HOURS_BEFORE_START = 3
SEATS_TO_HOLD = 1
TBILISI = timezone(timedelta(hours=4))


def check_templates(messages):
    for name, template in messages.items():
        try:
            template.format(name="", link="", until="")
        except (KeyError, IndexError, ValueError) as error:
            sys.exit(f"The {name} message template is broken: {type(error).__name__}")
        if "{link}" not in template:
            sys.exit(f"The {name} message template has no {{link}}")


def setting(name):
    value = os.environ.get(name)
    if not value:
        sys.exit(f"{name} is not set, add it to .env or the repo secrets")
    return value


def parse_targets(text):
    targets = []
    for group in text.split(";"):
        if not group.strip():
            continue
        section, row, numbers = group.split("|")
        targets.append((section.strip(), row.strip(), [n.strip() for n in numbers.split(",") if n.strip()]))
    return targets


def scrape_shows(browser, watch_url):
    page = browser.new_page(locale="ka-GE")
    try:
        response = page.goto(watch_url, wait_until="domcontentloaded", timeout=90000)
        print(f"Watched page answered HTTP {response.status if response else '?'}")
        try:
            page.locator("a[href*='/show/'], a[href*='/event/']").first.wait_for(timeout=60000)
        except Exception:
            print("No show links appeared on the watched page")
            raise
        page.wait_for_timeout(3000)
        for _ in range(5):
            page.mouse.wheel(0, 4000)
            page.wait_for_timeout(1000)
        anchors = page.eval_on_selector_all(
            "a[href*='/show/'], a[href*='/event/']",
            "els => els.map(e => ({href: e.getAttribute('href'), text: e.innerText.trim()}))",
        )
    finally:
        page.close()

    shows = {}
    for a in anchors:
        m = re.search(r"/(show|event)/(\d+)(/[^?#]*)?", a.get("href") or "")
        if not m:
            continue
        show_id = f"{m.group(1)}:{m.group(2)}"
        show = shows.setdefault(
            show_id,
            {"id": show_id, "url": site_root(watch_url) + m.group(0), "title": "", "dates": ""},
        )
        if not show["title"] and a.get("text"):
            show["title"], show["dates"] = parse_card_text(a["text"])
    return list(shows.values())


def parse_performers(text):
    keys = []
    for name in text.split(","):
        words = name.casefold().split()
        if not words:
            continue
        surname = words[-1]
        keys.append(surname[:-1] if len(surname) > 4 and surname.endswith("ი") else surname)
    return keys


def plain_text(markup):
    return html.unescape(re.sub(r"<[^>]+>", " ", markup or "")).casefold()


def mentions_performer(markup, performers):
    text = plain_text(markup)
    return any(key in text for key in performers)


def site_root(url):
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


def parse_card_text(text):
    head = [line.strip() for line in text.split("\n\n")[0].splitlines() if line.strip()]
    if not head:
        return "", ""
    title_index = len(head) - 1
    if "₾" in head[title_index] and title_index > 0:
        title_index -= 1
    title = head[title_index]
    date_parts = [x for x in head[:title_index] if x != "გაყიდულია"]
    return title, " ".join(date_parts)


def load_state():
    if not STATE_FILE.exists():
        return None
    return json.loads(STATE_FILE.read_text(encoding="utf-8"))


def save_state(state):
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")


def wanted_free_seats(event, target):
    section, row, numbers = target
    by_number = {
        s["seat"]: s
        for s in event["seats"] or []
        if s["section"] == section and s["row"] == row and s["circle"]
    }
    return [by_number[n] for n in numbers if n in by_number and by_number[n]["free"]]


def first_free_group(event, targets):
    for target in targets:
        wanted = wanted_free_seats(event, target)
        if wanted:
            return target, wanted
    return None, []


def notify(text, dry_run, alert=False):
    print("DRY_RUN, message not sent" if dry_run else "Sending a message")
    if dry_run:
        return
    try:
        send_message(text, alert)
    except Exception as error:
        if alert:
            raise
        print("Message could not be delivered, forwarding it to the alert chat")
        send_message(f"ლინკი ვერ გაიგზავნა ({type(error).__name__}):\n{text}", alert=True)
        raise


def report_health(state, problem, dry_run):
    failures_before = state.get("failures", 0)
    state["failures"] = failures_before + 1 if problem else 0
    if problem and state["failures"] == ALERT_AFTER_FAILURES:
        text = f"ბოტი ვერ ამოწმებს საიტს ({ALERT_AFTER_FAILURES} ცდა ზედიზედ).\n{problem[:300]}"
    elif not problem and failures_before >= ALERT_AFTER_FAILURES:
        text = "ბოტი ისევ მუშაობს."
    else:
        return
    try:
        notify(text, dry_run, alert=True)
    except Exception as error:
        print("Could not send the health alert:", type(error).__name__)


def starts_too_soon(event, now):
    start = datetime.fromisoformat(event["date"]).replace(tzinfo=TBILISI)
    return start - now < timedelta(hours=MIN_HOURS_BEFORE_START)


def check_seats(browser, show, state, targets, performers, messages, dry_run, now):
    def decide(event, seats):
        label = f"{show['id']} {event['date']}"
        if starts_too_soon(event, now):
            print(f"{label}: starts within {MIN_HOURS_BEFORE_START} hours or already started, skipping")
            return NEXT_DATE
        if performers and not mentions_performer(event.get("description"), performers):
            print(f"{label}: performer not listed for this date")
            return NEXT_DATE
        target, wanted = first_free_group({"seats": seats}, targets)
        if not wanted:
            print(f"{label}: no wanted seats free")
            return NEXT_DATE
        print(f"{label}: {len(wanted)} wanted seats free")
        if dry_run:
            print("DRY_RUN: seats not held")
            return STOP
        return wanted

    result, show_data = scan_and_hold(browser, show["url"], decide, SEATS_TO_HOLD)
    if performers and show_data:
        check_unclear_performer(show, show_data, performers, state, dry_run)
    if not result:
        return
    state["held"][show["id"]] = {"event_id": result["event_id"], "at": now.isoformat()}
    until = datetime.now(TBILISI) + timedelta(minutes=HOLD_MINUTES)
    text = messages["seats"].format(name=show["title"], link=result["url"], until=f"{until:%H:%M}")
    notify(text, dry_run)


def check_unclear_performer(show, show_data, performers, state, dry_run):
    in_dates = any(mentions_performer(e.get("description"), performers) for e in show_data.get("events", []))
    in_show = mentions_performer(show_data.get("description"), performers)
    unclear = state.setdefault("performer_unclear", [])
    if in_show and not in_dates and show["id"] not in unclear:
        unclear.append(show["id"])
        notify(
            f"შემსრულებელი მოიძებნა წარმოდგენის აღწერაში, მაგრამ არა კონკრეტულ თარიღებთან. ბოტი ამ წარმოდგენაზე ადგილს არ დაჯავშნის, შეამოწმე ხელით:\n{show['url']}",
            dry_run,
            alert=True,
        )


def run(state, watch_url, targets, performers, messages, dry_run, now, first_run):
    errors = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            shows = scrape_shows(browser, watch_url)
            print(f"Found {len(shows)} shows on the watched page")
            if not shows:
                return "No shows found on the watched page, the page layout may have changed"

            new_shows = [s for s in shows if s["id"] not in state["shows"]]
            if new_shows and not first_run:
                for s in new_shows:
                    notify(messages["new_show"].format(name=s["title"], link=s["url"]), dry_run)
            state["shows"] = sorted(set(state["shows"]) | {s["id"] for s in new_shows})

            for show in shows:
                if show["id"] in state["held"]:
                    print(f"{show['id']}: a seat link was already sent for this show, skipping")
                    continue
                if not show["id"].startswith("show:"):
                    continue
                try:
                    check_seats(browser, show, state, targets, performers, messages, dry_run, now)
                except Exception as error:
                    print(f"{show['id']}: seat check failed: {type(error).__name__}")
                    errors.append(f"{show['id']} {type(error).__name__}: {str(error)[:200]}")
        finally:
            browser.close()
    if errors:
        return f"Seat check failed for {errors}"
    return None


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    load_env()
    dry_run = os.environ.get("DRY_RUN") == "1"
    watch_url = setting("WATCH_URL")
    targets = parse_targets(setting("TARGET_SEATS"))
    performers = parse_performers(os.environ.get("PERFORMER", ""))
    messages = {
        "seats": setting("TELEGRAM_MESSAGE"),
        "new_show": os.environ.get("TELEGRAM_NEW_SHOW_MESSAGE") or setting("TELEGRAM_MESSAGE"),
    }
    check_templates(messages)
    now = datetime.now(timezone.utc)
    state = load_state()
    first_run = state is None
    state = state or {"shows": [], "held": {}}
    last_beat = state.get("heartbeat")
    if not last_beat or now.date() - datetime.fromisoformat(last_beat).date() >= timedelta(days=7):
        state["heartbeat"] = now.date().isoformat()

    problem = None
    try:
        problem = run(state, watch_url, targets, performers, messages, dry_run, now, first_run)
    except Exception as error:
        problem = f"{type(error).__name__}: {str(error)[:300]}"
    finally:
        report_health(state, problem, dry_run)
        if not dry_run:
            save_state(state)
    if problem:
        print("Run failed, details go to the alert chat after 3 failures in a row")
        sys.exit(1)


if __name__ == "__main__":
    main()
