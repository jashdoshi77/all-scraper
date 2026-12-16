# Market sizing data (Competitor GOV vs District actual GOV)

Source of the SupplyGap **Market sizing** tab. One folder per dataset:

| Folder | What it is |
|---|---|
| `sheet/` | Snapshot of the Google Sheet "Qualitative - Market Sizing FY27" (values as computed by the sheet on 2026-12-17). |
| `scraped/` | Reserved for OUR scraped data in the exact same format. Drop the files in, then switch the dataset in Admin → Market sizing data. |

## Files (same names in every dataset)

* `comedy.csv`, `music.csv`, `theatre.csv`, `sports.csv` - one row per competitor event; header is on row 2 (row 1 is a note).
  The pipeline reads these columns by header name: `Platform`, `Event Code`, `Event Name`, `URL`, `Venue`, `City`,
  `Event Date` (YYYY-MM-DD), `Is 1P?`, `Is NKAM?`, `Is Exclusive?` (TRUE/FALSE), `Final GOV (Rs)`, `GOV Basis`, `Capacity Source`.
  Rows whose `Capacity Source` starts with `Parent` (multi-city parent listings) are left out of every total. All other columns are kept as-is.
* `district_actuals.csv` - District actuals by month: `Month key` (YYYY-MM, the event's end date), `Category (nature of event)`,
  `Brand tag` (Regular / 1P / NKAM), `District events (with sales)`, `District Actual GOV (Rs)`.
* `venues.csv`, `artists.csv`, `*_criteria.csv`, `redash_links.csv` - reference tabs the GOV model uses (kept for completeness; not read by the dashboard).

## How it is used

`app.ingest.market_sizing` (run by the pipeline whenever these files change) loads the active dataset into Postgres
(`ms_events`, `ms_district`); the dashboard recomputes every table from them, so the numbers match the sheet's Summary tab.
GOV is in rupees in the files and shown in Rs Cr (/ 10,000,000).
