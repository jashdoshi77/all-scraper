"""One-time: read the SortMyScene login from the logged-in Chrome (port 9225) and print it as JSON on stdout, to be piped into a
GitHub secret:   python tools/export_sortmyscene_login.py | gh secret set SORTMYSCENE_AUTH -R <repo>
It opens one paid event's ticket step once so the site sends its own order request, and copies the token + contact fields from it.
Nothing is printed to the terminal except via the pipe; nothing is paid."""
import json, sys
sys.path.insert(0, "sortmyscene")
from playwright.sync_api import sync_playwright
import sortmyscene_events as sm, sortmyscene_fees as sf

r = sm.get_json("/events/all-v2?page=0")
pick = None
for e in r["events"]:
    d = sm.get_json("/events/tickets?name=" + e["event_url"]).get("event") or {}
    if d.get("eventSoldOut") or str(d.get("paymentMode", "Online")).lower() != "online" or str(d.get("purchaseMode", "open")).lower() != "open":
        continue
    paid, _ = sf.bookable_tickets(d)
    if paid:
        pick = (e, paid[0]); break
e, t = pick
cap = {}
with sync_playwright() as p:
    pg = p.chromium.connect_over_cdp("http://localhost:9225").contexts[0].pages[0]
    pg.on("request", lambda q: cap.update(h=q.headers, b=q.post_data) if "/payment/generate-order" in q.url else None)
    pg.goto("https://www.sortmyscene.com/event/" + e["event_url"], wait_until="domcontentloaded"); pg.wait_for_timeout(3500)
    pg.get_by_text("Get Tickets", exact=True).first.click(timeout=15000); pg.wait_for_timeout(3000)
    sf.find_ticket(pg, t["name"], t["price"])
    pg.locator("select[data-smq='1']").select_option("1", timeout=8000); pg.wait_for_timeout(1000)
    pg.get_by_text("Proceed", exact=True).last.click(timeout=10000); pg.wait_for_timeout(5000)
    pg.goto("https://www.sortmyscene.com/", wait_until="domcontentloaded")
body = json.loads(cap["b"])
print(json.dumps({"token": cap["h"]["authorization"], **{k: body[k] for k in ("contact", "code", "name", "email", "owner", "owner_name", "owner_email")}}))
