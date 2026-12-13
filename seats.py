import json
import sys

from api import seat_map, show_details
from telegram import load_env

FREE_STATUS = 0


def map_seats(event, seat_map):
    prices = {str(t["id"]): t["price"]["amount"] for t in event.get("ticketTypes", [])}
    seats = []
    for s in seat_map["seats"]:
        ticket_type = str(s.get("ticketTypeIds", "")).split(",")[0]
        seats.append({
            "section": s["seatName"],
            "row": str(s["rowNumber"]),
            "seat": str(s["seatNumber"]),
            "free": s["status"] == FREE_STATUS and s["quantityAvailable"] > 0,
            "price": prices.get(ticket_type),
            "seat_id": s["seatId"],
            "ticket_type": int(ticket_type) if ticket_type.isdigit() else None,
        })
    return seats


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    load_env()
    number = sys.argv[1].rstrip("/").split("/")[-1]
    results = []
    for event in sorted(show_details(number).get("events", []), key=lambda e: e.get("date", "")):
        seats = map_seats(event, seat_map(event["mapId"]))
        print(event["date"], f"free {sum(s['free'] for s in seats)} / {len(seats)}")
        results.append({"event_id": event["id"], "date": event["date"], "seats": seats})
    if len(sys.argv) > 2:
        with open(sys.argv[2], "w", encoding="utf-8") as f:
            json.dump(results, f, ensure_ascii=False)


if __name__ == "__main__":
    main()
