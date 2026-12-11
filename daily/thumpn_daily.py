"""thumpN daily job: discover EVERY live event, measure the booking fee of the ones not yet in thumpn/thumpn_master.csv,
append them below (with scrape_date). Runs in GitHub Actions or on a Mac; same-day safe (deadline), self-healing
(anything unmeasured today is simply 'not in the master' and is picked up tomorrow).

Env: THUMPN_COOKIES  JSON list of the thumpN login cookies (sid, auth_state, at) - used when Chrome has no login yet
     THUMPN_HOURS    hours the job may keep starting new events (default 5)
     THUMPN_PACE_SCALE  slows the fee scraper (default 2 here)"""
import csv
import json
import os
import subprocess
import sys
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TP = os.path.join(ROOT, "thumpn")
sys.path.insert(0, TP)
sys.path.insert(0, os.path.join(ROOT, "daily"))
import master  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402
import thumpn_events as te  # noqa: E402

MASTER = os.path.join(TP, "thumpn_master.csv")
COLS = ["scrape_date", "event_id", "event_name", "city", "state", "venue", "address", "organiser", "tag", "tags", "tag_source", "sources",
        "event_type", "n_shows", "event_start", "event_end", "price_label", "event_url", "image_url", "fee_status", "show_start", "ticket_name",
        "price_name", "quantity", "ticket_price_each", "ticket_subtotal", "ticket_tax", "booking_fee", "booking_fee_base",
        "booking_fee_gst", "fee_pct_of_ticket", "discount", "total_payable", "fee_note", "fee_flag", "cart_id", "captured_at"]
# a row is FINAL (never re-measured) when the fee was measured, or the only tickets are free / need a minimum quantity
FINAL = ("measured", "not measured (free ticket)", "not measured (ticket needs minimum quantity per order)")
is_done = lambda r: r.get("fee_status") in FINAL


def ensure_chrome():
    try:
        urllib.request.urlopen(te.CDP + "/json/version", timeout=2)
        return None
    except Exception:
        pass
    mac = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    exe = mac if os.path.exists(mac) else "google-chrome"
    prof = os.environ.get("THUMPN_PROFILE", os.path.join(TP, "thumpn_profile") if not os.environ.get("CI") else "/tmp/thumpn_profile")
    proc = subprocess.Popen([exe, "--remote-debugging-port=9227", f"--user-data-dir={prof}", "--no-first-run", "--no-default-browser-check",
                             "--no-sandbox", "--disable-dev-shm-usage", "--disable-renderer-backgrounding", "--disable-background-timer-throttling",
                             "about:blank"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(40):
        try:
            urllib.request.urlopen(te.CDP + "/json/version", timeout=2)
            return proc
        except Exception:
            time.sleep(1)
    sys.exit("Chrome did not start")


def migrate():
    """One-time: add the scrape_date column to a master made before it existed."""
    rows = master.read(MASTER)
    if rows and "scrape_date" not in rows[0]:
        for r in rows:
            r["scrape_date"] = (r.get("captured_at") or "2026-12-08")[:10]
        master.write(MASTER, COLS, rows)
        print(f"migrated master: added scrape_date to {len(rows)} rows")


def build_rows(scope_new, fees_rows, status):
    rows, have = [], set()
    for f in fees_rows:
        s = next((e for e in scope_new if e["event_id"] == f["event_id"]), {})
        have.add(f["event_id"])
        rows.append({**f, "address": s.get("address", ""), "tag_source": s.get("tag_source", ""), "sources": s.get("sources", ""),
                     "n_shows": s.get("n_shows", ""), "price_label": s.get("price_label", ""), "image_url": s.get("image", ""),
                     "event_name": f["event_name"] or s.get("name", ""),
                     "fee_status": "measured" if f["booking_fee"] else "not measured (free ticket)"})
    for s in scope_new:
        if s["event_id"] in have:
            continue
        stt = status.get(s["event_id"], {}).get("status", "not visited")
        why = {"skipped_sold_out": "not measured (sold out)", "skipped_not_live": "not measured (not live)",
               "skipped_no_access": "not measured (needs an access code)",
               "done": "not measured (ticket needs minimum quantity per order)"}.get(stt, f"not measured ({stt})")
        rows.append({"event_id": s["event_id"], "event_name": s["name"], "city": s["city"], "state": s["state"], "venue": s["venue"], "address": s["address"],
                     "organiser": s["organiser"], "tag": s["tag"], "tags": s["tags"], "tag_source": s["tag_source"], "sources": s["sources"],
                     "event_type": s["event_type"], "n_shows": s["n_shows"], "event_start": s["start"], "event_end": s["end"],
                     "price_label": s["price_label"], "event_url": s["url"], "image_url": s.get("image", ""), "fee_status": why})
    return rows


def page_image_fallback(limit=80):
    """Events still without an image (e.g. no longer in today's list): read the share image of the event's own page, one at a time
    through the Chrome tab (it must be the same thread as Playwright)."""
    todo = {}
    for r in master.read(MASTER):
        if r.get("event_id") and r.get("event_url") and not r.get("image_url"):
            todo.setdefault(r["event_id"], r["event_url"])
    got = {}
    if todo:
        with sync_playwright() as p:
            pg = te.open_page(p.chromium.connect_over_cdp(te.CDP).contexts[0])
            for eid, url in list(todo.items())[:limit]:
                try:
                    html = pg.evaluate("async u => (await (await fetch(u)).text()).slice(0, 300000)", url)
                    img = master.og_image(html)
                    if img:
                        got[eid] = img
                except Exception:
                    pass
                time.sleep(0.5)
    n = master.backfill_column(MASTER, COLS, "event_id", "image_url", got) if got else 0
    print(f"thumpN image fallback (event page): {len(todo)} events lacked one, found {len(got)}, filled {n} rows", flush=True)


def main():
    t0 = time.time()
    chrome = ensure_chrome()
    migrate()
    cookies = json.loads(os.environ["THUMPN_COOKIES"]) if os.environ.get("THUMPN_COOKIES") else None
    with sync_playwright() as p:
        ctx = p.chromium.connect_over_cdp(te.CDP).contexts[0]
        if cookies:
            ctx.add_cookies(cookies)
        pg = te.open_page(ctx)
        s, me = te.api(pg, "/api/auth/session")
        if not (s == 200 and isinstance(me, dict) and me.get("authenticated")):
            sys.exit("!! thumpN login is not valid (cookies expired?). Log in on the Mac and refresh the THUMPN_COOKIES secret.")
        scope, _ = te.build_scope(pg)
    te.write_scope_csv(scope)
    done = master.done_keys(master.read(MASTER), "event_id", is_done)
    new = [e for e in scope if e["event_id"] not in done]
    print(f"\nthumpN today: {len(scope)} live events | already final in master: {len(scope) - len(new)} | to measure: {len(new)}")
    if new:
        for f in ("thumpn_fees_rows.jsonl", "thumpn_events_status.json", "thumpn_fees.csv"):
            if os.path.exists(os.path.join(TP, f)):
                os.remove(os.path.join(TP, f))                      # a daily run starts from a clean slate
        json.dump({"ts": time.time(), "scope": new}, open(te.SCOPE_JSON, "w", encoding="utf-8"), ensure_ascii=False)
        hours = float(os.environ.get("THUMPN_HOURS", "5"))
        env = {**os.environ, "THUMPN_PACE_SCALE": os.environ.get("THUMPN_PACE_SCALE", "2"), "THUMPN_DEADLINE_EPOCH": str(t0 + hours * 3600),
               "PYTHONIOENCODING": "utf-8"}
        for attempt in range(1, 31):
            code = subprocess.call([sys.executable, "-u", os.path.join(TP, "thumpn_fees.py")], env=env, cwd=ROOT)
            if code == 0:
                break
            if code == 2:
                sys.exit("thumpN Chrome not reachable")
            print(f"--- fee scraper exited {code}; restart #{attempt} ---")
            time.sleep(20)
            if time.time() > t0 + hours * 3600:
                break
        fees = master.read(os.path.join(TP, "thumpn_fees.csv"))
        st = json.load(open(os.path.join(TP, "thumpn_events_status.json"), encoding="utf-8")) if os.path.exists(os.path.join(TP, "thumpn_events_status.json")) else {}
        add, n_new, n_retry, n_skip = master.merge(MASTER, COLS, build_rows(new, fees, st), "event_id", is_done)
        print(f"master updated: +{add} rows | {n_new} new events, {n_retry} retried, {n_skip} already final")
    k = master.backfill_column(MASTER, COLS, "event_id", "image_url", {e["event_id"]: e.get("image") for e in scope})
    print(f"flyer image added to {k} existing rows")
    page_image_fallback()
    print(f"zero-fee rows flagged: {master.flag_zero_fee(MASTER, COLS, 'booking_fee', 'ticket_price_each')}")
    rows = master.read(MASTER)
    print(f"master now: {len(rows)} rows, {len({r['event_id'] for r in rows})} events, "
          f"{len({r['event_id'] for r in rows if is_done(r)})} final | took {int(time.time() - t0)}s")
    if chrome:
        chrome.terminate()


if __name__ == "__main__":
    main()
