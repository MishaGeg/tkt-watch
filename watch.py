import html
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from api import KeyRejected, api_key, checkout_link, choose_seat, find_key, list_shows, seat_map, show_details, use_key
from seats import map_seats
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
        if s["section"] == section and s["row"] == row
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


def sorted_events(show_data):
    return sorted(show_data.get("events", []), key=lambda e: e.get("date", ""))


def performer_dates(show_data, performers):
    return [e for e in sorted_events(show_data) if mentions_performer(e.get("description"), performers)]


def short_date(event):
    return f"{datetime.fromisoformat(event['date']):%d.%m %H:%M}"


def check_seats(show, state, targets, performers, messages, dry_run, now):
    show_data = show_details(show["number"])
    cast_unknown = bool(performers) and not performer_dates(show_data, performers)
    if performers:
        check_unclear_performer(show, show_data, performers, state, dry_run)
    if cast_unknown and show["id"] in state.setdefault("cast_unknown", []):
        print(f"{show['id']}: cast unknown, free seats were already reported, skipping")
        return
    free_dates = []
    for event in sorted_events(show_data):
        label = f"{show['id']} {event['date']}"
        if starts_too_soon(event, now):
            print(f"{label}: starts within {MIN_HOURS_BEFORE_START} hours or already started, skipping")
            continue
        if performers and not cast_unknown and not mentions_performer(event.get("description"), performers):
            print(f"{label}: performer not listed for this date")
            continue
        target, wanted = first_free_group({"seats": map_seats(event, seat_map(event["mapId"]))}, targets)
        if not wanted:
            print(f"{label}: no wanted seats free")
            continue
        print(f"{label}: {len(wanted)} wanted seats free")
        if cast_unknown:
            free_dates.append(event)
            continue
        if dry_run:
            print("DRY_RUN: seats not held")
            return
        if hold_seats(show, event, wanted, state, messages, now):
            return
    if free_dates:
        report_cast_unknown(show, free_dates, state, dry_run)


def report_cast_unknown(show, free_dates, state, dry_run):
    print(f"{show['id']}: cast unknown, reporting free seats instead of holding")
    dates = ", ".join(short_date(e) for e in free_dates)
    text = (
        f"{show['title']}: სასურველი ადგილები თავისუფალია ({dates}). "
        "შემსრულებლების სია საიტზე არ არის გამოქვეყნებული, ამიტომ ბოტმა ადგილი არ დაჯავშნა. შეამოწმე ხელით:\n"
        f"{show['url']}"
    )
    notify(text, dry_run)
    notify(text, dry_run, alert=True)
    state["cast_unknown"].append(show["id"])


def hold_seats(show, event, wanted, state, messages, now):
    order_key = None
    held = 0
    for seat in wanted:
        if held >= SEATS_TO_HOLD:
            break
        try:
            answer = choose_seat(seat)
        except KeyRejected:
            raise
        except Exception as error:
            print(f"Hold request failed: {type(error).__name__}")
            continue
        if answer.get("success") and answer.get("orderKey"):
            order_key = answer["orderKey"]
            held += 1
    if not order_key:
        print("Hold failed: the seats were taken before the bot could hold them, trying the next date")
        return False
    state["held"][show["id"]] = {"event_id": event["id"], "at": now.isoformat()}
    until = datetime.now(TBILISI) + timedelta(minutes=HOLD_MINUTES)
    text = messages["seats"].format(name=show["title"], link=checkout_link(order_key), until=f"{until:%H:%M}")
    notify(text, False)
    return True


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


def performer_note(show, performers):
    try:
        found = performer_dates(show_details(show["number"]), performers)
    except Exception as error:
        print(f"{show['id']}: could not read the show details for the new show message: {type(error).__name__}")
        return "შემსრულებლის შემოწმება ვერ მოხერხდა"
    if found:
        return "შემსრულებელი მოიძებნა: " + ", ".join(short_date(e) for e in found)
    return "შემსრულებლების სია საიტზე არ არის გამოქვეყნებული"


def run(state, watch_url, targets, performers, messages, dry_run, now, first_run):
    errors = []
    shows = list_shows()
    print(f"Found {len(shows)} shows on the watched page")
    if not shows:
        return "The API listed no shows for the watched page, the category may be empty or the API changed"

    new_shows = [s for s in shows if s["id"] not in state["shows"]]
    if new_shows and not first_run:
        for s in new_shows:
            text = messages["new_show"].format(name=s["title"], link=s["url"])
            if performers:
                text += "\n\n" + performer_note(s, performers)
            notify(text, dry_run)
    state["shows"] = sorted(set(state["shows"]) | {s["id"] for s in new_shows})

    for show in shows:
        if show["id"] in state["held"]:
            print(f"{show['id']}: a seat link was already sent for this show, skipping")
            continue
        try:
            check_seats(show, state, targets, performers, messages, dry_run, now)
        except KeyRejected:
            raise
        except Exception as error:
            print(f"{show['id']}: seat check failed: {type(error).__name__}")
            errors.append(f"{show['id']} {type(error).__name__}: {str(error)[:200]}")
    if errors:
        return f"Seat check failed for {errors}"
    return None


def fetch_new_key():
    try:
        return find_key()
    except Exception as error:
        raise RuntimeError(
            f"The API key was rejected and the new one could not be fetched ({type(error).__name__}: {str(error)[:100]}). "
            "On the home PC run: python api.py"
        ) from None


def check_key_source():
    try:
        key = find_key()
    except Exception as error:
        print(f"Key check: the key source could not be read ({type(error).__name__}: {str(error)[:100]})")
        return
    print("Key check: the key source is readable, key " + ("unchanged" if key == api_key() else "CHANGED"))


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    load_env()
    dry_run = os.environ.get("DRY_RUN") == "1"
    watch_url = setting("WATCH_URL")
    setting("API_KEY")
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

    if state.get("api_key"):
        use_key(state["api_key"])

    problem = None
    try:
        try:
            problem = run(state, watch_url, targets, performers, messages, dry_run, now, first_run)
        except KeyRejected:
            print("The API key was rejected, fetching the current one")
            use_key(fetch_new_key())
            if not dry_run:
                state["api_key"] = api_key()
            problem = run(state, watch_url, targets, performers, messages, dry_run, now, first_run)
        if dry_run:
            check_key_source()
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
