"""SortMyScene daily job: list EVERY upcoming event (all cities, all categories, no date cap), measure the booking fee of the events not
yet final in sortmyscene/sortmyscene_master.csv by calling the site's own order API (POST /payment/generate-order - the same call the
Proceed button makes; it creates an unpaid order and never pays), append the rows below with scrape_date.

Env: SORTMYSCENE_AUTH  JSON {token, contact, code, name, email, owner, owner_name, owner_email} (tools/export_sortmyscene_login.py)
     SMS_HOURS         hours the job may keep starting new events (default 5);  SMS_LIMIT  test: only N events
Free tickets are never sent to the order API (a free order can complete the booking); they are recorded as 'not measured'."""
import json
import os
import random
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "sortmyscene"))
sys.path.insert(0, os.path.join(ROOT, "daily"))
import master  # noqa: E402
import sortmyscene_events as sm  # noqa: E402
import sortmyscene_fees as sf  # noqa: E402

MASTER = os.path.join(ROOT, "sortmyscene", "sortmyscene_master.csv")
COLS = ["scrape_date", "event_id", "event_name", "city", "venue", "tags", "event_start", "event_end", "event_url", "image_url", "price_label", "fee_status",
        "ticket_name", "ticket_type", "quantity", "ticket_price_each", "ticket_total", "booking_fee", "booking_fee_base", "booking_fee_gst",
        "discount", "total_payable", "pay_at_venue", "fee_pct_of_ticket", "fee_setting_pct", "ticket_note", "fee_flag", "order_id", "captured_at"]
FINAL = ("measured", "not measured (free ticket)", "not measured (pay at venue / offline payment)", "not measured (no tickets on SortMyScene)")
is_done = lambda r: r.get("fee_status") in FINAL
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"


class SessionExpired(Exception):
    pass


def order_call(auth, ev, t):
    """POST generate-order for 1 ticket -> parsed json. Never called for a free ticket."""
    if t["price"] <= 0:
        raise ValueError("free ticket must never be ordered")
    raw = next(x for x in ev["_tickets"] if x.get("_id") == t["id"])
    info = raw.get("ticket_timing") or ""
    body = {"selectedTickets": [{"name": f"{raw.get('ticket_name')} - {info}", "qty": 1, "price": t["price"], "ticketType": raw.get("ticketType"),
                                 "maxGuest": raw.get("userPerTable"), "cover": raw.get("cover_amount") or 0, "_id": raw["_id"], "ogName": raw.get("ticket_name"),
                                 "ogInfo": info, "ogHideCover": bool(raw.get("hideCover")), "ticketAdvance": raw.get("ticketAdvance") or 0, "seats": []}],
            "contact": auth["contact"], "code": auth["code"], "name": auth["name"], "email": auth["email"], "eventID": ev["_id"],
            "whatsappSend": False, "date": datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "owner_name": auth["owner_name"], "owner_email": auth["owner_email"], "purchaseChannel": "WEBSITE", "repCode": "", "owner": auth["owner"]}
    req = urllib.request.Request(sm.BASE + "/payment/generate-order", data=json.dumps(body).encode(), method="POST",
                                 headers={"User-Agent": UA, "Accept": "application/json, text/plain, */*", "Content-Type": "application/json;charset=UTF-8",
                                          "Authorization": auth["token"], "Origin": sm.BASE, "Referer": f"{sm.BASE}/event/{ev.get('event_url')}/tickets"})
    for k in range(4):
        try:
            return json.loads(urllib.request.urlopen(req, timeout=45).read().decode("utf-8", "replace")), ""
        except urllib.error.HTTPError as e:
            txt = e.read().decode("utf-8", "replace")[:150]
            low = txt.lower()
            if "cloudflare" not in low and "just a moment" not in low and (
                    e.code == 401 or (e.code == 403 and any(w in low for w in ("token", "unauthor", "login", "log in", "expired", "jwt", "session")))):
                raise SessionExpired(f"HTTP {e.code} {txt}")
            if e.code in (400, 403, 404, 422) and "message" in low:          # this event's own refusal (e.g. add-on-only ticket), not a login problem
                return None, f"refused:{txt[:90]}"
            time.sleep(10 * (k + 1))
            last = f"http_{e.code}:{txt}"
        except Exception as e:
            time.sleep(5 * (k + 1))
            last = str(e)[:100]
    return None, last


def base_row(e, status):
    return {"event_id": e["_id"], "event_name": e.get("event_name"), "city": e.get("location"), "venue": e.get("club"),
            "tags": " | ".join(sm.tags_of(e)), "event_start": (sm.ms_to_dt(e.get("rawStartTime")) or "") and sm.ms_to_dt(e.get("rawStartTime")).isoformat(timespec="minutes"),
            "event_end": (sm.ms_to_dt(e.get("rawEndTime")) or "") and sm.ms_to_dt(e.get("rawEndTime")).isoformat(timespec="minutes"),
            "event_url": f"{sm.BASE}/event/{e.get('event_url')}", "image_url": e.get("event_img") or "", "price_label": e.get("priceLabel"), "fee_status": status}


def measure(auth, e):
    """-> list of master rows for one event (placeholders when nothing can be measured)."""
    raw = sm.get_json("/events/tickets?name=" + e["event_url"])
    d = raw.get("event") or {}
    if not d:
        return [base_row(e, "not measured (no tickets on SortMyScene)" if raw.get("redirect") else "not measured (no ticket data)")]
    if d.get("eventSoldOut"):
        return [base_row(e, "not measured (sold out)")]
    if d.get("inviteOnly") or str(d.get("purchaseMode", "open")).lower() != "open":
        return [base_row(e, "not measured (not open for purchase)")]
    if str(d.get("paymentMode", "Online")).lower() != "online":
        return [base_row(e, "not measured (pay at venue / offline payment)")]
    try:
        fee_pct = round(100 * float(sm.post_json("/events/eventId-v2", {"name": e["event_url"], "draft": None}).get("fees")), 2)
    except Exception:
        fee_pct = ""
    paid, free = sf.bookable_tickets(d)
    ev = {**e, "_tickets": d.get("tickets") or []}
    rows = []
    if free and (not paid or min(f["price"] for f in free) <= min(p["price"] for p in paid)):
        rows.append({**base_row(e, "not measured (free ticket)"), "ticket_name": free[0]["name"], "ticket_type": free[0]["type"], "quantity": 1,
                     "ticket_price_each": 0, "fee_setting_pct": fee_pct})
    if not paid and not free:
        return [base_row(e, "not measured (no bookable ticket)")]
    for t in sf.pick_tiers(paid):
        time.sleep(random.uniform(1.5, 3.0))                      # gentle: one order call every couple of seconds
        j, why = order_call(auth, ev, t)
        parsed, why2 = sf.parse_order(json.dumps(j), t, 1) if j is not None else (None, why)
        if parsed is None:
            rows.append({**base_row(e, f"not measured ({why2})"), "ticket_name": t["name"], "ticket_type": t["type"], "ticket_price_each": t["price"]})
            continue
        pct = round(100 * parsed["fee"] / parsed["sales"], 2) if parsed["sales"] else ""
        note = t["note"]
        if abs(parsed["sales"] - t["price"]) > 1:        # e.g. a Table / advance booking: the order (and the fee) is on the advance, not the listed price
            note = (note + f" | order is for {parsed['sales']:.0f} vs listed {t['price']:.0f} (table / advance booking: the fee is on the order amount)").strip(" |")
        rows.append({**base_row(e, "measured"), "ticket_name": t["name"], "ticket_type": t["type"], "quantity": 1, "ticket_price_each": t["price"],
                     "ticket_total": parsed["sales"], "booking_fee": parsed["fee"], "booking_fee_base": parsed["base"], "booking_fee_gst": parsed["gst"],
                     "discount": parsed["discount"], "total_payable": parsed["amount"], "pay_at_venue": parsed["offline"], "fee_pct_of_ticket": pct,
                     "fee_setting_pct": fee_pct, "ticket_note": note, "order_id": parsed["order_id"],
                     "captured_at": datetime.now(timezone.utc).isoformat(timespec="seconds")})
    return rows


def main():
    t0 = time.time()
    auth = json.loads(os.environ["SORTMYSCENE_AUTH"])
    allev = sm.list_all_events()
    now = datetime.now(sm.IST)
    live = [e for e in allev.values() if not ((sm.ms_to_dt(e.get("rawEndTime")) or now) < now)]
    done = master.done_keys(master.read(MASTER), "event_id", is_done)
    todo = [e for e in live if e["_id"] not in done]
    if os.environ.get("SMS_LIMIT"):
        todo = todo[:int(os.environ["SMS_LIMIT"])]
    print(f"\nSortMyScene today: {len(live)} upcoming events | already final in master: {len(live) - len([e for e in live if e['_id'] not in done])} | to measure: {len(todo)}", flush=True)
    deadline = t0 + float(os.environ.get("SMS_HOURS", "2")) * 3600
    batch = []

    def work(e):
        try:
            return measure(auth, e)
        except SessionExpired:
            raise
        except Exception as ex:
            return [base_row(e, f"not measured (error: {type(ex).__name__})")]
    last = 0
    try:
        for i, e, rows in master.parallel(todo, work, int(os.environ.get("WORKERS", "4")), deadline):
            last = i
            batch += rows
            print(f"[{i}/{len(todo)}] {e.get('location')} / {e.get('event_name')[:50]} -> " + ", ".join(
                (f"fee {r['booking_fee']} ({r['fee_pct_of_ticket']}%)" if r["fee_status"] == "measured" else r["fee_status"]) for r in rows), flush=True)
            if i % 20 < 4 and len(batch) >= 20:                      # save as we go: a crash loses at most ~25 events
                master.merge(MASTER, COLS, batch, "event_id", is_done)
                batch = []
    except SessionExpired as ex:
        print(f"!! SortMyScene login rejected ({ex}). Log in again and refresh the SORTMYSCENE_AUTH secret.")
        if batch:
            master.merge(MASTER, COLS, batch, "event_id", is_done)
        sys.exit(3)
    if last < len(todo):
        print(f"-- deadline reached: {len(todo) - last} event(s) left for tomorrow --")
    add, n_new, n_retry, n_skip = master.merge(MASTER, COLS, batch, "event_id", is_done)
    k = master.backfill_column(MASTER, COLS, "event_id", "image_url", {i: e.get("event_img") for i, e in allev.items()})
    print(f"flyer image added to {k} existing rows")

    def page_img(url):
        try:
            time.sleep(random.uniform(0.5, 1.0))
            h = urllib.request.urlopen(urllib.request.Request(url, headers=sm.HEADERS), timeout=30).read().decode("utf-8", "replace")
            img = master.og_image(h)
            return img if "sortmyscene.com" in img else ""
        except Exception:
            return ""
    master.backfill_by_fetch(MASTER, COLS, "event_id", "event_url", "image_url", page_img, 600, 2, "SortMyScene")
    print(f"zero-fee rows flagged: {master.flag_zero_fee(MASTER, COLS, 'booking_fee', 'ticket_price_each')}")
    rows = master.read(MASTER)
    print(f"master updated | master now {len(rows)} rows, {len({r['event_id'] for r in rows})} events, "
          f"{len({r['event_id'] for r in rows if is_done(r)})} final | took {int(time.time() - t0)}s")


if __name__ == "__main__":
    main()
