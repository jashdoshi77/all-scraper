"""
thumpN: collect the "Booking Fees" (thumpN's convenience fee) for EVERY event, whatever its tags or
city. Never pays (never calls any payment step).

  thumpn_events.py   builds the event list (public data, read from inside the thumpN Chrome)
  this script        for each event: cheapest + priciest bookable PAID ticket (over all dates)
                       1. POST /api/cart/add       put 1 ticket in the cart
                       2. PATCH /api/cart/billing  the same call the checkout page makes once the
                                                   invoice details are saved: its answer holds the
                                                   whole payment summary (ticket, booking fee, GST, total)
                       3. POST /api/cart/clear     empty the cart again (it would otherwise hold the
                                                   ticket for 10 minutes)
                     The calls are made from inside the signed-in Chrome page, so they are the same
                     requests the site's own checkout sends (and the extension sees them).

FREE tickets are never put in a cart (a free order could complete without payment); they are listed in
the CSV with the fee marked "not measured".

Needs the thumpN Chrome on port 9227 (launch_thumpn_chrome.ps1), logged in to thumpN.
Then:  run_thumpn.ps1   (restarts the script by itself if it hangs or crashes)
Resumable: every event's progress is saved; done events and done tickets are skipped.
Results: thumpn_fees.csv (one row per event x ticket tier).
"""
import argparse
import csv
import json
import os
import random
import sys
import time
from collections import Counter
from datetime import datetime, timezone

from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout, Error as PWError

import thumpn_events as te

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = os.path.dirname(os.path.abspath(__file__))
STATUS_FILE = os.path.join(HERE, "thumpn_events_status.json")
ROWS_FILE = os.path.join(HERE, "thumpn_fees_rows.jsonl")
OUT_CSV = os.path.join(HERE, "thumpn_fees.csv")
COLUMNS = [
    "event_id", "event_name", "city", "state", "venue", "organiser", "tag", "tags", "event_type", "show_start",
    "ticket_name", "price_name", "quantity", "ticket_price_each", "ticket_subtotal", "ticket_tax",
    "booking_fee", "booking_fee_base", "booking_fee_gst", "fee_pct_of_ticket", "discount", "total_payable", "cart_id", "fee_note",
    "event_start", "event_end", "event_url", "captured_at",
]
HANG_SECONDS = 150
HANG_EXIT_CODE = 75
ATTEMPTS = 3
_beat = {"t": time.time(), "event": None}


def beat(event=None):
    _beat["t"] = time.time()
    if event is not None:
        _beat["event"] = event


PACE_SCALE = float(os.environ.get("THUMPN_PACE_SCALE", "1"))        # >1 = gentler (the daily cloud job uses 2)
DEADLINE = float(os.environ.get("THUMPN_DEADLINE_EPOCH", "0"))      # stop starting new events after this time (0 = never)


def pace(a=1.0, b=2.5):
    beat()
    time.sleep(random.uniform(a, b) * PACE_SCALE)
    beat()


class SessionExpired(Exception):
    pass


class BrowserGone(Exception):
    pass


# --------------------------------------------------------------------------
# State files
# --------------------------------------------------------------------------
def load_status():
    if os.path.exists(STATUS_FILE):
        try:
            with open(STATUS_FILE, encoding="utf-8") as f:
                return json.load(f)
        except json.JSONDecodeError:
            pass
    return {}


def save_status(status):
    tmp = STATUS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(status, f, indent=1, ensure_ascii=False)
    for _ in range(20):        # Windows refuses the swap while another program has the file open
        try:
            os.replace(tmp, STATUS_FILE)
            return
        except PermissionError:
            time.sleep(0.5)
    os.replace(tmp, STATUS_FILE)


def append_row(row):
    with open(ROWS_FILE, "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def tier_key(row):
    return (row["event_id"], row["show_start"], row["ticket_name"], row["price_name"])


def write_csv():
    rows = {}
    if os.path.exists(ROWS_FILE):
        with open(ROWS_FILE, encoding="utf-8") as f:
            for line in f:
                try:
                    r = json.loads(line)
                    rows[tier_key(r)] = r            # one row per event x date x ticket; latest wins
                except (json.JSONDecodeError, KeyError):
                    pass
    ordered = sorted(rows.values(), key=lambda r: (r.get("city") or "", r.get("event_start") or "9", r.get("event_name") or "",
                                                  r.get("ticket_price_each") or 0))
    with open(OUT_CSV, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS, extrasaction="ignore")
        w.writeheader()
        w.writerows(ordered)
    return len(ordered)


def _watchdog():
    """Playwright's evaluate/click have no timeout: a frozen tab can block forever. No progress for
    HANG_SECONDS -> note the event (two hangs = give up on it) and exit, so the supervisor restarts."""
    import threading

    def run():
        while True:
            time.sleep(5)
            if time.time() - _beat["t"] > HANG_SECONDS:
                eid = _beat["event"]
                try:
                    st = load_status()
                    if eid:
                        e = st.setdefault(str(eid), {})
                        e["hangs"] = e.get("hangs", 0) + 1
                        e["status"] = "error_hung" if e["hangs"] >= 2 else "error"
                        save_status(st)
                except Exception:
                    pass
                print(f"\n!! No progress for {HANG_SECONDS}s on event {eid} - restarting the script.", flush=True)
                os._exit(HANG_EXIT_CODE)
    threading.Thread(target=run, daemon=True).start()


# --------------------------------------------------------------------------
# thumpN API from inside the page
# --------------------------------------------------------------------------
_CALL_JS = """async ([m, u, b]) => {
    try {
        const r = await fetch(u, {method: m, headers: {'Content-Type': 'application/json', 'Accept': 'application/json'}, body: b ? JSON.stringify(b) : undefined});
        return {s: r.status, t: await r.text()};
    } catch (e) { return {s: 0, t: String(e)}; }
}"""


class Api:
    def __init__(self, ctx):
        self.ctx = ctx
        self.pg = te.open_page(ctx)

    def reopen(self):
        self.pg = te.open_page(self.ctx)         # reuses the same tab (a new tab/window would pull Chrome to the front)

    def call(self, method, path, body=None, tries=4):
        """-> (status, parsed json or text). Retries Cloudflare / transient failures; a 401 means signed out."""
        last = (0, "")
        for k in range(tries):
            beat()
            r = self.pg.evaluate(_CALL_JS, [method, path, body])
            s, t = r["s"], r["t"]
            try:
                parsed = json.loads(t)
            except Exception:
                parsed = t
            last = (s, parsed)
            if s in (200, 201, 204, 400, 404, 409, 410, 422):
                return last
            if s == 401:
                raise SessionExpired("thumpN answered 401 (signed out)")
            if s in (403, 0) and k >= 1:
                self.reopen()                       # Cloudflare asked for a fresh check
            time.sleep(3 * (k + 1))
        return last


# --------------------------------------------------------------------------
# Tickets of one event
# --------------------------------------------------------------------------
def bookable(inv):
    """Every (date, ticket, price) that can be bought right now, with the ids the cart needs."""
    out = []
    now = datetime.now(timezone.utc)
    for sh in inv.get("shows") or []:
        end = te.dt(sh.get("end_time"))
        if end and end.astimezone(timezone.utc) < now:
            continue                       # a date that has already happened is still listed but can't be bought
        for it in sh.get("inventories") or []:
            if it.get("status") != "available":
                continue
            for pr in it.get("prices") or []:
                if pr.get("status") != "active" or (pr.get("available_count") or 0) <= 0:
                    continue
                amt = (pr.get("cost") or {}).get("amount")
                if amt is None:
                    continue
                out.append({"show_uuid": sh.get("id"), "show_start": sh.get("start_time"), "show_name": sh.get("name") or "",
                            "inventory_uuid": it.get("id"), "ticket_name": (it.get("name") or "").strip(),
                            "price_uuid": pr.get("id"), "price_name": (pr.get("name") or "").strip(),
                            "price": float(amt), "available": pr.get("available_count"), "is_season": bool(it.get("is_season"))})
    return out


def pick_tiers(tickets):
    paid = sorted([t for t in tickets if t["price"] > 0], key=lambda t: (t["price"], t["show_start"] or "", t["ticket_name"]))
    if not paid:
        return []
    if paid[0]["price"] == paid[-1]["price"]:
        return [paid[0]]
    return [paid[0], paid[-1]]


def parse_billing(resp, ticket):
    """The billing answer -> fee fields, or (None, reason)."""
    # the billing answer wraps the cart in {"data": ...}; the cart/add answer IS the cart
    d = resp.get("data") if isinstance(resp, dict) and "data" in resp else resp
    if isinstance(resp, dict) and "success" in resp and not resp.get("success"):
        return None, "billing_rejected:" + str(resp)[:90]
    if not isinstance(d, dict):
        return None, "billing_rejected:" + str(resp)[:90]
    pb = d.get("price_breakdown") or {}
    cf = pb.get("convenience_fee_breakdown") or {}
    items = d.get("items") or []
    if not items or "convenience_fee_inclusive" not in cf:
        return None, "no_fee_in_answer"
    amt = lambda o: float((o if isinstance(o, (int, float)) else (o or {}).get("amount")) or 0)
    sub = amt(pb.get("cost_total"))
    it0 = items[0]
    return {"subtotal": sub, "tax": amt(pb.get("tax_total")), "fee_base": amt(cf.get("convenience_fee")),
            "fee_gst": amt(cf.get("total_gst_on_convenience_fee")), "fee": amt(cf.get("convenience_fee_inclusive")),
            "total": amt(pb.get("order_total")) or amt(d.get("total_amount")), "cart_id": d.get("cart_id") or d.get("id"),
            "inv_name": ((it0.get("metadata") or {}).get("inventory_name") or it0.get("inventory_name") or "").strip()}, ""


def book_one(api, ev, t, billing):
    """One ticket -> (row, "") or (None, reason). The cart is always emptied afterwards."""
    if t["price"] <= 0:
        return None, "free_ticket_not_submitted"                  # second guard: never cart a free ticket
    body = {"event_id": ev["uuid"], "inventory_items": [{"inventory_id": t["inventory_uuid"], "show_id": t["show_uuid"],
                                                          "price_id": t["price_uuid"], "count": 1}], "device_type": "web"}
    try:
        s, r = api.call("POST", "/api/cart/add", body)
        if s != 200 or not isinstance(r, dict) or not r.get("items"):
            return None, f"cart_add_{s}:" + str(r)[:90]
        added = r
        s, r = api.call("PATCH", "/api/cart/billing", billing)
        via_cart = ""
        if s == 422 and "pan_required" in str(r):
            # very expensive tickets need a PAN before checkout can go on; the cart itself already holds
            # the full fee breakdown (the same numbers), so the fee is read from there. No PAN is entered.
            r, via_cart = added, "fee read from the cart: checkout asks for a PAN at this price"
        elif s != 200:
            return None, f"billing_{s}:" + str(r)[:90]
        parsed, why = parse_billing(r, t)
        if parsed is None:
            return None, why
    finally:
        try:
            api.call("POST", "/api/cart/clear", tries=2)          # release the ticket
        except SessionExpired:
            raise
        except Exception:
            pass
    note = ""
    # a listed price can include the ticket's own GST: the cart then shows base + tax; together they equal the listed price
    gross = parsed["subtotal"] + parsed["tax"]
    if abs(gross - t["price"]) > 1:
        return None, f"wrong_ticket_priced (order {parsed['subtotal']} + tax {parsed['tax']} vs listed {t['price']})"
    if parsed["tax"]:
        note = f"listed price includes {parsed['tax']:.2f} GST on the ticket"
    if via_cart:
        note = (note + " | " + via_cart).strip(" |")
    if parsed["inv_name"] and parsed["inv_name"].lower() != t["ticket_name"].lower():
        note = (note + f" | cart names it {parsed['inv_name']!r}").strip(" |")
    pct = round(100 * parsed["fee"] / gross, 2) if gross else None
    discount = max(0.0, round(gross + parsed["fee"] - parsed["total"], 2))    # an offer thumpN applies automatically
    return {
        "event_id": ev["event_id"], "event_name": ev["name"], "city": ev["city"], "state": ev["state"], "venue": ev["venue"],
        "organiser": ev["organiser"], "tag": ev["tag"], "tags": ev["tags"], "event_type": ev["event_type"],
        "show_start": t["show_start"], "ticket_name": t["ticket_name"], "price_name": t["price_name"], "quantity": 1,
        "ticket_price_each": t["price"], "ticket_subtotal": parsed["subtotal"], "ticket_tax": parsed["tax"],
        "booking_fee": parsed["fee"], "booking_fee_base": parsed["fee_base"], "booking_fee_gst": parsed["fee_gst"],
        "fee_pct_of_ticket": pct, "discount": discount, "total_payable": parsed["total"], "cart_id": parsed["cart_id"], "fee_note": note,
        "event_start": ev["start"], "event_end": ev["end"], "event_url": ev["url"],
        "captured_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }, ""


# --------------------------------------------------------------------------
# One event
# --------------------------------------------------------------------------
def process_event(api, ev, st, billing_for):
    entry = st.setdefault(ev["event_id"], {"status": "in_progress", "tickets": {}})
    entry.setdefault("tickets", {})
    entry["name"], entry["city"] = ev["name"], ev["city"]
    s, det = api.call("GET", f"/api/events/{ev['event_id']}")
    if s != 200 or not isinstance(det, dict):
        entry["status"] = "error"
        print(f"  event details unavailable ({s})")
        return
    event = det.get("event") or {}
    ev["uuid"] = event.get("id")
    if event.get("status") not in (None, "live"):
        entry["status"] = "skipped_not_live"
        print(f"  event is not live ({event.get('status')}) - skipping")
        return
    s, inv = api.call("GET", f"/api/events/{ev['event_id']}/inventories")
    if s != 200 or not isinstance(inv, dict):
        entry["status"] = "error"
        print(f"  tickets unavailable ({s}: {str(inv)[:80]})")
        return
    if inv.get("has_access") is False:
        entry["status"] = "skipped_no_access"
        print("  needs an access code / invite - skipping")
        return
    tickets = bookable(inv)
    paid = [t for t in tickets if t["price"] > 0]
    free = [t for t in tickets if t["price"] <= 0]
    if not tickets:
        entry["status"] = "skipped_sold_out"
        print("  nothing bookable right now (sold out / not on sale) - skipping")
        return
    # SAFETY: free tickets are never put in a cart; list one so the event is accounted for
    if free and (not paid or min(f["price"] for f in free) <= min(p["price"] for p in paid)):
        ft = sorted(free, key=lambda t: (t["show_start"] or "", t["ticket_name"]))[0]
        fkey = f"{ft['show_start']}|{ft['ticket_name']}|{ft['price_name']}"
        if entry["tickets"].get(fkey) != "ok":
            append_row({
                "event_id": ev["event_id"], "event_name": ev["name"], "city": ev["city"], "state": ev["state"], "venue": ev["venue"],
                "organiser": ev["organiser"], "tag": ev["tag"], "tags": ev["tags"], "event_type": ev["event_type"],
                "show_start": ft["show_start"], "ticket_name": ft["ticket_name"], "price_name": ft["price_name"], "quantity": 1,
                "ticket_price_each": 0.0, "ticket_subtotal": 0.0, "ticket_tax": "", "booking_fee": "", "booking_fee_base": "",
                "booking_fee_gst": "", "fee_pct_of_ticket": "", "total_payable": "", "cart_id": "",
                "fee_note": "FREE ticket - never put in a cart (it could complete without payment); fee not measured",
                "event_start": ev["start"], "event_end": ev["end"], "event_url": ev["url"],
                "captured_at": datetime.now(timezone.utc).isoformat(timespec="seconds")})
            entry["tickets"][fkey] = "ok"
    if not paid:
        entry["status"] = "done"
        print("  only free tickets")
        return
    unavailable = set()                    # tickets the cart refuses (this run only): the next cheapest / priciest is used instead
    tkey = lambda t: f"{t['show_start']}|{t['ticket_name']}|{t['price_name']}"
    chosen = pick_tiers(paid)
    print("  tickets:", sorted({(t["ticket_name"], t["price"]) for t in paid}, key=lambda x: x[1])[:6],
          "-> scraping", [(t["ticket_name"], t["price"], (t["show_start"] or "")[:10]) for t in chosen],
          f"| {len(free)} free (not carted)" if free else "")
    billing = billing_for(ev)
    all_ok = True
    rounds = 0
    while chosen and rounds < 12:
        rounds += 1
        swapped = False
        for t in chosen:
            key = tkey(t)
            if entry["tickets"].get(key) == "ok":
                continue
            row, reason = None, ""
            for attempt in range(1, ATTEMPTS + 1):
                try:
                    row, reason = book_one(api, ev, t, billing)
                except SessionExpired:
                    raise
                except PWTimeout:
                    row, reason = None, "timeout"
                except PWError as e:
                    if "closed" in str(e):
                        raise BrowserGone(str(e))
                    row, reason = None, "page_error:" + str(e)[:60]
                if row or reason.startswith(("cart_add_409", "cart_add_400", "cart_add_422", "wrong_ticket", "free_ticket")):
                    break
                print(f"  [{t['ticket_name']}] attempt {attempt} failed ({reason})")
                pace(2, 4)
            if row:
                append_row(row)
                entry["tickets"][key] = "ok"
                print(f"  [{t['ticket_name']} / {t['price_name'] or 'standard'}] ticket Rs{row['ticket_price_each']:.0f} + booking fee "
                      f"Rs{row['booking_fee']:.2f} ({row['fee_pct_of_ticket']}%) = Rs{row['total_payable']:.2f}")
            elif reason.startswith(("cart_add_409", "cart_add_400", "cart_add_422", "wrong_ticket")):
                # not buyable as is (past date, sold out, or it asks for personal details such as age / gender,
                # which are never invented): use the next cheapest / priciest ticket that can be carted
                unavailable.add(key)
                entry.setdefault("unavailable", {})[key] = reason[:80]
                print(f"  [{t['ticket_name']} {(t['show_start'] or '')[:10]}] cannot be bought ({reason[:70]}) - choosing the next one")
                swapped = True
                break
            else:
                entry["tickets"][key] = "fail:" + reason
                all_ok = False
            pace()
        if not swapped:
            break
        chosen = pick_tiers([x for x in paid if tkey(x) not in unavailable])
        all_ok = True
    if not chosen:
        entry["status"] = "skipped_sold_out"
        print("  no ticket of this event can be put in a cart - skipping")
    else:
        entry["status"] = "done" if all_ok else "partial"


# --------------------------------------------------------------------------
def coverage(scope, st):
    print("\n=== COVERAGE ===")
    c = Counter((st.get(e["event_id"], {}).get("status") or "NOT VISITED") for e in scope)
    print("  all events:", len(scope), "|", ", ".join(f"{k}: {v}" for k, v in sorted(c.items())))
    for city in ("Mumbai", "Bengaluru", "Hyderabad", "Delhi", "Goa"):
        evs = [e for e in scope if e["city"] == city]
        cc = Counter((st.get(e["event_id"], {}).get("status") or "NOT VISITED") for e in evs)
        print(f"  {city:10s} {len(evs):3d} | " + ", ".join(f"{k}: {v}" for k, v in sorted(cc.items())))
    left = [e for e in scope if st.get(e["event_id"], {}).get("status") not in ("done",)]
    if len(left) > 40:
        left = [e for e in left if st.get(e["event_id"], {}).get("status")]
    for e in left:
        s = st.get(e["event_id"], {})
        print(f"   - {e['city']}: {e['name']} [{s.get('status', 'NOT VISITED')}] {s.get('tickets', '')}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--refresh", action="store_true", help="rebuild the event list even if it is recent")
    ap.add_argument("--ids", default="", help="comma-separated event ids, e.g. evt-EWCTN3 (testing)")
    args = ap.parse_args()

    with sync_playwright() as p:
        try:
            browser = p.chromium.connect_over_cdp(te.CDP)
        except Exception as e:
            print(f"!! No thumpN Chrome is listening on {te.CDP} ({str(e)[:200]}). Run thumpn/launch_thumpn_chrome.sh "
                  f"(FOREGROUND=1 to log in), then rerun.")
            sys.exit(2)
        ctx = browser.contexts[0]
        keepalive = ctx.pages[0] if ctx.pages else ctx.new_page()      # never close the last tab (Chrome would quit)
        api = Api(ctx)
        beat()
        te.HOOK = beat
        _watchdog()

        # the event list (rebuilt when older than 6 hours)
        scope = None
        if os.path.exists(te.SCOPE_JSON) and not args.refresh:
            with open(te.SCOPE_JSON, encoding="utf-8") as f:
                j = json.load(f)
            if time.time() - j.get("ts", 0) < 6 * 3600:
                scope = j["scope"]
                print(f"Using the event list built {int((time.time() - j['ts']) / 60)} min ago ({len(scope)} events).")
        if scope is None:
            scope, _ = te.build_scope(api.pg)
            with open(te.SCOPE_JSON, "w", encoding="utf-8") as f:
                json.dump({"ts": time.time(), "scope": scope}, f, ensure_ascii=False)
            te.write_scope_csv(scope)
        if args.ids:
            want = {x.strip() for x in args.ids.split(",") if x.strip()}
            scope = [e for e in scope if e["event_id"] in want]

        # who is signed in + the invoice state ids
        s, who = api.call("GET", "/api/invoice")
        s2, me = api.call("GET", "/api/auth/session")
        if s != 200 or not isinstance(who, dict) or not (who.get("userHints") or {}).get("mobileNumber"):
            print("!! Not logged in to thumpN (no profile). Log in in the thumpN Chrome window, then rerun.")
            sys.exit(0)
        hints = who["userHints"]
        s, states = api.call("GET", "/api/states")
        smap = {}
        for x in (states if isinstance(states, list) else (states or {}).get("states") or (states or {}).get("items") or []):
            if isinstance(x, dict) and x.get("id") and x.get("name"):
                smap[x["name"].strip().lower()] = x["id"]
        default_state = (who.get("invoiceDetails") or {}).get("state") or next(iter(smap.values()), None)

        def billing_for(ev):
            sid = smap.get((ev.get("state") or "").strip().lower()) or default_state
            return {"billing_info": {"name": hints.get("name") or "thumpN", "email": hints.get("email"), "phone": hints.get("mobileNumber"), "state_id": sid},
                    "invoice_details": {"name": hints.get("name") or "thumpN", "mobileNumber": hints.get("mobileNumber"), "email": hints.get("email"), "state": sid}}

        status = load_status()
        todo = [e for e in scope if status.get(e["event_id"], {}).get("status") not in ("done", "error_hung")]
        if args.limit:
            todo = todo[:args.limit]
        print(f"{len(todo)} event(s) to process out of {len(scope)}\n")

        def run_list(items, label):
            consecutive = 0
            for i, ev in enumerate(items, 1):
                if DEADLINE and time.time() > DEADLINE:
                    print(f"\n-- deadline reached: {len(items) - i + 1} event(s) left unmeasured; tomorrow's run picks them up --")
                    return True
                print(f"[{label} {i}/{len(items)}] {ev['city']} / {ev['tag'] or 'no tag'} / {ev['name'][:60]} ({ev['event_id']})")
                beat(ev["event_id"])
                try:
                    for attempt in (1, 2):
                        try:
                            process_event(api, ev, status, billing_for)
                            break
                        except (SessionExpired, BrowserGone):
                            raise
                        except Exception as e:
                            if not browser.is_connected() or "has been closed" in str(e):
                                raise BrowserGone(str(e))
                            if attempt == 2:
                                raise
                            print(f"  retrying once after {e.__class__.__name__}: {str(e)[:80]}")
                            time.sleep(3)
                    consecutive = 0
                except SessionExpired as e:
                    print(f"\n!! Signed out of thumpN ({e}). Log in again in the thumpN Chrome, then rerun.")
                    save_status(status)
                    return False
                except BrowserGone as e:
                    if status.get(ev["event_id"], {}).get("status") == "in_progress":
                        status.pop(ev["event_id"], None)
                    print(f"\n!! The thumpN Chrome was closed or crashed ({str(e)[:80]}). Stopping so nothing is wrongly marked "
                          f"as failed. Start it again, log in, rerun.")
                    save_status(status)
                    return False
                except Exception as e:
                    consecutive += 1
                    status.setdefault(ev["event_id"], {})["status"] = "error"
                    print(f"  ERROR: {e.__class__.__name__}: {str(e)[:150]}")
                    if consecutive >= 6:
                        print("Too many errors in a row - stopping. Progress is saved; rerun to resume.")
                        save_status(status)
                        return False
                save_status(status)
                write_csv()
                pace(1.5, 3)
            return True

        ok = run_list(todo, "main")
        if ok:
            retry = [e for e in scope if status.get(e["event_id"], {}).get("status") in ("partial", "error", "skipped_sold_out") and e in todo]
            if retry and not args.limit:
                print(f"\n--- second pass over {len(retry)} event(s) that were partial / failed / not bookable ---")
                run_list(retry, "retry")
        try:
            api.call("POST", "/api/cart/clear", tries=1)       # leave no cart behind
        except Exception:
            pass
        # the tab is left open on purpose: closing the last tab leaves Chrome with no window to reattach to
    n = write_csv()
    coverage(scope, status)
    print(f"\nDone for now. CSV: {OUT_CSV} ({n} rows)")


if __name__ == "__main__":
    main()
