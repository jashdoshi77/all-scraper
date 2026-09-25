"""
Full batch automation for General-Admission (no seat map) events on
BookMyShow. For each event:
  1. Open the event page, click "Book Now".
  2. If it redirects to a canvas seat map ("seatscanvas" in URL / canvas
     elements present) -> skip (can't be safely automated).
  3. Otherwise: pick the first available date, then for EACH ticket
     category, do a fresh run -> Add 1 ticket of that category -> Proceed
     -> land on order-summary. Our browser extension (content.js) then
     picks the convenience fee up automatically from the rendered page.
  4. Never proceeds to actual payment.

Paced deliberately (multi-second delays between actions) to behave like a
normal, unhurried human user rather than a scraping bot.
"""
import sys
import time
import random
import json
import os
import re
from datetime import datetime, timezone
from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

CDP_URL = "http://localhost:9222"
# Exact city list and priority order per explicit instruction - only these
# 7 cities, in this order. No extra satellite cities.
NAVRATRI_CITIES = [
    "ahmedabad", "delhi", "mumbai", "bengaluru", "jaipur", "lucknow", "chandigarh",
]
LISTING_URLS = [f"https://in.bookmyshow.com/explore/navratri-{c}" for c in NAVRATRI_CITIES]
# BMS listing pages recommend events from other cities too, so an event
# found via one city's listing page can actually be venued elsewhere. Each
# event's own page <title> reliably states its real city (e.g. "...Tickets
# Pune - BookMyShow"), unlike the noisy footer that lists every city's link
# regardless of the current event. Used to skip cross-city noise.
CITY_TITLE_ALIASES = {
    "ahmedabad": ["Ahmedabad"],
    "delhi": ["Delhi", "Delhi-NCR", "New Delhi", "Gurugram", "Gurgaon", "Noida"],
    "mumbai": ["Mumbai", "Navi Mumbai", "Thane"],
    "bengaluru": ["Bengaluru", "Bangalore"],
    "jaipur": ["Jaipur"],
    "lucknow": ["Lucknow"],
    "chandigarh": ["Chandigarh"],
}
MAX_EVENTS = 200         # headroom across 7 cities; dedup collapses repeats
MIN_DELAY, MAX_DELAY = 2.0, 4.0   # seconds between actions
CONTACT_EMAIL = "jashdoshi279@gmail.com"

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PROCESSED_FILE = os.path.join(SCRIPT_DIR, "processed_events.json")
LOG_FILE = os.path.join(SCRIPT_DIR, "automation_log.jsonl")
EXTENSION_DIR = os.path.join(SCRIPT_DIR, "extension")
CI_PROFILE_DIR = os.path.join(SCRIPT_DIR, "ci_profile")
RESULTS_CSV = os.path.join(SCRIPT_DIR, "convenience_fees.csv")

# GitHub Actions (and most CI systems) set CI=true automatically. Locally,
# this stays unset, so nothing changes for the existing interactive
# workflow (launch Chrome yourself, connect over CDP). In CI, there's no
# pre-launched Chrome to attach to, so we launch our own persistent context
# with the extension loaded instead.
IS_CI = os.environ.get("CI", "").lower() in ("1", "true", "yes")

CSV_COLUMNS = [
    "capturedAt", "eventName", "city", "venueName", "showDateTime",
    "selectedSeats", "ticketCategory", "ticketsTotal", "bookingFee",
    "orderTotal", "pageUrl",
]


def load_processed():
    if not os.path.exists(PROCESSED_FILE):
        return {}
    try:
        with open(PROCESSED_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError):
        return {}


def save_processed(processed):
    tmp = PROCESSED_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(processed, f, indent=2)
    os.replace(tmp, PROCESSED_FILE)


def log_event(record):
    record["timestamp"] = datetime.now(timezone.utc).isoformat()
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(json.dumps(record) + "\n")


def pace():
    time.sleep(random.uniform(MIN_DELAY, MAX_DELAY))


def collect_event_links(page, listing_url, limit=15):
    # A single flaky page load here used to crash the whole run (an
    # uncaught Page.goto timeout on one city took down the entire script,
    # including cities already queued behind it). Retry a couple of times
    # before giving up on this city and moving on.
    for attempt in range(3):
        try:
            page.goto(listing_url, wait_until="load", timeout=30000)
            break
        except PWTimeout:
            if attempt == 2:
                print(f"  (listing) giving up on {listing_url} after 3 timeouts, skipping city")
                return []
            page.wait_for_timeout(2000)
    pace()
    links = page.evaluate(
        """(limit) => {
            const as = Array.from(document.querySelectorAll('a[href*="/events/"], a[href*="/activities/"]'));
            const seen = new Set();
            const out = [];
            for (const a of as) {
                if (seen.has(a.href) || !/ET\\w+$/i.test(a.href)) continue;
                seen.add(a.href);
                out.push(a.href);
                if (out.length >= limit) break;
            }
            return out;
        }""",
        limit,
    )
    return links


def click_book_now(page):
    """Find and click the real "Book Now"/"Book Tickets" CTA. Must be an
    anchored (whole-string) match on a leaf element, and must search
    `span` too (BMS often renders the CTA label inside a <span>) -
    otherwise it can false-match unrelated leaf text that merely contains
    "book", like "Corporate Bookings" or "Bulk Tickets", which sit earlier
    in the DOM on some event pages and silently swallow the click without
    ever starting the booking flow."""
    btn_text = None
    for _ in range(5):
        btn_text = page.evaluate(
            """() => {
                const all = Array.from(document.querySelectorAll('button, a, div, span'));
                const btn = all.find(el => {
                    if (el.children.length !== 0) return false;
                    const t = el.textContent.trim();
                    return /^(book\\s*(tickets?|now)?|buy\\s*tickets?|get\\s*(tickets?|passes?))$/i.test(t);
                });
                return btn ? btn.textContent.trim() : null;
            }"""
        )
        if btn_text:
            break
        page.wait_for_timeout(1000)
    if not btn_text:
        return False
    try:
        page.get_by_text(btn_text, exact=True).first.click(timeout=5000)
        return True
    except PWTimeout:
        return False


def is_seated(page):
    page.wait_for_timeout(1500)
    if "seatscanvas" in page.url:
        return True
    return page.evaluate("document.querySelectorAll('canvas').length > 0")


def select_first_date_and_proceed(page):
    # Some events skip the Date & Time step entirely (only one showtime) and
    # go straight to Ticket selection. Detect that and skip gracefully.
    page.wait_for_timeout(1200)
    already_on_tickets = page.evaluate(
        """() => !!Array.from(document.querySelectorAll('button, div, a'))
            .find(el => el.textContent.trim() === 'Add' && el.children.length === 0)"""
    )
    if already_on_tickets:
        return True

    # Date & Time step: click the first date button. Some events instead show
    # a "Select Pass" step (breadcrumb "Pass > Ticket > Review") with buttons
    # like "Season Pass" / "Day 1".."Day 10" rather than date buttons - match
    # those too so this step doesn't get skipped as unrecognized.
    date_text = None
    for _ in range(5):
        page.wait_for_timeout(1200)
        date_text = page.evaluate(
            """() => {
                const all = Array.from(document.querySelectorAll('div, button'));
                const btn = all.find(el => {
                    const t = el.textContent.trim();
                    return /^[A-Za-z]{3}\\s\\d{1,2}\\s[A-Za-z]{3}$/.test(t) ||
                           /^day\\s?\\d+$/i.test(t) ||
                           /^season\\s*pass$/i.test(t);
                });
                return btn ? btn.textContent.trim() : null;
            }"""
        )
        if date_text:
            break
    if not date_text:
        return False
    # Use a real Playwright click (not a raw JS el.click() inside
    # page.evaluate). Some of these pass/date selector cards only respond to
    # genuine pointer events (onPointerDown/onMouseDown-style handlers) - a
    # synthetic .click() silently fails to select them, leaving Proceed
    # permanently disabled even though the click "succeeds" with no error.
    try:
        page.get_by_text(date_text, exact=True).first.click(timeout=5000)
    except PWTimeout:
        return False
    pace()
    if not click_proceed_like(page):
        return False
    pace()
    return True


def get_ticket_categories(page):
    """Returns category names in DOM order (index i corresponds to the i-th
    'Add' button on the page)."""
    script = """() => {
        const addButtons = Array.from(document.querySelectorAll('button, div, a'))
            .filter(el => el.textContent.trim() === 'Add' && el.children.length === 0);
        return addButtons.map(addBtn => {
            let row = addBtn;
            for (let i = 0; i < 6 && row; i++) {
                const nameEl = Array.from(row.querySelectorAll('div')).find(
                    d => d.children.length === 0 && d.textContent.trim().length > 1 && d.textContent.trim() !== 'Add'
                );
                if (nameEl) return nameEl.textContent.trim();
                row = row.parentElement;
            }
            return 'unknown';
        });
    }"""
    for _ in range(5):
        cats = page.evaluate(script)
        if cats:
            return cats
        page.wait_for_timeout(1000)
    return []


def get_ticket_category_prices(page):
    """Returns the on-screen price (e.g. "₹499") for each ticket category,
    in the same order as get_ticket_categories()/add_category_by_index().
    BMS shows the price next to each category before you ever click Add, so
    we can pick the cheapest/priciest category without having to run the
    checkout flow for every single one.

    Walks raw DOM text nodes (not "leaf elements") because the price is
    often wrapped alongside a sibling icon, which makes its container fail
    a "no element children" leaf check even though the price text itself
    sits right before the matching "Add" text node in document order."""
    script = """() => {
        const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
        const tokens = [];
        let n;
        while (n = walker.nextNode()) {
            const parentTag = n.parentElement ? n.parentElement.tagName : '';
            if (parentTag === 'SCRIPT' || parentTag === 'STYLE') continue;
            const t = (n.textContent || '').trim();
            if (t) tokens.push(t);
        }
        const results = [];
        const priceRe = /^\\u20b9\\s?[\\d,]+(\\.\\d{1,2})?$/;
        for (let i = 0; i < tokens.length; i++) {
            if (tokens[i] !== 'Add') continue;
            // Scan back a few tokens: badges like "Fast Filling" can sit
            // between the price and the Add button.
            let price = null;
            for (let j = i - 1; j >= Math.max(0, i - 3); j--) {
                if (priceRe.test(tokens[j])) { price = tokens[j]; break; }
            }
            results.push(price);
        }
        return results;
    }"""
    return page.evaluate(script)


def parse_price(price_text):
    if not price_text:
        return None
    try:
        return float(price_text.replace("₹", "").replace(",", "").strip())
    except ValueError:
        return None


def pick_min_max_category_indices(categories, prices):
    """Returns the list of category indices to actually scrape: just the
    cheapest and the priciest. Falls back to scraping every category if
    prices couldn't be read for all of them (safer than guessing)."""
    if not categories:
        return []
    parsed = [parse_price(p) for p in prices] if prices else []
    if len(parsed) != len(categories) or any(p is None for p in parsed):
        return list(range(len(categories)))
    min_idx = parsed.index(min(parsed))
    max_idx = parsed.index(max(parsed))
    return sorted({min_idx, max_idx})


def add_category_by_index(page, index):
    """Click the index-th 'Add' button on the current ticket-selection page."""
    return page.evaluate(
        """(idx) => {
            const addButtons = Array.from(document.querySelectorAll('button, div, a'))
                .filter(el => el.textContent.trim() === 'Add' && el.children.length === 0);
            if (idx >= addButtons.length) return false;
            addButtons[idx].click();
            return true;
        }""",
        index,
    )


def fill_missing_email_if_present(page, email=CONTACT_EMAIL):
    """Some events show a 'Please Fill In The Missing Detail' modal asking
    for a complete email before Proceed enables. Fill it in if present."""
    has_modal = page.evaluate(
        """() => !!Array.from(document.querySelectorAll('*')).find(
            el => /email\\s*id/i.test(el.textContent||'') && el.textContent.trim().length < 20
        )"""
    )
    if not has_modal:
        return False
    try:
        input_locator = page.locator('input[type="text"], input[type="email"], input').first
        input_locator.fill(email, timeout=3000)
        return True
    except PWTimeout:
        return False


def select_box_office_pickup_if_present(page):
    """Some events (merchandise/pass deliverables) show a "Ticket Mode" step
    offering Home Delivery vs Box Office Pick Up. Always choose Box Office
    Pick Up - Home Delivery requires filling in a full shipping address,
    which would otherwise stall the automation."""
    found = page.evaluate(
        """() => !!Array.from(document.querySelectorAll('*')).find(
            el => el.children.length === 0 && /^box\\s*office\\s*pick\\s*up$/i.test(el.textContent.trim())
        )"""
    )
    if not found:
        return False
    try:
        page.get_by_text("Box Office Pick Up", exact=True).first.click(timeout=3000)
        return True
    except PWTimeout:
        return False


def click_proceed_like(page):
    """Click a Proceed/Continue-style button if one is visible+enabled.
    Matches things like "Proceed", "Proceed to Pay", "Continue". Returns
    True if a click happened."""
    found = page.evaluate(
        """() => {
            // Anchored (whole-string) match only. A loose "contains" match
            // also matches the breadcrumb step label "Review & Proceed to
            // Pay", which sits earlier in the DOM than the real CTA button
            // and is inert (future step) - clicking it silently does
            // nothing, which was blocking the whole flow on pass-based
            // events.
            const textMatches = (el) => /^(proceed|continue)(\\s+to\\s+pay)?$/i.test(el.textContent.trim());

            // Prefer real <button> elements (avoids matching breadcrumb step labels).
            // Buttons may wrap their text in a child span, so don't require leaf nodes here.
            let btn = Array.from(document.querySelectorAll('button')).find(el => textMatches(el) && !el.disabled);
            if (!btn) {
                btn = Array.from(document.querySelectorAll('div, a')).find(el => textMatches(el) && el.children.length === 0);
            }
            if (!btn) return null;
            const style = window.getComputedStyle(btn);
            if (style.pointerEvents === 'none' || style.opacity === '0') return null;
            return btn.textContent.trim();
        }"""
    )
    if not found:
        return False
    # Real Playwright click, not a raw JS el.click() - some CTA components
    # only respond to genuine pointer events (see select_first_date_and_proceed).
    try:
        page.get_by_text(found, exact=True).first.click(timeout=5000)
        return True
    except PWTimeout:
        return False


def set_category_hint(page, category):
    """Stamp the chosen ticket category onto a <html> data-attribute so
    content.js can tag the captured record with it. A DOM attribute (not a
    window global) is required because content scripts run in an isolated
    JS world with their own `window` - only the DOM is shared with the
    page's main world where page.evaluate() runs. This is what lets the
    extension tell two categories of the same event/showtime apart even
    when they happen to have identical ticket prices (e.g. "Single Pass"
    vs "Early Pass")."""
    try:
        page.evaluate(
            "(cat) => { document.documentElement.dataset.bmsCategoryHint = cat; }",
            category,
        )
    except Exception:
        pass


def add_category_and_proceed(page, index, category, max_steps=6):
    if not add_category_by_index(page, index):
        return False
    set_category_hint(page, category)
    pace()

    # Keep clicking Proceed/Continue through however many intermediate
    # steps this particular event has (Ticket -> [Ticket Mode] -> Review).
    # Re-stamp the hint each loop: BMS's SPA route changes shouldn't clear
    # `window`, but re-asserting it is cheap insurance against any full
    # navigation happening mid-flow.
    for _ in range(max_steps):
        set_category_hint(page, category)
        if "order-summary" in page.url:
            return True
        if fill_missing_email_if_present(page):
            page.wait_for_timeout(500)
        if select_box_office_pickup_if_present(page):
            page.wait_for_timeout(500)
        if not click_proceed_like(page):
            break
        pace()

    return "order-summary" in page.url


def set_city_hint(page, city):
    """Stamp the source listing city onto the same <html> data-attribute
    mechanism as set_category_hint(), so content.js can log which city's
    Navratri listing page this event came from."""
    try:
        page.evaluate(
            "(city) => { document.documentElement.dataset.bmsCityHint = city; }",
            city,
        )
    except Exception:
        pass


def event_title_matches_city(page, city):
    """True only if this event's own page <title> explicitly names the
    expected city (or one of its aliases, e.g. "Bangalore" for bengaluru).
    BMS listing pages recommend events from other cities too - e.g. an
    Ahmedabad listing page surfacing a Pune-venued event - so title text is
    the reliable signal (unlike the page's noisy footer, which lists every
    city's link regardless of the current event)."""
    title = page.title()
    aliases = CITY_TITLE_ALIASES.get(city, [city])
    return any(re.search(rf"\b{re.escape(a)}\b", title, re.IGNORECASE) for a in aliases)


def process_event(context, event_url, processed, city=""):
    entry = processed.setdefault(event_url, {"status": "in_progress", "categories": {}})
    page = context.new_page()
    try:
        print(f"\n=== {event_url} ===")
        page.goto(event_url, wait_until="load")
        # BMS sets the real <title> via client-side JS after initial load,
        # so reading it immediately on "load" can race and catch a stale/
        # generic title, letting a wrong-city event slip past the filter
        # below. Wait for it to settle (title stops changing) first.
        prev_title = None
        for _ in range(6):
            page.wait_for_timeout(400)
            cur_title = page.title()
            if cur_title and cur_title == prev_title:
                break
            prev_title = cur_title

        if city and not event_title_matches_city(page, city):
            print(f"  page title ({page.title()!r}) doesn't confirm this is a {city} event (BMS cross-recommended it) - skipping")
            entry["status"] = "skipped_wrong_city"
            log_event({"event_url": event_url, "status": "skipped_wrong_city", "expected_city": city, "title": page.title()})
            return

        set_city_hint(page, city)
        pace()

        if not click_book_now(page):
            print("  no Book Now button found, skipping")
            entry["status"] = "skipped_no_book_now"
            log_event({"event_url": event_url, "status": "skipped_no_book_now"})
            return

        pace()

        if is_seated(page):
            print("  SEATED event (canvas seat map) - skipping, not safely automatable")
            entry["status"] = "skipped_seated"
            log_event({"event_url": event_url, "status": "skipped_seated"})
            return

        if not select_first_date_and_proceed(page):
            print("  could not select date / proceed, skipping")
            entry["status"] = "skipped_no_date"
            log_event({"event_url": event_url, "status": "skipped_no_date"})
            return

        categories = get_ticket_categories(page)
        if not categories:
            print("  no ticket categories found, skipping")
            entry["status"] = "skipped_no_categories"
            log_event({"event_url": event_url, "status": "skipped_no_categories"})
            return
        prices = get_ticket_category_prices(page)
        indices_to_scrape = pick_min_max_category_indices(categories, prices)
        print("  categories found:", categories, "prices:", prices)
        print("  scraping only cheapest+priciest:",
              [categories[i] for i in indices_to_scrape])

        all_ok = True
        for idx in indices_to_scrape:
            cat = categories[idx]
            if entry["categories"].get(cat) == "ok":
                print(f"  [{cat}] already captured, skipping")
                continue

            # fresh navigation per category to avoid compounding selection state
            page.goto(event_url, wait_until="load")
            set_city_hint(page, city)
            pace()
            if not click_book_now(page):
                entry["categories"][cat] = "fail_book_now"
                all_ok = False
                log_event({"event_url": event_url, "category": cat, "reached_order_summary": False, "reason": "fail_book_now"})
                continue
            pace()
            if is_seated(page):
                entry["categories"][cat] = "fail_seated"
                all_ok = False
                log_event({"event_url": event_url, "category": cat, "reached_order_summary": False, "reason": "fail_seated"})
                continue
            if not select_first_date_and_proceed(page):
                entry["categories"][cat] = "fail_date"
                all_ok = False
                log_event({"event_url": event_url, "category": cat, "reached_order_summary": False, "reason": "fail_date"})
                continue
            ok = add_category_and_proceed(page, idx, cat)
            print(f"  [{cat}] reached order-summary: {ok}")
            entry["categories"][cat] = "ok" if ok else "fail_order_summary"
            all_ok = all_ok and ok
            log_event({
                "event_url": event_url,
                "category": cat,
                "reached_order_summary": ok,
            })
            pace()

        entry["status"] = "done" if all_ok else "partial"
    except Exception as e:
        print("  ERROR:", e)
        entry["status"] = "error"
        log_event({"event_url": event_url, "status": "error", "error": str(e)})
    finally:
        page.close()
        save_processed(processed)


def get_extension_id(context):
    """Unpacked extensions get a randomly-assigned ID each load in a fresh
    profile (CI), unlike the stable ID in the long-lived local dev profile.
    Find it via the service worker BMS's Manifest V3 extension registers
    on load."""
    for _ in range(15):
        for sw in context.service_workers:
            if sw.url.startswith("chrome-extension://"):
                return sw.url.split("/")[2]
        time.sleep(1)
    raise RuntimeError("extension service worker never appeared - did it fail to load?")


def export_records_to_csv(context):
    """Read the extension's captured records and merge them into the
    repo-committed CSV (dedup by the same composite key content.js uses),
    so results accumulate across daily CI runs instead of resetting."""
    ext_id = get_extension_id(context)
    page = context.new_page()
    page.goto(f"chrome-extension://{ext_id}/popup.html", wait_until="load")
    page.wait_for_timeout(500)
    records = page.evaluate(
        """() => new Promise((resolve) => {
            chrome.storage.local.get({records: {}}, (data) => resolve(data.records || {}));
        })"""
    )
    page.close()
    print(f"Extension captured {len(records)} record(s) this run.")

    existing = {}
    if os.path.exists(RESULTS_CSV):
        import csv
        with open(RESULTS_CSV, newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                key = "|".join(row.get(c, "") for c in
                                ["eventName", "venueName", "showDateTime", "selectedSeats", "ticketCategory", "ticketsTotal", "orderTotal"])
                existing[key] = row

    for rec in records.values():
        key = "|".join(str(rec.get(c, "")) for c in
                        ["eventName", "venueName", "showDateTime", "selectedSeats", "ticketCategory", "ticketsTotal", "orderTotal"])
        existing[key] = rec

    import csv
    with open(RESULTS_CSV, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        for row in existing.values():
            writer.writerow({c: row.get(c, "") for c in CSV_COLUMNS})
    print(f"convenience_fees.csv now has {len(existing)} total row(s).")


def main():
    processed = load_processed()

    with sync_playwright() as p:
        if IS_CI:
            # No pre-launched Chrome to attach to in CI - launch our own,
            # with the extension loaded, under the virtual display the
            # workflow sets up (Manifest V3 extensions need headed mode).
            context = p.chromium.launch_persistent_context(
                CI_PROFILE_DIR,
                headless=False,
                args=[
                    f"--disable-extensions-except={EXTENSION_DIR}",
                    f"--load-extension={EXTENSION_DIR}",
                    "--no-first-run",
                    # GitHub Actions runners restrict some namespace
                    # permissions Chrome's sandbox needs; without these,
                    # Chrome can silently crash/render blank pages instead
                    # of erroring loudly.
                    "--no-sandbox",
                    "--disable-dev-shm-usage",
                    "--disable-gpu",
                ],
            )
            page = context.new_page()
            print("[CI diag] launched context, service_workers at start:",
                  [sw.url for sw in context.service_workers])
            page.goto("https://in.bookmyshow.com", wait_until="load", timeout=30000)
            print("[CI diag] bookmyshow.com title:", page.title())
            page.screenshot(path=os.path.join(SCRIPT_DIR, "ci_diag_home.png"))
        else:
            browser = p.chromium.connect_over_cdp(CDP_URL)
            context = browser.contexts[0]
            page = context.pages[0] if context.pages else context.new_page()

        all_links = []
        url_to_city = {}
        for city, listing_url in zip(NAVRATRI_CITIES, LISTING_URLS):
            try:
                links = collect_event_links(page, listing_url, limit=MAX_EVENTS)
            except Exception as e:
                print(f"  (listing) error on {listing_url}: {e}, skipping city")
                links = []
            for link in links:
                url_to_city.setdefault(link, city)  # first-seen city wins
            all_links.extend(links)
        all_links = list(dict.fromkeys(all_links))[:MAX_EVENTS]
        print("Events found on listing page:", len(all_links))

        to_process = [
            link for link in all_links
            if processed.get(link, {}).get("status") not in ("done",)
        ]
        skipped_already_done = len(all_links) - len(to_process)
        if skipped_already_done:
            print(f"Already fully captured earlier, skipping: {skipped_already_done}")
        print("Events to process this run:", len(to_process))

        for link in to_process:
            process_event(context, link, processed, city=url_to_city.get(link, ""))

        if IS_CI:
            export_records_to_csv(context)
            context.close()
        else:
            browser.close()


if __name__ == "__main__":
    main()
