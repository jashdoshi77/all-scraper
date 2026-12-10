"""Prints how many events the theatre scraper still has to do (same rule as the scraper's retry list)."""
import json, os
HERE = os.path.dirname(os.path.abspath(__file__))
s = json.load(open(os.path.join(HERE, "processed_theatre.json")))
FAIL = ("partial", "error", "skipped_no_tiers", "skipped_no_date", "skipped_no_book_now", "skipped_booking_refused", "skipped_no_bookable_show")
print(sum(1 for e in s.values()
          if e.get("status") in ("rate_limited", "in_progress", "not_attempted")
          or (e.get("status") in FAIL and e.get("attempts", 0) < 3)))
