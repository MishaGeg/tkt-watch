import json
import time
from datetime import datetime, timedelta
from pathlib import Path

from api import list_shows, seat_map, show_details
from seats import map_seats

LOG_FILE = Path(__file__).resolve().parent / "counts.json"
EVERY_RUN_FOR = timedelta(hours=1)
THEN_EVERY = timedelta(hours=1)
MAX_SECONDS = 60


def load_log(path):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def save_log(log, path):
    path.write_text(json.dumps(log, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")


def is_due(entry, now):
    if not entry["checked"] or now - datetime.fromisoformat(entry["since"]) < EVERY_RUN_FOR:
        return True
    return now - datetime.fromisoformat(entry["checked"]) >= THEN_EVERY


def count_seats(seats, targets):
    wanted = {(section, row, number) for section, row, numbers in targets for number in numbers}
    free = [s for s in seats if s["free"]]
    return {
        "total": len(seats),
        "taken": len(seats) - len(free),
        "wanted_free": sum((s["section"], s["row"], s["seat"]) in wanted for s in free),
    }


def add_counts(history, counts, stamp):
    if not history or {k: v for k, v in history[-1].items() if k != "time"} != counts:
        history.append({"time": stamp, **counts})


def update_log(log, targets, now, timezone_local):
    deadline = time.monotonic() + MAX_SECONDS
    stamp = now.isoformat(timespec="seconds")
    for show in list_shows():
        entry = log.setdefault(show["id"], {"since": stamp, "checked": None, "dates": {}})
        if not is_due(entry, now):
            continue
        for event in sorted(show_details(show["number"]).get("events", []), key=lambda e: e["date"]):
            if datetime.fromisoformat(event["date"]).replace(tzinfo=timezone_local) <= now:
                continue
            if time.monotonic() > deadline:
                print("Counts: out of time, continuing on the next run")
                return
            counts = count_seats(map_seats(event, seat_map(event["mapId"])), targets)
            add_counts(entry["dates"].setdefault(event["date"], []), counts, stamp)
        entry["checked"] = stamp
        print(f"Counts: {show['id']} checked")


def record_counts(targets, now, timezone_local, path=LOG_FILE):
    log = load_log(path)
    try:
        update_log(log, targets, now, timezone_local)
    finally:
        save_log(log, path)
