"""
Swiggy Scenes: collect the convenience ("Booking") fee for events tagged
party-nightlife-music. Never pays.

For each event (from Swiggy's public sitemap, filtered to the music and
party-nightlife categories, and verified against the tag keyword on the page):
  event page -> "Book tickets" -> ticket selection -> clear any leftover
  selection -> add 1 of the cheapest ticket -> Proceed -> read the cart's bill
  -> go back, clear -> repeat for the priciest ticket.

Needs a signed-in Chrome with remote debugging on port 9223 (a separate
profile from the BookMyShow one). Start it, sign in once, then run this:
  chrome.exe --remote-debugging-port=9223 --enable-unsafe-extension-debugging --user-data-dir="...\\swiggy_profile" https://www.swiggy.com/scenes/...
The script also loads the extension/ extension (this folder) (the extension keeps its
own independent record of every fee, with a CSV export button in its popup).

  python swiggy_scenes_fees.py --limit 3        # try a few events
  python swiggy_scenes_fees.py                  # full run, resumable
Results: swiggy_scenes_fees.csv (one row per event x ticket tier).
"""
import argparse
import csv
import json
import os
import random
import re
import sys
import time
from datetime import datetime, timezone

from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout, Error as PWError

import swiggy_scenes_events as ev_lib

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = os.path.dirname(os.path.abspath(__file__))
CDP = "http://localhost:9223"
STATUS_FILE = os.path.join(HERE, "swiggy_events_status.json")
ROWS_FILE = os.path.join(HERE, "swiggy_fees_rows.jsonl")
OUT_CSV = os.path.join(HERE, "swiggy_scenes_fees.csv")
CITY_ORDER = ["delhi", "mumbai", "bangalore", "hyderabad", "goa",
              "gurgaon", "noida", "ghaziabad", "faridabad"]
CART_API = "payments.swiggy.com/api/v3/dineout/view/DINEOUT"
COLUMNS = [
    "event_id", "event_name", "category", "tag", "tags", "city", "venue", "area", "event_date", "event_time",
    "ticket_name", "quantity", "ticket_price_each", "ticket_total", "booking_fee",
    "gst_on_fee", "total_to_pay", "fee_pct_of_ticket", "captured_at", "event_url",
]


HANG_SECONDS = 150          # no progress for this long = a browser call is stuck
HANG_EXIT_CODE = 75         # the supervisor (run_swiggy.ps1) restarts on this code
_beat = {"t": time.time(), "event": None}


def beat(event=None):
    _beat["t"] = time.time()
    if event is not None:
        _beat["event"] = event


def _watchdog():
    """Playwright's evaluate/click have no timeout, so a frozen tab can block the
    script forever. If nothing has made progress for HANG_SECONDS, note the event
    (two hangs on the same event = give up on it) and exit so it is restarted."""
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


def pace(a=2.0, b=4.0):
    beat()
    time.sleep(random.uniform(a, b))
    beat()


def load_status():
    if os.path.exists(STATUS_FILE):
        try:
            return json.load(open(STATUS_FILE, encoding="utf-8"))
        except json.JSONDecodeError:
            pass
    return {}


def save_status(status):
    tmp = STATUS_FILE + ".tmp"
    json.dump(status, open(tmp, "w", encoding="utf-8"), indent=1)
    os.replace(tmp, STATUS_FILE)


def append_row(row):
    with open(ROWS_FILE, "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def write_csv():
    rows = {}
    if os.path.exists(ROWS_FILE):
        for line in open(ROWS_FILE, encoding="utf-8"):
            try:
                r = json.loads(line)
                rows[(r["event_id"], r["ticket_name"])] = r
            except (json.JSONDecodeError, KeyError):
                pass
    # Rows captured before the tags column existed: fill from the tag scan.
    if any(not r.get("tags") for r in rows.values()):
        scanned = ev_lib.load_cache()
        for r in rows.values():
            if not r.get("tags"):
                r["tags"] = (scanned.get(str(r["event_id"])) or {}).get("tags") or ""
    ordered = sorted(rows.values(), key=lambda r: (CITY_ORDER.index(r["city"]) if r["city"] in CITY_ORDER else 99,
                                                  r.get("event_name") or "", r.get("ticket_price_each") or 0))
    with open(OUT_CSV, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS, extrasaction="ignore")
        w.writeheader()
        w.writerows(ordered)
    return len(ordered)


# --------------------------------------------------------------------------
# Page helpers
# --------------------------------------------------------------------------
_READ_TICKETS_JS = """() => Array.from(document.querySelectorAll('[data-testid="ticket-card"]')).map((c, i) => {
    const q = (t) => { const e = c.querySelector(`[data-testid="${t}"]`); return e ? e.innerText.trim() : ''; };
    return {i, name: q('ticket-name'), price: q('ticket-discounted-price'), orig: q('ticket-original-price'),
            sold: /sold\\s*out/i.test(c.innerText), text: c.innerText.slice(0, 160).replace(/\\n/g, ' | ')};
})"""

_BUTTON_JS = """([i, kind]) => {
    // The +/- stepper is a sliding stack: two "Add" buttons (one clipped), the
    // visible one is the one level with the "-" button.
    const c = document.querySelectorAll('[data-testid="ticket-card"]')[i];
    if (!c) return null;
    c.scrollIntoView({block: 'center'});   // long ticket lists: a card below the fold can't be clicked
    const btns = Array.from(c.querySelectorAll('button'));
    const minus = btns.find(b => b.innerText.trim() === '\\u2212');
    if (!minus) return null;
    let target;
    if (kind === 'minus') target = minus;
    else {
        const my = minus.getBoundingClientRect().y;
        const adds = btns.filter(b => /^add$/i.test(b.innerText.trim()));
        adds.sort((a, b) => Math.abs(a.getBoundingClientRect().y - my) - Math.abs(b.getBoundingClientRect().y - my));
        target = adds[0];
    }
    if (!target) return null;
    const r = target.getBoundingClientRect();
    return {x: r.x + r.width / 2, y: r.y + r.height / 2};
}"""


def price_of(text):
    """Ticket price from the card text; "Free" counts as 0; None if unreadable."""
    t = (text or "").replace("₹", "")
    m = re.search(r"[\d,]+(?:\.\d+)?", t)
    if m:
        return float(m.group(0).replace(",", ""))
    return 0.0 if re.search(r"free", t, re.I) else None


def click_ticket_button(page, i, kind):
    beat()
    box = page.evaluate(_BUTTON_JS, [i, kind])
    if not box:
        return False
    page.mouse.click(box["x"], box["y"])
    page.wait_for_timeout(1200)
    beat()
    return True


def selection_bar_present(page):
    txt = page.evaluate("document.body.innerText")
    return bool(re.search(r"\b\d+ tickets?\b", txt)) and bool(re.search(r"\bProceed\b", txt))


def clear_selection(page):
    """Selections persist across page loads (cart is stored server-side), so
    always start from an empty cart or bills would stack."""
    for _pass in range(3):
        if not selection_bar_present(page):
            return True
        # A card with a selection shows a single "ADD" in its stepper; untouched
        # cards show two. Try the selected ones first so a long ticket list
        # (15+ tiers) doesn't mean dozens of pointless clicks.
        adds = page.evaluate("""Array.from(document.querySelectorAll('[data-testid="ticket-card"]'))
            .map(c => c.innerText.split('\\n').filter(l => l.trim().toUpperCase() === 'ADD').length)""")
        order = sorted(range(len(adds)), key=lambda i: (adds[i] != 1, i))
        for i in order:
            if not selection_bar_present(page):
                return True
            click_ticket_button(page, i, "minus")
    return not selection_bar_present(page)


def _ticket_cards(page):
    return page.evaluate("document.querySelectorAll('[data-testid=\"ticket-card\"]').length")


def open_ticket_selection(page):
    """Book tickets -> (optional "When are you visiting?" step: pick the first
    available date/time slot) -> ticket cards."""
    page.get_by_text(re.compile(r"^\s*book tickets\s*$", re.I)).first.click(timeout=10000)
    slot_clicked = False
    for _ in range(30):
        beat()
        try:
            if _ticket_cards(page) > 0:
                return True
            if not slot_clicked and ("venueSelection" in page.url or "When are you visiting" in page.evaluate("document.body.innerText")):
                slot = page.get_by_text(re.compile(r"^\s*\d{1,2}:\d{2}\s?(AM|PM)\s*$", re.I))
                if slot.count() > 0:
                    slot.first.click(timeout=8000)
                    slot_clicked = True
        except PWError as e:
            # the page is navigating under us ("Execution context was destroyed"): just look again
            if "closed" in str(e):
                raise
        page.wait_for_timeout(500)
    return False


def read_cart_row(page, cart, ev):
    """Parse the captured cart JSON into one row (no payment is made)."""
    body = cart.get("body")
    if not body:
        return None
    j = json.loads(body)["data"]
    pricing = j["bill"]["dineoutPricingInfo"]
    fee_line = next((c for c in j["bill"]["charges"] if c.get("type") == "convenienceFee"), {})
    item = j["items"][0] if j.get("items") else {}
    attrs = item.get("ticketAttributes", {})
    agg = j.get("aggregatedItemsInfo", {})
    qty = item.get("quantity") or 1
    total = pricing.get("totalBillExcludingExtras")
    # Free tickets have no booking-fee line at all: the fee really is Rs 0.
    fee = pricing.get("totalFee", fee_line.get("value", 0.0))
    return {
        "event_id": ev["event_id"], "event_name": ev.get("name"), "category": ev["category"],
        "tag": "party-nightlife-music", "tags": ev.get("tags"),
        "city": ev["city"], "venue": ev.get("venue"), "area": ev.get("area"),
        "event_date": agg.get("dateDisplayTitle") or item.get("bookingDate"),
        "event_time": agg.get("timeDisplayTitle") or item.get("bookingSlotTime"),
        "ticket_name": re.sub(r"\s*x\s*\d+\s*$", "", attrs.get("variantTitle") or item.get("savingsLine") or ""),
        "quantity": qty, "ticket_price_each": attrs.get("basePrice"),
        "ticket_total": total, "booking_fee": fee,
        "gst_on_fee": (fee_line.get("taxes") or {}).get("value"),
        "total_to_pay": pricing.get("billToPay"),
        "fee_pct_of_ticket": round(100 * fee / total, 2) if total and fee is not None else None,
        "captured_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "event_url": ev["url"],
    }


class SessionExpired(Exception):
    pass


class BrowserGone(Exception):
    pass


def _ext_id(path):
    """Chrome derives an unpacked extension's id from its folder path: sha256 of the
    UTF-16 path, first 32 hex digits mapped to a-p."""
    import hashlib
    h = hashlib.sha256(os.path.abspath(path).encode("utf-16-le")).hexdigest()[:32]
    return "".join(chr(ord("a") + int(c, 16)) for c in h)


EXT_DIR = os.path.join(HERE, "extension")
EXT_ID = _ext_id(EXT_DIR)


def ensure_extension(browser):
    """Chrome ignores --load-extension in the normal build, so the Swiggy Fee
    Logger extension is loaded through the debug connection each run (needs
    Chrome started with --enable-unsafe-extension-debugging). Loading it again
    is harmless and picks up any edits. The scraper still writes its own CSV
    if this fails; the extension is the second, independent record."""
    try:
        # Reloading an extension that is already running freezes pages that are
        # mid-load, so only load it if its popup page isn't reachable.
        probe = browser.contexts[0].new_page()
        try:
            probe.goto(f"chrome-extension://{EXT_ID}/popup.html", wait_until="load", timeout=4000)
            print(f"Swiggy Fee Logger extension already loaded (id {EXT_ID})")
            return
        except Exception:
            pass
        finally:
            probe.close()
        sess = browser.new_browser_cdp_session()
        res = sess.send("Extensions.loadUnpacked", {"path": EXT_DIR})
        print(f"Swiggy Fee Logger extension loaded (id {res.get('id')})")
        time.sleep(2)
    except Exception as e:
        print(f"(could not load the extension: {str(e)[:120]} - start Chrome with "
              f"--enable-unsafe-extension-debugging; continuing without it)")


# --------------------------------------------------------------------------
# One event
# --------------------------------------------------------------------------
def process_event(ctx, url, category, city, event_id, st):
    page = ctx.new_page()
    page.set_viewport_size({"width": 1100, "height": 1800})  # whole ticket list visible, no scrolling
    page.set_default_timeout(20000)
    page.bring_to_front()  # a hidden background tab may not render Swiggy's UI
    cart = {}

    def on_resp(r):
        if CART_API in r.url:
            try:
                cart["body"] = r.text()
            except Exception:
                pass

    page.on("response", on_resp)
    entry = st.setdefault(str(event_id), {"status": "in_progress", "tickets": {}})
    entry.setdefault("tickets", {})   # older entries (e.g. status "error") may lack it
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=45000)
        page.wait_for_timeout(3500)
        ev = ev_lib.parse_event_page(page.content(), url, category, city, event_id)
        entry["name"] = ev.get("name")
        if not ev.get("tag_match"):
            entry["status"] = "skipped_not_tagged"
            print("  not tagged party-nightlife-music - skipping")
            return
        cta = (ev.get("cta") or "").strip()
        if re.search(r"login", cta, re.I):
            raise SessionExpired(cta)
        if not re.search(r"book", cta, re.I):
            entry["status"] = "skipped_cta"
            entry["cta"] = cta
            print(f"  no booking button (shows {cta!r}) - skipping")
            return

        pace(1.5, 3)
        if not open_ticket_selection(page):
            entry["status"] = "skipped_no_ticket_cards"
            print("  ticket selection did not load - skipping")
            return
        page.wait_for_timeout(1500)
        if not clear_selection(page):
            entry["status"] = "error_cannot_clear_cart"
            print("  could not empty the selection - skipping")
            return

        tickets = [t for t in page.evaluate(_READ_TICKETS_JS)
                   if not t["sold"] and price_of(t["price"]) is not None]
        if not tickets:
            entry["status"] = "skipped_no_available_tickets"
            print("  no available tickets (sold out or unreadable) - skipping")
            return
        tickets.sort(key=lambda t: price_of(t["price"]))
        chosen = [tickets[0]] if len(tickets) == 1 or price_of(tickets[0]["price"]) == price_of(tickets[-1]["price"]) \
            else [tickets[0], tickets[-1]]
        print("  tickets:", [(t["name"], t["price"]) for t in tickets],
              "-> scraping", [t["name"] for t in chosen])

        all_ok = True
        for t in chosen:
            name = t["name"]
            if entry["tickets"].get(name) == "ok":
                continue
            ok, reason = False, ""
            try:
                if not selection_bar_present(page) and page.evaluate("document.querySelectorAll('[data-testid=\"ticket-card\"]').length") == 0:
                    open_ticket_selection(page)
                clear_selection(page)
                cur = next((x for x in page.evaluate(_READ_TICKETS_JS) if x["name"] == name), None)
                if not cur or not click_ticket_button(page, cur["i"], "add"):
                    reason = "fail_add"
                else:
                    pace(1.5, 3)
                    cart.pop("body", None)
                    page.get_by_text(re.compile(r"^\s*proceed\s*$", re.I)).first.click(timeout=10000)
                    for _ in range(30):
                        if cart.get("body"):
                            break
                        page.wait_for_timeout(500)
                    row = read_cart_row(page, cart, ev)
                    if row is None:
                        reason = "fail_cart"
                    else:
                        append_row(row)
                        ok = True
                        print(f"  [{name}] ticket Rs{row['ticket_total']} + booking fee Rs{row['booking_fee']} "
                              f"({row['fee_pct_of_ticket']}%) = Rs{row['total_to_pay']}")
            except PWTimeout:
                reason = "fail_timeout"
            entry["tickets"][name] = "ok" if ok else reason
            if not ok:
                print(f"  [{name}] failed ({reason})")
            all_ok = all_ok and ok
            # back to the ticket page and empty the cart again
            try:
                page.go_back(wait_until="domcontentloaded", timeout=20000)
                page.wait_for_timeout(2500)
                if page.evaluate("document.querySelectorAll('[data-testid=\"ticket-card\"]').length") == 0:
                    open_ticket_selection(page)
                clear_selection(page)
            except Exception:
                pass
            pace()
        entry["status"] = "done" if all_ok else "partial"
    finally:
        try:
            page.close()
        except Exception:
            pass


# --------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cities", default=",".join(CITY_ORDER))
    ap.add_argument("--categories", default="music,party-nightlife")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--no-extension-load", action="store_true",
                    help="don't (re)load the extension through the debug connection")
    args = ap.parse_args()

    cities = [c.strip() for c in args.cities.split(",") if c.strip()]
    cats = set(args.categories.split(","))
    print("Reading the Scenes sitemap...")
    parsed = [(u, ev_lib.parse_event_url(u)) for u in ev_lib.read_sitemap_urls()]
    # Which events to visit: the tag scan (swiggy_scenes_events.py --all-categories)
    # records, for every Scenes page it has read, whether it carries the
    # party-nightlife-music tag. Use that where it exists (any category); for
    # pages not scanned yet, fall back to the music/party-nightlife categories.
    # Every event is tag-checked again on its own page before anything is booked.
    scanned = ev_lib.load_cache()
    scanned_tagged = sum(1 for r in scanned.values() if r.get("tag_match"))
    print(f"tag scan so far: {len(scanned)} pages read, {scanned_tagged} carry the tag")

    now_ist = datetime.now(ev_lib.IST).strftime("%Y-%m-%d %H:%M")

    def wanted(p):
        rec = scanned.get(str(p[3]))
        if rec is None:
            return False   # never guess: only pages the tag scan has read and confirmed
        if not rec.get("tag_match"):
            return False
        # The sitemap also lists events that already happened: nothing to book.
        last_day = rec.get("end_ist") or rec.get("start_ist")
        return not (last_day and last_day < now_ist)

    todo = [(u,) + p for u, p in parsed if p and p[2] in cities and wanted(p)]
    todo.sort(key=lambda x: (cities.index(x[3]), x[1]))      # city order, then category
    status = load_status()
    todo = [x for x in todo if status.get(str(x[4]), {}).get("status") not in ("done", "skipped_not_tagged", "error_hung")]
    if args.limit:
        todo = todo[:args.limit]
    print(f"{len(todo)} event(s) to process (cities in order: {cities})\n")

    consecutive_errors = 0
    with sync_playwright() as p:
        try:
            browser = p.chromium.connect_over_cdp(CDP)
        except Exception:
            print(f"!! No Swiggy Chrome is listening on {CDP}. Start it with launch_swiggy_chrome.ps1, "
                  f"sign in to Swiggy in that window, then rerun.")
            return
        ctx = browser.contexts[0]
        # Keep one permanent tab open for the whole run: each event uses its own
        # tab and closes it, and closing the browser's LAST tab quits Chrome.
        # (Opened BEFORE any cleanup below so the browser can never be left tabless.)
        keepalive = ctx.new_page()
        # Tabs left over from a run that hung: close them (ticket pages only).
        for old in list(ctx.pages):
            if old == keepalive:
                continue
            if "swiggy.com/scenes/ticketSelection" in old.url or "swiggy.com/scenes/" in old.url and "payment" in old.url:
                try:
                    old.close()
                except Exception:
                    pass
        beat()
        _watchdog()
        if not args.no_extension_load:
            ensure_extension(browser)
        for i, (url, category, slug, city, event_id) in enumerate(todo, 1):
            print(f"[{i}/{len(todo)}] {city} / {category} / {slug} ({event_id})")
            beat(event_id)
            browser_died = False
            try:
                for attempt in (1, 2):
                    try:
                        process_event(ctx, url, category, city, event_id, status)
                        break
                    except (SessionExpired, PWTimeout):
                        raise
                    except Exception as e:
                        if not browser.is_connected() or "has been closed" in str(e):
                            raise BrowserGone(str(e))
                        if attempt == 2:
                            raise
                        # e.g. "Execution context was destroyed" (page navigated
                        # under us): a fresh tab and one more try fixes it.
                        print(f"  retrying once after {e.__class__.__name__}: {str(e)[:80]}")
                        time.sleep(3)
                consecutive_errors = 0
            except SessionExpired as e:
                print(f"\n!! Signed out of Swiggy (button says {e!s}). Sign in again in the Swiggy Chrome, then rerun.")
                save_status(status)
                break
            except BrowserGone as e:
                # Not the event's fault: leave it unmarked so a rerun does it.
                status.pop(str(event_id), None) if status.get(str(event_id), {}).get("status") == "in_progress" else None
                print(f"\n!! The Swiggy Chrome was closed or crashed ({str(e)[:90]}). "
                      f"Stopping so no events are wrongly marked as failed. Start it again, sign in, rerun.")
                save_status(status)
                browser_died = True
                break
            except Exception as e:
                consecutive_errors += 1
                status.setdefault(str(event_id), {})["status"] = "error"
                print(f"  ERROR: {e.__class__.__name__}: {str(e)[:150]}")
                if consecutive_errors >= 6:
                    print("Too many errors in a row - stopping. Progress is saved; rerun to resume.")
                    save_status(status)
                    break
            save_status(status)
            write_csv()   # cheap, and the CSV is always current
            pace(5, 9)
        try:
            keepalive.close()
        except Exception:
            pass
        # Deliberately not calling browser.close(): the signed-in Chrome stays open.
    n = write_csv()
    print(f"\nDone for now. CSV: {OUT_CSV} ({n} rows)")


if __name__ == "__main__":
    main()
