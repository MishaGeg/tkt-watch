import csv
import time
from datetime import datetime, timedelta
from pathlib import Path

from api import list_shows, seat_map, show_details
from seats import map_seats

LOG_FILE = Path(__file__).resolve().parent / "counts.csv"
FIELDS = ["time_utc", "show", "date", "total", "taken", "wanted_free"]
EVERY_RUN_FOR = timedelta(hours=1)
THEN_EVERY = timedelta(hours=1)
MAX_SECONDS = 60


def last_counts(path):
    if not path.exists():
        return {}
    with path.open(encoding="utf-8", newline="") as f:
        return {(r["show"], r["date"]): [r["total"], r["taken"], r["wanted_free"]] for r in csv.DictReader(f)}


def append_row(path, row):
    is_new = not path.exists()
    with path.open("a", encoding="utf-8", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        if is_new:
            writer.writerow(FIELDS)
        writer.writerow(row)


def is_due(entry, now):
    if not entry.get("at") or now - datetime.fromisoformat(entry["since"]) < EVERY_RUN_FOR:
        return True
    return now - datetime.fromisoformat(entry["at"]) >= THEN_EVERY


def count_seats(seats, targets):
    wanted = {(section, row, number) for section, row, numbers in targets for number in numbers}
    free = [s for s in seats if s["free"]]
    wanted_free = sum((s["section"], s["row"], s["seat"]) in wanted for s in free)
    return [str(len(seats)), str(len(seats) - len(free)), str(wanted_free)]


def record_counts(state, targets, now, timezone_local, path=LOG_FILE):
    deadline = time.monotonic() + MAX_SECONDS
    shows = list_shows()
    listed = {s["id"] for s in shows}
    entries = {k: v for k, v in state.get("seat_log", {}).items() if k in listed}
    state["seat_log"] = entries
    known = last_counts(path)
    for show in shows:
        entry = entries.setdefault(show["id"], {"since": now.isoformat(timespec="seconds"), "at": None})
        if not is_due(entry, now):
            continue
        for event in sorted(show_details(show["number"]).get("events", []), key=lambda e: e["date"]):
            if datetime.fromisoformat(event["date"]).replace(tzinfo=timezone_local) <= now:
                continue
            if time.monotonic() > deadline:
                print("Counts: out of time, continuing on the next run")
                return
            counts = count_seats(map_seats(event, seat_map(event["mapId"])), targets)
            if known.get((show["id"], event["date"])) != counts:
                append_row(path, [now.strftime("%Y-%m-%dT%H:%M:%SZ"), show["id"], event["date"], *counts])
        entry["at"] = now.isoformat(timespec="seconds")
        print(f"Counts: {show['id']} checked")
