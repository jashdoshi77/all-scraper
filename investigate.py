"""
Investigation script: launches a headed browser, lets you browse BMS manually
(log in, pick a movie, select seats), and logs every XHR/fetch request+response
so we can figure out which endpoints give us listings, showtimes, seat
categories, and the convenience fee.

Usage:
    .venv\\Scripts\\python.exe investigate.py

It will open Chromium. Browse BMS Mumbai normally:
 1. Log in with your phone/OTP if prompted.
 2. Pick a movie -> cinema -> showtime -> select 1-2 seats -> proceed to the
    review/order page where the convenience fee shows up.

All XHR/fetch traffic to bookmyshow.com gets dumped to network_log.jsonl in
this folder (url, method, status, and JSON body if parseable). Close the
browser window (or Ctrl+C) when you're done and I'll analyze the log.
"""
import json
from pathlib import Path
from playwright.sync_api import sync_playwright

LOG_FILE = Path(__file__).parent / "network_log.jsonl"
STATE_FILE = Path(__file__).parent / "storage_state.json"


def main():
    log_f = open(LOG_FILE, "a", encoding="utf-8")

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        context = browser.new_context()
        page = context.new_page()

        def on_response(response):
            req = response.request
            if req.resource_type not in ("xhr", "fetch"):
                return
            if "bookmyshow" not in req.url:
                return
            entry = {
                "url": req.url,
                "method": req.method,
                "status": response.status,
            }
            try:
                entry["body"] = response.json()
            except Exception:
                pass
            log_f.write(json.dumps(entry) + "\n")
            log_f.flush()

        page.on("response", on_response)

        page.goto("https://in.bookmyshow.com/explore/movies-mumbai")

        print("Browser open. Browse manually. Close the browser window when done; "
              "session + network log will be saved automatically.")

        # Wait until the user closes the browser window themselves.
        try:
            while True:
                if len(context.pages) == 0:
                    break
                page.wait_for_timeout(1000)
        except Exception:
            pass

        try:
            context.storage_state(path=str(STATE_FILE))
        except Exception as e:
            print(f"Could not save storage state (browser may already be closed): {e}")
        try:
            browser.close()
        except Exception:
            pass

    log_f.close()
    print(f"Saved network log to {LOG_FILE}")
    print(f"Saved storage state to {STATE_FILE}")


if __name__ == "__main__":
    main()
