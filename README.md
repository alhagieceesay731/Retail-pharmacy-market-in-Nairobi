# Nairobi retail pharmacy prices – weekly collection pipeline

Collects the prices of a 35-medicine basket every Sunday from **seven Nairobi pharmacy websites** into one
SQLite database (`data/pharma_nairobi.sqlite`), built as in the center's project description
(*Analysis of the Retail Pharmacy Market in Your City*: price side of Bronnenberg, Dubé, Gentzkow and Shapiro, QJE 2015).

| Website | site_id | How the data is read | Stock | Notes |
|---|---|---|---|---|
| **PharmaPlus** (main website) | `pharmaplus_ke` | the shop's JSON search API (headless browser only to open the shop) | quantity | says itself whether a price is per piece or per pack |
| RangeChem | `rangechem_ke` | search page rendered by a headless browser | in / out (none for prescription items) | |
| Thyme | `thyme_ke` | search page rendered by a headless browser, branch 7 | only "out of stock" is marked | prices of branch 7 (`branches` table) |
| Pharmily | `pharmily_ke` | the shop's JSON search | quantity | some tablet prices per tablet, others per pack, not stated: those get no unit price |
| MyDawa | `mydawa_ke` | the shop's JSON product listing (standard security token) | quantity | states the unit ("Tablets", "Packets"); its ingredient field is used for matching |
| Delivery Pharmacy Kenya | `deliverypharmacy_ke` | WooCommerce search page (HTML) | in / out | |
| Our Mall Pharmacy | `ourmall_ke` | the catalogue file of the website (one download per week) | quantity | prices change only when the site is rebuilt; the file date is logged |

GoodLife was dropped: since 8 November 2026 its website refuses automated access (HTTP 403).

Every website: one request at a time, a random 2–5 s pause (1–2 s for Our Mall's few files), growing pause
after errors, identification with `CONTACT_EMAIL`. One website failing never stops the others.

## Install on Windows (once)

1. Install **Python 3.12** from python.org – tick **"Add python.exe to PATH"**.
2. Unzip this folder to a short path, e.g. `C:\pharmacy_pipeline`.
3. Double-click **`setup_windows.bat`** – creates the virtual environment `.venv`, installs the libraries and
   the headless browser, creates `.env`, runs the tests (ends with `... passed`).
4. Open **`.env`** with Notepad and set `CONTACT_EMAIL` to your team's email.
5. Right-click **`schedule_task.bat` → Run as administrator** – creates the task *Pharmacy weekly collection*
   (every **Sunday 01:00**, wakes the PC, catches up a missed run, stops after 4 hours). It asks for your Windows password
   (the login password, not the PIN) so the task also runs when you are logged out. If a task with that name already
   exists (e.g. pointing to an older folder), it is replaced.

Keep the PC switched on or asleep (not shut down) and online on Saturday night. Step-by-step: `WINDOWS_SETUP.md`.

## What happens every Sunday

`run_weekly.bat` → `run_weekly.py` runs the seven websites one after another (about 1 hour) and writes:

- the data into `data/pharma_nairobi.sqlite`;
- `logs/pipeline_<date>.log` – everything, ending with a **WEEKLY SUMMARY** (one line per website);
- `logs/ALERT_<date>.txt` – only when a website **failed** or collected **more than 30% fewer** listings than its
  4-week average (the project's monitoring rule).

If a run was interrupted: in a Command Prompt in the folder, `.venv\Scripts\activate`, then
`python run_weekly.py --resume` **the same Sunday** (weeks run Monday–Sunday; on Monday it would be the next week).
One website only: `python run_<site>.py --resume`, e.g. `python run_mydawa.py --resume`.

## Getting the data out

```
.venv\Scripts\activate
python export_csv.py                 (latest week)   or   python export_csv.py --week 2026-W46
```

Files in `data/exports/`:

| File | Content |
|---|---|
| `analysis_ready_<week>.csv` | **the rows for the analysis**: basket products in a comparable group, with a price per tablet / capsule / ml / g, no price outliers. Columns: week, site, group, tier, `unit_price`, `lnp` = ln(unit price), stock, … |
| `excluded_<week>.csv` | basket products left out, each with the reason (no strength in the name, no pack size, unit unclear, outlier, …) |
| `groups_<week>.csv` | website × comparable group: number of brand / non-brand products, in stock, min / median / max unit price |
| `quality_<week>.csv` | website: listings, prices, stock, **share matched to a group**, **basket coverage** (≥ 70% needed), run status |
| `listings_<week>.csv` | every basket product of the week with all fields |
| `offbasket_<week>.csv` | other medicines the websites' searches also showed (e.g. esomeprazole for "omeprazole", combination products) |

The same checks as SQL: `sql/quality_checks.sql` (paste into DB Browser for SQLite).

## How listings become comparable (the project's definitions)

- **Basket medicine** (`basket_id`, 35 rows in `config/basket.csv`): what is searched, with its brand names.
- A listing belongs to the basket only if its name shows the medicine: the active ingredient or a synonym
  (`match_method = name`), a brand of it listed in `basket.csv` (`brand`), or the website's own ingredient field
  (`site_ingredient`, MyDawa). Everything else the search returned is set aside in `offbasket_listings`.
  **Combination products** (e.g. telmisartan/amlodipine, "Panadol Extra") are set aside too – except in the
  basket's own combinations (artemether-lumefantrine, amoxicillin-clavulanate).
- **Comparable group** (`group_id`) = active ingredient + dosage form + strength, e.g. `G01-TAB-500MG`,
  `G01-LIQ-120MG/5ML`. Form and strength come from the name. When the name has a strength in mg and a count of
  pieces but no form word ("Atenolol 25mg 28s"), the basket's solid form is used (`form_source = basket`).
  A few products whose name never shows the strength but whose strength is fixed (e.g. Panadol Advance = 500 mg)
  get it from `config/strength_rules.csv` (`strength_source = rule`) – **these rules are PROPOSED: confirm them**.
- **Unit price** = price ÷ pack size, per tablet or capsule, per ml (syrups, drops, insulin) or per g (creams).
  Where the website says the price is per piece, the price itself. No pack size in the name, or a website that does
  not say what the price is for → no unit price (the row is listed in `excluded` with the reason).
- **Brand tier**: originator (list in `processing/normalization.py`, to be agreed with the supervisor),
  branded generic, generic, pharmacy own brand. `is_brand` = originator or branded generic.
- **Outliers** (left out until checked): below 0.5 or above 5,000 KES per tablet/capsule/piece, below 0.05 or above
  2,000 KES per ml/g. After checking on the website, add the row to `config/manual_review.csv`
  (`site,listing_id,decision,reason`, decision `keep` or `exclude`).

## The database (`data/pharma_nairobi.sqlite`)

Tables as in the project description – full definitions in **`CODEBOOK.md`**:
`sites`, `runs`, `register`, `basket`, `product_groups`, `listings`, `branches` (key 0 = one price for the whole
website), `prices` (one row per listing × branch × week, never overwritten), `search_log`, `offbasket_listings`;
views `unit_prices`, `v_weekly_comparison`, `v_basket_coverage`.

Open it with the free **DB Browser for SQLite**, or connect from Python/R/Stata.

## The medicines register (PPB)

```
python ppb_register_scraper.py --basket      (about 10–20 minutes; writes ppb_register_by_group.csv)
python load_register.py                      (loads it into the register table)
```

Refresh monthly. `listings.reg_id` is filled by the team's matching model (TF-IDF + classifier, project Methods).

## Files

```
run_weekly.py / run_weekly.bat      the weekly run (Task Scheduler starts the .bat)
run_<site>.py                       one website only (--test = 2 search words into data/test_run.sqlite)
export_csv.py                       CSV files of one week
load_register.py, ppb_register_scraper.py   the PPB register
setup_windows.bat, schedule_task.bat/.ps1   installation and the weekly task (Windows)
config/basket.csv                   the basket (search words, synonyms, brands) – edit when the basket changes
config/strength_rules.csv           fixed strengths of a few brands (PROPOSED)
config/manual_review.csv            rows checked by hand (keep / exclude)
config/settings.py                  reads .env
scrapers/                           one collector per website
processing/                         cleaning, matching, groups, unit prices
database/database.py                the tables
sql/quality_checks.sql              the Stage 1 checks as SQL
tests/                              python -m pytest -q   (no website is contacted)
CODEBOOK.md                         every table and field
```

## If something goes wrong

| In the log / ALERT file | What to do |
|---|---|
| `<site> FAILED: ... HTTP 403` / `Blocked` | the website refuses automated access. Do not try to get around it – tell the supervisor. |
| `PharmaPlus ... The shop made no usable search call` | the shop changed. In Chrome open shop.pharmaplus.co.ke, F12 → Network, search, right-click → *Save all as HAR*, send it to whoever maintains the code. |
| `RangeChem/Thyme: ... no product cards were recognised` | layout changed; the page is saved in `logs/*_debug_*.html` – send it. |
| `Executable doesn't exist ... chromium` | `.venv\Scripts\activate` then `python -m playwright install chromium`. |
| `WARNING: ... listings this week vs. an average of ...` | far fewer products than usual: open the website and check its search. |
| status `partial` | some search words failed – `python run_<site>.py --resume` the same Sunday. |
| `Another weekly run is still going (logs/run_weekly.lock exists)` | only if nothing is running: delete `logs/run_weekly.lock`. |
