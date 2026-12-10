# Convenience-fee scrapers

Five scrapers, one folder each (`bms/`, `swiggy/`, `skillbox/`, `sortmyscene/`, `thumpn/`). Each folder holds that scraper's code, its results, its browser
extension and its launchers. Shared: `.venv/` (Python environment) and `requirements.txt`.

| Folder | Platform | What it collects |
|---|---|---|
| `bms/` | BookMyShow | Convenience fee for Navratri, club-gigs and music-shows events |
| `swiggy/` | Swiggy Scenes | Booking fee for events tagged `party-nightlife-music` |
| `skillbox/` | Skillbox | Handling fee for music / nightlife / concert / club-gig / Navratri events |

Nothing here ever pays or completes a purchase. **Never run checkout on a free (₹0) ticket**: with no
payment step it confirms the booking (the scrapers skip free tickets).

## How to run (from this folder, PowerShell)

Each scraper uses a Chrome window with its own sign-in profile and a debug port.
Never close or restart a window you signed in to without a reason.

**Skillbox** (`skillbox/`, port 9224)
```
skillbox\launch_skillbox_chrome.ps1      # opens Chrome, loads the extension, then sign in to Skillbox once
skillbox\run_skillbox.ps1                # runs the scraper; restarts itself if a browser call hangs
skillbox\run_skillbox.ps1 --refresh      # rebuild the event list first (new events / cities)
python skillbox\skillbox_events.py       # only build the list: skillbox\skillbox_events_scope.csv
```
Results: `skillbox\skillbox_fees.csv`. Rules (cities, tags, dates) are at the top of `skillbox\skillbox_events.py`.

**SortMyScene** (`sortmyscene/`, port 9225)
```
sortmyscene\launch_sortmyscene_chrome.ps1   # opens Chrome + extension; sign in to SortMyScene once
sortmyscene\run_sortmyscene.ps1             # runs the scraper (auto-restart on hang or crash); add --refresh for a new event list
python sortmyscene\sortmyscene_events.py    # only build the list: sortmyscene\sortmyscene_events_scope.csv
```
Results: `sortmyscene\sortmyscene_fees.csv` (fee measured at the Payment step, never paid). Free tickets are
listed with the fee marked "not measured" (a free order would complete the booking). Tags are typed by
organisers, so matching is by keyword (rules at the top of `sortmyscene\sortmyscene_events.py`).

**thumpN** (`thumpn/`, port 9227)
```
thumpn\launch_thumpn_chrome.ps1      # opens a normally-launched Chrome (Cloudflare blocks automation-launched ones); log in to thumpN
thumpn\run_thumpn.ps1                # runs the scraper (auto-restart on hang or crash); add --refresh for a new event list
python thumpn\thumpn_events.py       # only build the list: thumpn\thumpn_events_scope.csv
```
Results: `thumpn\thumpn_fees.csv` (ALL events, whatever their tags; cheapest and priciest paid ticket over all dates).
The fee comes from thumpN's own cart calls (`/api/cart/add`, `/api/cart/billing`), made from inside the logged-in page;
the cart is emptied after every ticket and nothing is paid. Note: thumpN's robots.txt disallows `/checkout`, `/orders`
and the cart API for bots - this was run on the owner's own account with their go-ahead.

**Swiggy Scenes** (`swiggy/`, port 9223)
```
swiggy\launch_swiggy_chrome.ps1          # opens Chrome + extension; sign in to Swiggy
swiggy\run_swiggy.ps1                    # runs the scraper (auto-restart on hang)
python swiggy\swiggy_scenes_events.py --all-categories --cities delhi,mumbai,...   # refresh the tag scan
```
Results: `swiggy\swiggy_scenes_fees.csv`. Tag scan: `swiggy\swiggy_scenes_party_nightlife_music.csv`.

**BookMyShow** (`bms/`, port 9222)
```
bms\launch_automation_chrome.ps1         # opens the BMS Chrome profile (sign in to BookMyShow)
$env:BMS_JOB='gigs'; .venv\Scripts\python.exe -u bms\automate_events.py     # or 'navratri'
```
Results: `bms\convenience_fees_export_*.csv`, progress in `bms\processed_*.json`.
`bms\scratch\` holds old debugging scripts and screenshots.

**BookMyShow theatre, on Mac** (`bms/theatre_fees.py`, port 9222)
```
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt     # once
bms/launch_automation_chrome.sh                  # opens the BMS Chrome profile; sign in to BookMyShow once
.venv/bin/python -u bms/theatre_fees.py --limit 3     # smoke test on 3 events
.venv/bin/python -u bms/theatre_fees.py               # all events (BMS_CITIES=mumbai,delhi to narrow)
```
Results: `bms/theatre_fees.csv` - one row per discovered event (even ones that could not be measured, with the
reason in `status`/`note`), with the cheapest and priciest tier's price, convenience fee and order total.
Progress is in `bms/processed_theatre.json`; rerun to resume. Seat-map events: the seat is chosen by clicking
the map and checking the footer "Total" equals the tier price. The fee is read off the order-summary page, so
the browser extension is not needed on Mac (Chrome 137+ ignores `--load-extension`).

## Every scraper
- Saves progress after each event, so it can be stopped and resumed without repeats.
- Writes one row per event and ticket tier (cheapest and priciest), with tags and city.
- The extension in each folder (`extension/`) keeps an independent second record; load it via
  `chrome://extensions` -> Developer mode -> Load unpacked, or let the launcher do it.

## Notes
- `skillbox_profile/` (the Skillbox sign-in) is still in this root folder, because its Chrome was open when
  the folders were reorganised. `skillbox\launch_skillbox_chrome.ps1` moves it into `skillbox\` the next time
  that Chrome is closed and relaunched.
- Browser profiles, the Swiggy page cache and Chrome profile data are git-ignored.
- `.github/workflows/scrape.yml` is the daily BookMyShow job that ran on GitHub (blocked by Cloudflare there).
