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

# Which scrape to run: BMS_JOB=navratri (default) or BMS_JOB=gigs. Each job
# has its own city list, listing categories, and resume/log/CSV files so
# they never collide. Order matters: listing pages are walked city-major
# in the order given, and events are processed in the order discovered.
JOBS = {
    "navratri": {
        "cities": ["ahmedabad", "delhi", "mumbai", "bengaluru", "jaipur", "lucknow", "chandigarh"],
        "listings": ["navratri"],
        "source": "dom",
        "processed": "processed_events.json",
        "log": "automation_log.jsonl",
        "csv": "convenience_fees.csv",
    },
    "theatre": {
        "cities": ["delhi", "mumbai", "bengaluru", "hyderabad", "pune", "chennai", "kolkata", "ahmedabad"],
        "listings": ["plays"],
        "source": "api",
        "processed": "processed_theatre.json",
        "log": "automation_log_theatre.jsonl",
        "csv": "theatre_fees.csv",
    },
    "gigs": {
        "cities": ["delhi", "mumbai", "bengaluru", "hyderabad", "goa"],
        "listings": ["club-gigs", "music-shows"],
        "source": "api",
        "processed": "processed_gigs.json",
        "log": "automation_log_gigs.jsonl",
        "csv": "convenience_fees_gigs.csv",
    },
}
JOB = os.environ.get("BMS_JOB", "navratri").lower()
if JOB not in JOBS:
    raise SystemExit(f"Unknown BMS_JOB={JOB!r}; expected one of {list(JOBS)}")
_JOB = JOBS[JOB]
LISTING_SOURCE = _JOB.get("source", "dom")
TARGET_CITIES = _JOB["cities"]
NAVRATRI_CITIES = TARGET_CITIES  # legacy name still used by helper scripts
LISTING_TARGETS = [
    (city, listing, f"https://in.bookmyshow.com/explore/{listing}-{city}")
    for city in TARGET_CITIES
    for listing in _JOB["listings"]
]
# BMS listing pages recommend events from other cities too, so an event
# found via one city's listing page can actually be venued elsewhere. Each
# event's own page <title> states its real city (e.g. "...Tickets Pune -
# BookMyShow"), unlike the noisy footer that lists every city's link
# regardless of the current event. Used to skip events outside the targets.
CITY_TITLE_ALIASES = {
    "ahmedabad": ["Ahmedabad"],
    "delhi": ["Delhi", "Delhi-NCR", "New Delhi", "Gurugram", "Gurgaon", "Noida",
              "Greater Noida", "Ghaziabad", "Faridabad"],
    "mumbai": ["Mumbai", "Navi Mumbai", "Thane"],
    "bengaluru": ["Bengaluru", "Bangalore"],
    "jaipur": ["Jaipur"],
    "lucknow": ["Lucknow"],
    "chandigarh": ["Chandigarh"],
    "hyderabad": ["Hyderabad", "Secunderabad"],
    "pune": ["Pune", "Pimpri", "Chinchwad"],
    "chennai": ["Chennai"],
    "kolkata": ["Kolkata", "Calcutta"],
    "goa": ["Goa", "Panaji", "Panjim", "Calangute", "Baga", "Anjuna", "Vagator",
            "Candolim", "Assagao", "Morjim", "Arpora", "Siolim"],
}
MAX_EVENTS = 5000        # safety cap only; must stay far above the real total so nothing is silently dropped
MIN_DELAY, MAX_DELAY = 2.0, 4.0   # seconds between actions
CONTACT_EMAIL = "jashdoshi279@gmail.com"

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PROCESSED_FILE = os.path.join(SCRIPT_DIR, _JOB["processed"])
LOG_FILE = os.path.join(SCRIPT_DIR, _JOB["log"])
EXTENSION_DIR = os.path.join(SCRIPT_DIR, "extension")
CI_PROFILE_DIR = os.path.join(SCRIPT_DIR, "ci_profile")
RESULTS_CSV = os.path.join(SCRIPT_DIR, _JOB["csv"])

# GitHub Actions (and most CI systems) set CI=true automatically. Locally,
# this stays unset, so nothing changes for the existing interactive
# workflow (launch Chrome yourself, connect over CDP). In CI, there's no
# pre-launched Chrome to attach to, so we launch our own persistent context
# with the extension loaded instead.
IS_CI = os.environ.get("CI", "").lower() in ("1", "true", "yes")

CSV_COLUMNS = [
    "capturedAt", "eventName", "listing", "eventTag", "city", "venueCity", "venueName", "showDateTime",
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


CARD_META = {}  # event url -> {"name", "venue", "tag"} from the listing feed


def _card_text(card, i):
    try:
        return card["text"][i]["components"][0]["text"]
    except (KeyError, IndexError, TypeError):
        return None


def _cards_from_feed(payload):
    cards = []
    for widget in payload.get("listings", []):
        for card in widget.get("cards", []):
            url = card.get("ctaUrl")
            if url and re.search(r"ET\w+$", url, re.IGNORECASE):
                cards.append({
                    "url": url,
                    "name": _card_text(card, 0),
                    "venue": _card_text(card, 1),
                    "tag": _card_text(card, 2),
                })
    return cards


def collect_listing_via_api(page, listing_url, limit, max_pages=80):
    """Read a category listing straight from the explore feed the page itself
    uses (/api/explore/v1/discover/<category>-<city>), instead of scraping
    every event link in the page DOM. The DOM also contains recommendation
    carousels full of unrelated events (circus festivals, exhibitions...),
    and only renders the first chunk of the real list. The feed holds just
    the real list, paged by a server-side cursor: each call carrying its
    scrollId returns the next page, until it returns nothing new.
    Returns None if the feed couldn't be read (caller falls back to DOM)."""
    seen_req = {}

    def on_request(r):
        if "/api/explore/v1/discover/" in r.url and "url" not in seen_req:
            seen_req["url"] = r.url
            seen_req["headers"] = {
                k: v for k, v in r.headers.items()
                if k.lower() not in ("host", "content-length", "cookie", "connection")
            }

    page.on("request", on_request)
    try:
        for attempt in range(3):
            try:
                page.goto(listing_url, wait_until="load", timeout=30000)
                break
            except PWTimeout:
                if attempt == 2:
                    return None
                page.wait_for_timeout(2000)
        for _ in range(20):
            if "url" in seen_req:
                break
            page.wait_for_timeout(500)
        if "url" not in seen_req:
            # A hard load of a listing no longer fires the feed call (the page is server-rendered with just
            # the first ~20 events); it fires when the listing is reached by client-side navigation from the
            # city's home page. Do exactly that.
            slug = listing_url.rsplit("/explore/", 1)[1]
            home = "https://in.bookmyshow.com/explore/home/" + slug.rsplit("-", 1)[1]
            try:
                page.goto(home, wait_until="load", timeout=30000)
                page.wait_for_timeout(1500)
                page.locator(f"a[href*='explore/{slug}']").first.click(timeout=8000)
            except Exception:
                return None
            for _ in range(30):
                if "url" in seen_req:
                    break
                page.wait_for_timeout(500)
        if "url" not in seen_req:
            return None
    finally:
        page.remove_listener("request", on_request)

    base, headers = seen_req["url"], seen_req["headers"]

    def fetch_json(url):
        res = page.evaluate(
            """async ([u, h]) => {
                const r = await fetch(u, {credentials: 'include', headers: h});
                return {status: r.status, body: await r.text()};
            }""",
            [url, headers],
        )
        if res["status"] != 200:
            return None
        try:
            return json.loads(res["body"])
        except json.JSONDecodeError:
            return None

    first = fetch_json(base)
    if first is None:
        return None
    urls, meta = [], {}

    def absorb(payload):
        added = 0
        for c in _cards_from_feed(payload):
            if c["url"] not in meta:
                meta[c["url"]] = c
                urls.append(c["url"])
                added += 1
        return added

    absorb(first)
    sid = first.get("scrollId")
    empty_streak = 0
    for _ in range(max_pages):
        if not sid or len(urls) >= limit:
            break
        pace()
        nxt = fetch_json(f"{base}&scrollId={sid}")
        if nxt is None or absorb(nxt) == 0:
            empty_streak += 1
            if empty_streak >= 2:
                break
        else:
            empty_streak = 0
    CARD_META.update(meta)
    return urls[:limit]


def collect_event_links(page, listing_url, limit=15, source="dom"):
    if source == "api":
        links = collect_listing_via_api(page, listing_url, limit)
        if links is not None:
            return links
        print(f"  (listing) feed unavailable for {listing_url}; falling back to page scraping")
    return _collect_links_from_dom(page, listing_url, limit)


def _collect_links_from_dom(page, listing_url, limit=15):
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

    collect_js = """(limit) => {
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
    }"""
    # Some listings (e.g. club-gigs) lazy-load more events as you scroll.
    # Keep scrolling until the link count stops growing for 3 rounds in a row.
    prev, stable = -1, 0
    for _ in range(40):
        count = len(page.evaluate(collect_js, limit))
        if count == prev:
            stable += 1
            if stable >= 3:
                break
        else:
            stable = 0
        prev = count
        page.mouse.wheel(0, 5000)
        page.wait_for_timeout(1000)
    return page.evaluate(collect_js, limit)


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


def classify_booking_page(page):
    """After clicking Book Now, decide what kind of flow we landed in:
    "queue"  - BMS's virtual waiting room (queueing.bookmyshow.com), which
               exists specifically to stop automation on high-demand shows;
               we never try to get past it.
    "canvas" - a canvas seat map (URL path contains "...canvas", e.g.
               seatscanvas / aerialcanvas, or a <canvas> element on page).
    "other"  - ordinary ticket/date/pass pages (general admission)."""
    # Book Now navigates client-side, so the URL can still be the event page
    # for a second or two. Judging too early used to file seat-map events
    # as "no date step". Poll until the URL shows a recognisable step.
    for _ in range(20):
        low = page.url.lower()
        if "queueing.bookmyshow.com" in low:
            return "queue"
        if "canvas" in low:
            return "canvas"
        if any(m in low for m in ("/ticket/", "/date-time", "/multiday-pass",
                                  "/venue", "/ticket-options", "/seat-layout")):
            return "other"
        page.wait_for_timeout(500)
    if page.evaluate("document.querySelectorAll('canvas').length > 0"):
        return "canvas"
    return "other"


def is_seated(page):
    return classify_booking_page(page) == "canvas"


class NoTargetVenue(Exception):
    """A multi-venue event whose every venue is in a non-target city."""


def select_first_venue_if_present(page):
    """Multi-venue events open on a "Venue" step: one card per venue
    ("<venue>: <City>" / "Starting from <date>" / "Know more"). Click the
    first venue in one of our target cities. Returns True if a venue was
    clicked, False if this isn't a venue step. Raises NoTargetVenue if the
    venues are all plainly in other cities."""
    if not re.search(r"/venue(/|\?|$)", page.url.lower()):
        return False
    page.wait_for_timeout(800)
    venues = page.evaluate(
        """() => {
            const leaves = [];
            document.querySelectorAll('body *').forEach(el => {
                if (el.children.length > 0) return;
                const t = (el.textContent || '').trim();
                if (t && t.length < 120) leaves.push(t);
            });
            const out = [];
            for (let i = 0; i < leaves.length - 1; i++) {
                const t = leaves[i], nxt = leaves.slice(i + 1, i + 3).join(' ');
                if (t.includes(':') && !t.includes('|') && /starting from|\\d{1,2}\\s[A-Za-z]{3}\\s\\d{4}/i.test(nxt)) out.push(t);
            }
            return out;
        }"""
    )
    if not venues:
        return False
    target = [v for v in venues if bucket_for_name(v)]
    if target:
        chosen = target[0]
    elif all(card_is_other_city(v) for v in venues):
        raise NoTargetVenue(", ".join(venues[:4]))
    else:
        chosen = venues[0]
    try:
        page.get_by_text(chosen, exact=True).first.click(timeout=5000)
    except PWTimeout:
        return False
    page.wait_for_timeout(2000)
    return True


def select_first_date_and_proceed(page):
    # Multi-venue events start on a Venue step; pick a venue first.
    select_first_venue_if_present(page)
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
    # Some events add a "Select Time" step after the date: Proceed stays disabled until a slot is chosen.
    page.wait_for_timeout(800)
    if re.search(r"select time", page.evaluate("document.body.innerText"), re.IGNORECASE):
        slot = page.evaluate(
            """() => {
                const el = Array.from(document.querySelectorAll('div, button, span')).find(e =>
                    e.children.length === 0 && /^\\d{1,2}:\\d{2}\\s?(AM|PM)$/i.test((e.textContent || '').trim()));
                return el ? el.textContent.trim() : null;
            }"""
        )
        if slot:
            try:
                page.get_by_text(slot, exact=True).first.click(timeout=5000)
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


def proceed_until_order_summary(page, category, max_steps=7):
    """Keep clicking Proceed/Continue through however many intermediate
    steps this particular event has (Ticket -> [Ticket Mode] -> Review).
    Re-stamp the category hint each loop: BMS's SPA route changes shouldn't
    clear the DOM attribute, but re-asserting it is cheap insurance against
    any full navigation happening mid-flow."""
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


def add_category_and_proceed(page, index, category, max_steps=6):
    if not add_category_by_index(page, index):
        return False
    set_category_hint(page, category)
    pace()
    return proceed_until_order_summary(page, category, max_steps)


# ---------------------------------------------------------------------------
# Seat-map (canvas) events
# ---------------------------------------------------------------------------
# Flow: "How many people?" popup -> price-category list + WebGL seat map ->
# click a category (its seats light up, all others grey out) -> click one lit
# seat -> "Proceed" appears -> Ticket Mode -> order-summary. The map is WebGL,
# so its pixels can't be read directly; instead a screenshot of the map is
# decoded in-page and the densest coloured spot is clicked.

_SEAT_QTY_JS = """(qty) => {
    const h = Array.from(document.querySelectorAll('*')).find(e => e.children.length === 0 && /how many people/i.test(e.textContent || ''));
    if (!h) return null;
    let m = h;
    for (let i = 0; i < 8 && m; i++) { m = m.parentElement; if (m && m.querySelectorAll('*').length > 15) break; }
    const el = Array.from(m.querySelectorAll('*')).find(e => e.children.length === 0 && e.textContent.trim() === String(qty));
    if (!el) return null;
    const r = el.getBoundingClientRect();
    return {x: r.x + r.width / 2, y: r.y + r.height / 2};
}"""

_SEAT_TIER_JS = """(label) => {
    const els = Array.from(document.querySelectorAll('div, span')).filter(e => e.children.length === 0 && (e.textContent || '').trim() === label);
    const pick = els.find(e => e.getBoundingClientRect().x < window.innerWidth * 0.5) || els[0];
    if (!pick) return null;
    const r = pick.getBoundingClientRect();
    return {x: r.x + r.width / 2, y: r.y + r.height / 2};
}"""

_SEAT_FIND_JS = """async ([b64, cssW]) => {
    const img = new Image(); img.src = 'data:image/png;base64,' + b64; await img.decode();
    const c = document.createElement('canvas'); c.width = img.width; c.height = img.height;
    const ctx = c.getContext('2d'); ctx.drawImage(img, 0, 0);
    const d = ctx.getImageData(0, 0, c.width, c.height).data;
    const scale = img.width / cssW, W = c.width, H = c.height;
    const lum = (i) => 0.299 * d[i] + 0.587 * d[i + 1] + 0.114 * d[i + 2];
    const colored = new Uint8Array(W * H), dark = new Uint8Array(W * H);
    for (let y = 0; y < H; y++) for (let x = 0; x < W; x++) {
        const i = (y * W + x) * 4, r = d[i], g = d[i + 1], b = d[i + 2];
        const mx = Math.max(r, g, b), mn = Math.min(r, g, b);
        if (lum(i) < 110) dark[y * W + x] = 1;
        if (mx > 0 && (mx - mn) / mx > 0.22 && lum(i) > 90) colored[y * W + x] = 1;
    }
    // densest coloured windows, skipping any touching dark overlays
    // (the zoom mini-map and its red frame)
    const S = Math.max(8, Math.round(14 * scale)), cand = [];
    for (let y = 0; y + S <= H; y += S >> 1) for (let x = 0; x + S <= W; x += S >> 1) {
        let cc = 0, dd = 0, sx = 0, sy = 0;
        for (let yy = y; yy < y + S; yy++) for (let xx = x; xx < x + S; xx++) {
            if (colored[yy * W + xx]) { cc++; sx += xx; sy += yy; }
            if (dark[yy * W + xx]) dd++;
        }
        if (cc > 6 && dd < 4) cand.push({score: cc, x: sx / cc / scale, y: sy / cc / scale});
    }
    cand.sort((a, b) => b.score - a.score);
    return cand.slice(0, 40);
}"""


def seat_page_bounced(page):
    """BookMyShow rate-limits its seat-layout endpoint (HTTP 429); when that
    happens the seat page opens briefly and then sends the tab back to the
    plain event page. Detect that so callers can back off and retry."""
    try:
        txt = page.evaluate("document.body.innerText")
    except Exception:
        return False
    return "canvas" not in page.url.lower() and bool(re.search(r"About The Event", txt))


def seat_wait_ready(page, timeout_ms=15000):
    """The seat page renders late (it can be blank for several seconds).
    Wait until the quantity popup, a tier list, or the seat prompt is there.
    Returns False on timeout or if the page bounced back (rate limit)."""
    waited = 0
    while waited < timeout_ms:
        txt = page.evaluate("document.body.innerText")
        if re.search(r"how many people|more seat|\(₹\s?[\d,]+(?:\.\d+)?\)", txt, re.IGNORECASE):
            return True
        if seat_page_bounced(page):
            return False
        page.wait_for_timeout(500)
        waited += 500
    return False


def seat_choose_quantity(page, qty=1):
    """Pick the quantity in the "How many people?" popup if it is showing,
    and confirm the popup actually closed. Returns True if it was handled."""
    if not seat_wait_ready(page):
        return False
    handled = False
    for _ in range(3):
        if not re.search(r"how many people", page.evaluate("document.body.innerText"), re.IGNORECASE):
            return handled
        box = page.evaluate(_SEAT_QTY_JS, qty)
        if not box:
            page.wait_for_timeout(700)
            continue
        page.mouse.click(box["x"], box["y"])
        handled = True
        page.wait_for_timeout(1500)
    return handled


def seat_read_tiers(page):
    """Price tiers on a seat page, cheapest first: [(price, [labels...])].
    Read from lines like "Category 6 (₹499.00)" / "Row F to L (₹150.00)"."""
    tiers = {}
    for line in page.evaluate("document.body.innerText").split("\n"):
        m = re.match(r"^(.*?)\s*\(₹\s?([\d,]+(?:\.\d+)?)\)\s*$", line.strip())
        if m:
            tiers.setdefault(float(m.group(2).replace(",", "")), []).append(m.group(1).strip() or "?")
    return [(p, tiers[p]) for p in sorted(tiers)]


def seat_select_tier(page, price):
    """Click a tier's price header in the left panel; its seats light up."""
    for _ in range(4):
        for label in dict.fromkeys([f"{price:g}", str(int(price)), f"{price:.2f}"]):
            box = page.evaluate(_SEAT_TIER_JS, label)
            if box:
                page.mouse.click(box["x"], box["y"])
                page.wait_for_timeout(1500)
                return True
        page.wait_for_timeout(1000)  # tier list may still be rendering
    return False


def _seat_selection_complete(page):
    """True only when seats are really chosen: the page no longer asks for
    more, the quantity popup is gone, and the footer shows "<n> seats"."""
    txt = page.evaluate("document.body.innerText")
    if re.search(r"\bmore seat|how many people", txt, re.IGNORECASE):
        return False
    return bool(re.search(r"\b\d+\s+seats?\b", txt, re.IGNORECASE))


def seat_pick_seats(page, max_clicks=14):
    """Click lit seats on the map until the page stops asking for more.
    Returns True once the seat requirement is satisfied."""
    import base64
    if _seat_selection_complete(page):
        return True
    clicked = []
    for _ in range(3):  # re-scan: the map re-renders as seats get selected
        rect = page.evaluate(
            """() => {
                const cs = Array.from(document.querySelectorAll('canvas')).map(c => c.getBoundingClientRect());
                cs.sort((a, b) => b.width * b.height - a.width * a.height);
                const r = cs[0];
                return r ? {x: r.x, y: r.y, w: r.width, h: r.height} : null;
            }"""
        )
        if not rect or rect["w"] < 50 or rect["h"] < 50:
            return False
        png = page.screenshot(clip={"x": rect["x"], "y": rect["y"], "width": rect["w"], "height": rect["h"]})
        cands = page.evaluate(_SEAT_FIND_JS, [base64.b64encode(png).decode(), rect["w"]])
        for c in cands:
            cx, cy = rect["x"] + c["x"], rect["y"] + c["y"]
            if any(abs(cx - px) < 9 and abs(cy - py) < 9 for px, py in clicked):
                continue  # clicking a chosen seat again would deselect it
            page.mouse.click(cx, cy)
            clicked.append((cx, cy))
            page.wait_for_timeout(800)
            if _seat_selection_complete(page):
                return True
            if len(clicked) >= max_clicks:
                return False
    return _seat_selection_complete(page)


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


class BrowserGone(Exception):
    """Chrome was closed or crashed mid-run."""


def _browser_is_gone(exc):
    msg = str(exc)
    return any(s in msg for s in (
        "has been closed", "Failed to open a new tab", "Target closed",
        "Browser closed", "Connection closed",
    ))


def set_listing_hint(page, listing):
    """Stamp which listing (e.g. "club-gigs", "music-shows", "navratri") the
    event was discovered through, same mechanism as the city/category hints."""
    try:
        page.evaluate(
            "(l) => { document.documentElement.dataset.bmsListingHint = l; }",
            listing,
        )
    except Exception:
        pass


def _title_city_segment(title):
    """BMS titles look like "<event> ... Tickets <City> - BookMyShow". Prefer
    that segment so an event *named* after another city (e.g. "Anyma
    presents Aeden Mumbai" listed under Delhi) is judged by where it is
    actually venued; fall back to the whole title for older formats."""
    m = re.search(r"Tickets\s+(.+?)\s+-\s+BookMyShow", title, re.IGNORECASE)
    return m.group(1) if m else title


def event_title_matches_city(page, city):
    """True only if this event's own page <title> explicitly names the
    given city (or one of its aliases, e.g. "Bangalore" for bengaluru)."""
    segment = _title_city_segment(page.title())
    aliases = CITY_TITLE_ALIASES.get(city, [city])
    return any(re.search(rf"\b{re.escape(a)}\b", segment, re.IGNORECASE) for a in aliases)


def resolve_event_city(page, preferred_city):
    """Which of our target cities this event is really in, or None if it
    isn't in any of them. BMS listing pages cross-recommend events from
    other cities, so the listing we found it on is only a hint: an event
    that turns up on Delhi's page but is venued in Mumbai is still a valid
    target (Mumbai is on the list) and gets labelled Mumbai, whereas one
    venued in Pune matches nothing and is skipped."""
    if preferred_city and event_title_matches_city(page, preferred_city):
        return preferred_city
    for c in TARGET_CITIES:
        if event_title_matches_city(page, c):
            return c
    return None


# Major cities that are NOT scrape targets. National tours (e.g. a concert
# tour with one stop per city) show up in every city's feed; when the feed
# card's venue line plainly names one of these, there's no need to open the
# event at all. Anything not clearly one of these is still opened and judged
# by the venue line on its booking page.
OTHER_CITY_WORDS = [
    "Pune", "Kolkata", "Chennai", "Ahmedabad", "Jaipur", "Lucknow", "Indore",
    "Chandigarh", "Guwahati", "Bhubaneswar", "Kochi", "Coimbatore", "Nagpur",
    "Surat", "Vadodara", "Bhopal", "Patna", "Ranchi", "Dehradun", "Shillong",
    "Visakhapatnam", "Mysuru", "Mysore", "Mangaluru", "Thiruvananthapuram",
    "Ludhiana", "Amritsar", "Kanpur", "Varanasi", "Raipur", "Nashik", "Rajkot",
    "Udaipur", "Jodhpur", "Madurai", "Vijayawada", "Hubballi", "Gandhinagar",
    "Siliguri", "Imphal", "Gangtok", "Mohali", "Panchkula", "Jamshedpur",
]


def card_is_other_city(venue_text):
    if not venue_text or bucket_for_name(venue_text):
        return False
    return any(re.search(rf"\b{re.escape(w)}\b", venue_text, re.IGNORECASE)
               for w in OTHER_CITY_WORDS)


def bucket_for_name(name):
    """Map a venue-city string (e.g. "Gurugram") to one of our target
    market buckets (e.g. "delhi"), or None if it isn't in any of them."""
    if not name:
        return None
    for c in TARGET_CITIES:
        for a in CITY_TITLE_ALIASES.get(c, [c]):
            if re.search(rf"\b{re.escape(a)}\b", name, re.IGNORECASE):
                return c
    return None


def read_venue_city(page):
    """The city of the venue actually being booked, read off the booking
    page header, e.g. "21 Shots - Skybar & Brewery: Gurugram | Sat, 10 Oct,
    2026 | 08:30 PM" -> "Gurugram". More reliable than the page <title>,
    which for some events names a different city than the venue's.
    Returns None if no venue line can be found."""
    return page.evaluate(
        """() => {
            const leaves = [];
            document.querySelectorAll('body *').forEach(el => {
                if (el.children.length > 0) return;
                const t = (el.textContent || '').trim();
                if (t && t.length < 160) leaves.push(t);
            });
            const cityOf = (s) => {
                const m = s.match(/:\\s*([^:|]+)$/);
                return m ? m[1].trim() : null;
            };
            // 1) "<venue>: <City> | <date> | <time>" header line
            for (const t of leaves) {
                if ((t.match(/\\|/g) || []).length >= 1 && /\\d{1,2}:\\d{2}\\s?(AM|PM)/i.test(t)) {
                    const c = cityOf(t.split('|')[0].trim());
                    if (c) return c;
                }
            }
            // 2) a bare "<venue>: <City>" line right after the step breadcrumb
            const i = leaves.findIndex(t => /^review\\s*&\\s*proceed/i.test(t));
            if (i >= 0) {
                for (const t of leaves.slice(i + 1, i + 4)) {
                    const c = cityOf(t);
                    if (c) return c;
                }
            }
            return null;
        }"""
    )


def set_tag_hint(page, tag):
    """Stamp the event's type label from the listing feed (e.g. "Club Gigs",
    "Concerts", "Music Festivals", "Open Mic") for content.js to record."""
    try:
        page.evaluate(
            "(t) => { document.documentElement.dataset.bmsTagHint = t; }",
            tag,
        )
    except Exception:
        pass


def decide_city(venue_city_name, title, title_city, listing_city):
    """Which target market an event belongs to, or None to skip it.
    1) the venue line, if it names a target city (Gurugram -> delhi);
    2) else the page title's city;
    3) else it's an unfamiliar locality (Borivali, Chembur, Kalyan, ...):
       trust the city listing it was discovered on, unless the venue or
       title plainly names some other major city (e.g. Pune)."""
    bucket = bucket_for_name(venue_city_name)
    if bucket:
        return bucket
    if title_city:
        return title_city
    blob = f"{venue_city_name or ''} {title or ''}"
    if any(re.search(rf"\b{re.escape(w)}\b", blob, re.IGNORECASE) for w in OTHER_CITY_WORDS):
        return None
    return listing_city or None


SEAT_BACKOFF_SECONDS = ()   # no rapid in-event retries: retrying while rate-limited prolongs the block
SEAT_MIN_GAP = 90           # min seconds between seat-page loads
SEAT_QUIET_WAIT = 20 * 60   # when rate-limited: make no requests at all for this long
SEAT_MAX_QUIET_WAITS = 3    # then give up for this run (progress is kept for the next run)
SEAT_PHASE = [False]        # seat-map events are deferred until the final, slow phase
_last_seat_load = [0.0]


def seat_throttle():
    """BookMyShow rate-limits its seat-layout endpoint, so space seat-page
    loads out. Call before every navigation that can open a seat page."""
    gap = time.time() - _last_seat_load[0]
    if gap < SEAT_MIN_GAP:
        time.sleep(SEAT_MIN_GAP - gap)
    _last_seat_load[0] = time.time()


def _open_seat_page(page, event_url, city, listing, tag):
    """Fresh navigation event page -> Book Now -> seat page. Returns "ok" or
    a failure reason string."""
    seat_throttle()
    page.goto(event_url, wait_until="load")
    set_city_hint(page, city)
    set_listing_hint(page, listing)
    set_tag_hint(page, tag)
    pace()
    if not click_book_now(page):
        return "fail_book_now"
    pace()
    kind = classify_booking_page(page)
    if kind == "other":
        # a venue/date step can sit in front of the seat map
        try:
            if select_first_date_and_proceed(page):
                kind = classify_booking_page(page)
        except NoTargetVenue:
            return "fail_venue"
    return "ok" if kind == "canvas" else "fail_not_canvas"


def _seat_attempt(page, event_url, city, listing, tag, price, cat, reuse_page):
    """One try at: open seat page (unless reusing) -> quantity 1 -> tier ->
    seat -> Proceed ... -> order-summary. Returns (ok, reason)."""
    if not reuse_page:
        status = _open_seat_page(page, event_url, city, listing, tag)
        if status != "ok":
            return False, status
    seat_choose_quantity(page, 1)
    if seat_page_bounced(page):
        return False, "rate_limited"
    if not seat_select_tier(page, price):
        return False, ("rate_limited" if seat_page_bounced(page) else "fail_tier")
    if not seat_pick_seats(page):
        return False, "fail_seat"
    set_category_hint(page, cat)
    if proceed_until_order_summary(page, cat):
        return True, ""
    return False, "fail_order_summary"


def scrape_seated_event(page, event_url, entry, city, listing, tag, title_city):
    """Seat-map event: scrape the cheapest and the priciest price tier, same
    rule as general-admission events. `page` is already on the seat page.
    Sets entry["status"]; never pays."""
    tiers = []
    for attempt in range(len(SEAT_BACKOFF_SECONDS) + 1):
        seat_choose_quantity(page, 1)
        tiers = seat_read_tiers(page)
        if tiers or not seat_page_bounced(page):
            break
        if attempt == len(SEAT_BACKOFF_SECONDS):
            break
        wait = SEAT_BACKOFF_SECONDS[attempt]
        print(f"  seat endpoint rate-limited (HTTP 429) - backing off {wait}s")
        time.sleep(wait)
        if _open_seat_page(page, event_url, city, listing, tag) != "ok":
            break
    if not tiers:
        reason = "rate_limited" if seat_page_bounced(page) else "no_tiers"
        print(f"  seat page shows no price tiers ({reason}) - skipping for now")
        entry["status"] = "skipped_seat_" + reason
        log_event({"event_url": event_url, "status": entry["status"]})
        return

    venue_city_name = read_venue_city(page)
    final_city = decide_city(venue_city_name, page.title(), title_city, city)
    entry["venue_city"] = venue_city_name
    if final_city is None:
        print(f"  venue city {venue_city_name!r} is not in any target city - skipping")
        entry["status"] = "skipped_wrong_city"
        log_event({"event_url": event_url, "status": "skipped_wrong_city",
                   "venue_city": venue_city_name, "title": page.title()})
        return
    city = final_city
    entry["city"] = city
    print(f"  venue city: {venue_city_name!r} -> market: {city}")

    chosen = [tiers[0]] if len(tiers) == 1 else [tiers[0], tiers[-1]]
    print("  seat tiers:", [(p, l[:2]) for p, l in tiers])
    print("  scraping only cheapest+priciest:", [(p, l[0]) for p, l in chosen])

    set_city_hint(page, city)
    all_ok = True
    for n, (price, labels) in enumerate(chosen):
        cat = f"{labels[0]} (₹{price:g})"
        if entry["categories"].get(cat) == "ok":
            print(f"  [{cat}] already captured, skipping")
            continue
        ok, reason = False, ""
        for attempt in range(len(SEAT_BACKOFF_SECONDS) + 1):
            # The first tier reuses the seat page we already have open (the
            # seat endpoint is rate-limited, so every extra load counts).
            ok, reason = _seat_attempt(page, event_url, city, listing, tag,
                                       price, cat, reuse_page=(n == 0 and attempt == 0))
            if reason != "rate_limited" or attempt == len(SEAT_BACKOFF_SECONDS):
                break
            wait = SEAT_BACKOFF_SECONDS[attempt]
            print(f"  seat endpoint rate-limited (HTTP 429) - backing off {wait}s")
            time.sleep(wait)
        print(f"  [{cat}] reached order-summary: {ok}" + (f" ({reason})" if reason else ""))
        entry["categories"][cat] = "ok" if ok else reason
        all_ok = all_ok and ok
        log_event({"event_url": event_url, "category": cat, "reached_order_summary": ok,
                   **({"reason": reason} if reason else {})})
        pace()
    entry["status"] = "done" if all_ok else "partial"


def process_event(context, event_url, processed, city="", listing="", tag="",
                  check_category=False):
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

        # The page <title> is only a provisional guess at the market (BMS
        # titles sometimes name a different city than the venue's), so it
        # no longer causes skips by itself - the venue line read off the
        # booking page, below, makes the real decision.
        if check_category:
            # Event titles carry BMS's own category, e.g. "<name> music-shows
            # Event Tickets Delhi-NCR - BookMyShow". Recommendation widgets on
            # a listing page also surface unrelated events (circus festivals,
            # design shows...), which don't carry a music category.
            low_title = page.title().lower()
            if not any(k in low_title for k in ("music-shows", "club-gigs", "music-festivals", "concerts")):
                print(f"  not a music-shows/club-gigs event (title {page.title()!r}) - skipping")
                entry["status"] = "skipped_off_category"
                log_event({"event_url": event_url, "status": "skipped_off_category", "title": page.title()})
                return

        title_city = resolve_event_city(page, city)
        city = title_city or city

        set_city_hint(page, city)
        set_listing_hint(page, listing)
        set_tag_hint(page, tag)
        pace()

        # Don't let a seat-map event's Book Now land too soon after the
        # previous seat page load (the seat endpoint is rate-limited).
        since_seat = time.time() - _last_seat_load[0]
        if since_seat < SEAT_MIN_GAP:
            time.sleep(SEAT_MIN_GAP - since_seat)

        if not click_book_now(page):
            print("  no Book Now button found, skipping")
            entry["status"] = "skipped_no_book_now"
            log_event({"event_url": event_url, "status": "skipped_no_book_now"})
            return

        pace()

        kind = classify_booking_page(page)
        if kind == "queue":
            print("  landed in BMS virtual queue (queueing.bookmyshow.com) - skipping, never automate past it")
            entry["status"] = "skipped_queue"
            log_event({"event_url": event_url, "status": "skipped_queue"})
            return
        if kind == "canvas":
            _last_seat_load[0] = time.time()
            if not SEAT_PHASE[0]:
                print("  SEATED event (canvas seat map) - deferred to the slow seat phase")
                entry["status"] = "deferred_seat"
                log_event({"event_url": event_url, "status": "deferred_seat"})
                return
            print("  SEATED event (canvas seat map) - selecting seats")
            scrape_seated_event(page, event_url, entry, city, listing, tag, title_city)
            return

        try:
            date_ok = select_first_date_and_proceed(page)
        except NoTargetVenue as e:
            print(f"  every venue is in a non-target city ({e}) - skipping")
            entry["status"] = "skipped_wrong_city"
            log_event({"event_url": event_url, "status": "skipped_wrong_city", "venues": str(e)})
            return
        if not date_ok:
            print("  could not select date / proceed, skipping")
            entry["status"] = "skipped_no_date"
            log_event({"event_url": event_url, "status": "skipped_no_date"})
            return

        # Decide the real market from the venue line on the booking page.
        # Venue wins when it names a target city; otherwise fall back to
        # the title's guess; skip only if neither places it in a target.
        venue_city_name = read_venue_city(page)
        final_city = decide_city(venue_city_name, page.title(), title_city, city)
        entry["venue_city"] = venue_city_name
        if final_city is None:
            print(f"  venue city {venue_city_name!r} is not in any target city - skipping (BMS cross-recommended it)")
            entry["status"] = "skipped_wrong_city"
            log_event({"event_url": event_url, "status": "skipped_wrong_city",
                       "venue_city": venue_city_name, "title": page.title()})
            return
        city = final_city
        entry["city"] = city
        set_city_hint(page, city)
        print(f"  venue city: {venue_city_name!r} -> market: {city}")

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
            set_listing_hint(page, listing)
            set_tag_hint(page, tag)
            pace()
            if not click_book_now(page):
                entry["categories"][cat] = "fail_book_now"
                all_ok = False
                log_event({"event_url": event_url, "category": cat, "reached_order_summary": False, "reason": "fail_book_now"})
                continue
            pace()
            if classify_booking_page(page) != "other":
                entry["categories"][cat] = "fail_seated"
                all_ok = False
                log_event({"event_url": event_url, "category": cat, "reached_order_summary": False, "reason": "fail_seated_or_queue"})
                continue
            try:
                date_ok = select_first_date_and_proceed(page)
            except NoTargetVenue:
                date_ok = False
            if not date_ok:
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
        if _browser_is_gone(e):
            # Chrome was closed/crashed: don't mark this event as failed, and
            # stop the whole run (main() catches this) instead of poisoning
            # every remaining event with a bogus "error".
            raise BrowserGone(str(e))
        print("  ERROR:", e)
        entry["status"] = "error"
        log_event({"event_url": event_url, "status": "error", "error": str(e)})
    finally:
        try:
            page.close()
        except Exception:
            pass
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
        url_to_listing = {}
        api_links = set()
        dom_candidates = set()
        for city, listing, listing_url in LISTING_TARGETS:
            try:
                links = collect_event_links(page, listing_url, limit=MAX_EVENTS, source=LISTING_SOURCE)
            except Exception as e:
                print(f"  (listing) error on {listing_url}: {e}, skipping")
                links = []
            from collections import Counter as _Counter
            tags = _Counter((CARD_META.get(l, {}).get("tag") or "?") for l in links)
            print(f"  (listing) {listing}/{city}: {len(links)} event link(s)"
                  + (f"  tags={dict(tags)}" if LISTING_SOURCE == "api" else ""))
            if LISTING_SOURCE == "api":
                api_links.update(links)
                # Events visible on the page but absent from the feed: keep
                # only if their own page title confirms a music category
                # (checked in process_event via check_category).
                try:
                    dom_links = _collect_links_from_dom(page, listing_url, limit=MAX_EVENTS)
                except Exception as e:
                    print(f"  (listing) DOM supplement failed for {listing_url}: {e}")
                    dom_links = []
                extra = [l for l in dom_links if l not in api_links]
                dom_candidates.update(extra)
                links = links + extra
                print(f"    + {len(extra)} page-only event(s) to category-check")
            for link in links:
                url_to_city.setdefault(link, city)  # first-seen listing wins as the hint
                url_to_listing.setdefault(link, listing)
            all_links.extend(links)
        all_links = list(dict.fromkeys(all_links))[:MAX_EVENTS]
        print("Events found across all listings:", len(all_links))

        to_process = [
            link for link in all_links
            if processed.get(link, {}).get("status") not in ("done", "skipped_off_category")
        ]
        skipped_already_done = len(all_links) - len(to_process)
        if skipped_already_done:
            print(f"Already fully captured earlier, skipping: {skipped_already_done}")

        if LISTING_SOURCE == "api":
            kept, pre_skipped = [], 0
            for l in to_process:
                venue = CARD_META.get(l, {}).get("venue")
                if card_is_other_city(venue):
                    processed[l] = {"status": "skipped_wrong_city", "categories": {},
                                    "venue_city": venue}
                    log_event({"event_url": l, "status": "skipped_wrong_city",
                               "venue_city": venue, "reason": "feed card venue in non-target city"})
                    pre_skipped += 1
                else:
                    kept.append(l)
            to_process = kept
            save_processed(processed)
            if pre_skipped:
                print(f"Skipped without opening (venue plainly in a non-target city): {pre_skipped}")
        print("Events to process this run:", len(to_process))

        def run_one(link, label):
            print(f"\n[{label}]", end="")
            try:
                process_event(
                    context, link, processed,
                    city=url_to_city.get(link, ""),
                    listing=url_to_listing.get(link, ""),
                    tag=CARD_META.get(link, {}).get("tag") or "",
                    check_category=(link in dom_candidates and link not in api_links),
                )
            except Exception as e:
                if isinstance(e, BrowserGone) or _browser_is_gone(e):
                    print("\n!! Chrome was closed or crashed - stopping. "
                          "Progress is saved; just rerun to resume.")
                    save_processed(processed)
                    return False
                raise
            return True

        def run_pass(links, label):
            for i, link in enumerate(links, 1):
                if not run_one(link, f"{label} {i}/{len(links)}"):
                    return False
            return True

        def run_seat_phase(queue):
            """Seat-map events last, slowly. BookMyShow rate-limits its seat
            endpoint (HTTP 429), and retrying while limited only prolongs the
            block, so when limited: go completely quiet, then try again."""
            pending, quiet_waits, n = list(queue), 0, 0
            while pending:
                link = pending.pop(0)
                n += 1
                if not run_one(link, f"seat {n}/{n + len(pending)}"):
                    return False
                if processed.get(link, {}).get("status") == "skipped_seat_rate_limited":
                    quiet_waits += 1
                    if quiet_waits > SEAT_MAX_QUIET_WAITS:
                        print(f"\nSeat endpoint still rate-limited after {SEAT_MAX_QUIET_WAITS} quiet waits - "
                              f"leaving {len(pending) + 1} seat-map event(s) for the next run.")
                        break
                    print(f"\nSeat endpoint rate-limited - going completely quiet for {SEAT_QUIET_WAIT // 60} min")
                    time.sleep(SEAT_QUIET_WAIT)
                    pending.insert(0, link)
                    n -= 1
                else:
                    quiet_waits = 0
            return True

        # Seat-map events are known from earlier runs (or get deferred as they
        # are discovered); do everything else first.
        SEAT_STATUSES = {"deferred_seat", "skipped_seated", "skipped_seat_rate_limited",
                         "skipped_seat_no_tiers"}
        general = [l for l in to_process if processed.get(l, {}).get("status") not in SEAT_STATUSES]
        print(f"General events: {len(general)} | known seat-map events held for the seat phase: "
              f"{len(to_process) - len(general)}")

        SEAT_PHASE[0] = False
        completed = run_pass(general, "pass1")

        # One automatic retry pass over anything that failed for a reason
        # that can be transient (page load hiccups, timing), so a flaky
        # moment doesn't leave an event uncollected.
        RETRYABLE = {"error", "partial", "in_progress", "skipped_no_date",
                     "skipped_no_categories", "skipped_no_book_now"}
        if completed:
            retry = [l for l in general if processed.get(l, {}).get("status") in RETRYABLE]
            if retry:
                print(f"\n--- retry pass over {len(retry)} event(s) that did not complete ---")
                completed = run_pass(retry, "retry")

        if completed:
            seat_queue = [l for l in to_process if processed.get(l, {}).get("status") in SEAT_STATUSES]
            if seat_queue:
                print(f"\n--- seat phase: {len(seat_queue)} seat-map event(s), paced slowly ---")
                SEAT_PHASE[0] = True
                completed = run_seat_phase(seat_queue)

        print_coverage_summary(processed, all_links)

        if completed:
            if IS_CI:
                export_records_to_csv(context)
                context.close()
            else:
                browser.close()
    if not completed:
        raise SystemExit(2)


def print_coverage_summary(processed, all_links):
    """Which of the discovered events reached the cart, and exactly which
    did not (with the reason), so nothing is silently missed."""
    from collections import Counter
    statuses = {l: processed.get(l, {}).get("status", "not_attempted") for l in all_links}
    print("\n================ COVERAGE SUMMARY ================")
    print(f"Discovered events: {len(all_links)}")
    for status, n in Counter(statuses.values()).most_common():
        print(f"  {status:24s} {n}")
    not_done = [(l, s) for l, s in statuses.items() if s != "done"]
    if not_done:
        print("\nEvents that did NOT reach the cart page:")
        for l, s in not_done:
            extra = ""
            cats = processed.get(l, {}).get("categories", {})
            bad = {k: v for k, v in cats.items() if v != "ok"}
            if bad:
                extra = f"  {bad}"
            print(f"  [{s}] {l}{extra}")
    print("==================================================")


if __name__ == "__main__":
    main()
