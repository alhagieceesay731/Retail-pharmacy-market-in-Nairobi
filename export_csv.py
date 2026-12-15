"""Export one week of the database to CSV files that open in Excel.

    python export_csv.py                       the latest week
    python export_csv.py --week 2026-W46
    python export_csv.py --db data/test_run.sqlite

Files written to data/exports/:
  analysis_ready_<week>.csv  the rows for the analysis: basket products in a comparable group
                             (active ingredient + form + strength) with a price per tablet / capsule / ml / g,
                             not combination products, not price outliers, not excluded by hand
  excluded_<week>.csv        basket products left out of analysis_ready, with the reason
  listings_<week>.csv        every basket product collected that week, all fields
  groups_<week>.csv          website x comparable group: listings, brand / non-brand, in stock, unit prices
                             (rows with n_brand = 0 or n_other = 0 cannot give a premium that week)
  quality_<week>.csv         website: listings, prices, stock, basket coverage, share matched to a group,
                             other medicines set aside, run status   (Stage 1 checks of the description)
  offbasket_<week>.csv       other medicines the websites' searches also showed (not analysed)

Price outliers (left out until checked): price per tablet/capsule/piece below 0.5 or above 5,000 KES,
per ml or g below 0.05 or above 2,000 KES. A row checked on the website goes into config/manual_review.csv
as 'keep' (or 'exclude'), and the next export uses that.
"""
import argparse
import csv
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from config import settings  # noqa: E402
from database import database as db  # noqa: E402

MANUAL_REVIEW_PATH = settings.ROOT / "config" / "manual_review.csv"
LIMITS = {"tablet": (0.5, 5000), "capsule": (0.5, 5000), "piece": (0.5, 5000), "ml": (0.05, 2000), "g": (0.05, 2000)}

ANALYSIS_COLUMNS = ["week", "site_id", "category", "basket_id", "group_id", "active_ingredient", "form",
                    "strength", "brand_name", "brand_tier", "is_brand", "branch_key", "unit_price", "lnp",
                    "pack_unit", "pack_qty", "pack_qty_source", "price", "price_old", "currency", "in_stock",
                    "stock_qty", "rating", "reviews_n", "rx_only", "is_main_site", "listing_id", "title_raw", "url"]
EXCLUDED_COLUMNS = ["week", "site_id", "basket_id", "group_id", "listing_id", "title_raw", "price", "pack_qty",
                    "pack_unit", "unit_price", "reason"]
LISTING_COLUMNS = ["week", "site_id", "category", "listing_key", "listing_id", "url", "title_raw", "brand_name",
                   "active_ingredient", "form", "strength", "strength_value", "strength_unit", "pack_qty",
                   "pack_unit", "pack_qty_source", "basket_id", "group_id", "reg_id", "brand_tier", "match_method",
                   "price_basis", "rx_only", "is_combination", "branch_key", "price", "price_old", "currency",
                   "unit_price", "in_stock", "stock_qty", "rating", "reviews_n", "collected_at", "search_term"]

ROWS_SQL = """
SELECT p.week, l.site_id, l.listing_key, l.listing_id, l.url, l.title_raw, l.brand_name, l.active_ingredient,
       l.form, l.strength, l.strength_value, l.strength_unit,
       CASE WHEN l.pack_qty = CAST(l.pack_qty AS INTEGER) THEN CAST(l.pack_qty AS INTEGER) ELSE l.pack_qty END AS pack_qty,
       l.pack_unit, l.pack_qty_source,
       l.basket_id, l.group_id, l.reg_id, l.brand_tier, l.match_method, l.price_basis, l.rx_only,
       l.is_combination, p.branch_key, p.price, p.price_old, p.currency, p.unit_price, p.in_stock,
       CASE WHEN p.stock_qty = CAST(p.stock_qty AS INTEGER) THEN CAST(p.stock_qty AS INTEGER) ELSE p.stock_qty END AS stock_qty,
       p.rating, p.reviews_n, p.collected_at, p.search_term, s.is_main, b.category
FROM prices p JOIN listings l USING (listing_key) LEFT JOIN sites s ON s.site_id = l.site_id
     LEFT JOIN basket b ON b.basket_id = l.basket_id
WHERE p.week = ?
ORDER BY l.site_id, l.basket_id, l.group_id, p.unit_price
"""


def read_manual_review(path=None):
    """{(site_id, listing_id): (decision, reason)} from config/manual_review.csv (missing file = empty)."""
    path = Path(path or MANUAL_REVIEW_PATH)
    if not path.is_file():
        return {}
    with open(path, newline="", encoding="utf-8-sig") as f:
        return {(r["site"].strip(), r["listing_id"].strip()): (r["decision"].strip().lower(), r.get("reason", ""))
                for r in csv.DictReader(f) if r.get("site") and r.get("listing_id")}


def exclusion_reason(r, review):
    """Why a basket row is not analysis-ready, or None."""
    decision, why = review.get((r["site_id"], r["listing_id"]), ("", ""))
    if decision == "exclude":
        return f"manual review: {why}"
    if r["is_combination"]:
        return "combination product (other active ingredients too)"
    if r["price"] is None:
        return "no price shown"
    if r["price_basis"] == "unit_unknown":
        return "price unit unclear: the website does not say if the price is per tablet or per pack"
    if not r["form"]:
        return "dosage form not in the name"
    if not r["strength"]:
        return "strength not in the name"
    if r["unit_price"] is None:
        return "pack size not in the name (price per unit unknown)"
    low, high = LIMITS.get(r["pack_unit"], (0, math.inf))
    if decision != "keep" and not low <= r["unit_price"] <= high:
        return (f"price per {r['pack_unit']} {r['unit_price']:g} outside {low:g}-{high:g} - check on the website, "
                "then add to config/manual_review.csv as keep or exclude")
    return None


def write_csv(path, header, rows):
    with open(path, "w", newline="", encoding="utf-8-sig") as f:   # utf-8-sig = opens correctly in Excel
        writer = csv.writer(f)
        writer.writerow(header)
        writer.writerows(rows)
    print(f"{len(rows):6d} rows -> {path}")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Export one week to CSV files.")
    parser.add_argument("--week", help="e.g. 2026-W46 (default: the latest week in the database)")
    parser.add_argument("--db", default=str(settings.DB_PATH), help="database file")
    parser.add_argument("--out", default=str(settings.ROOT / "data" / "exports"), help="output folder")
    args = parser.parse_args(argv)
    if not Path(args.db).is_file():
        print(f"No database at {args.db} yet - run the collection first.")
        return 1
    conn = db.connect(args.db)
    week = args.week or conn.execute("SELECT MAX(week) FROM prices").fetchone()[0]
    if not week:
        print("The database has no prices yet.")
        return 1
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    rows = [dict(r) for r in conn.execute(ROWS_SQL, (week,)).fetchall()]
    review = read_manual_review()

    ready, excluded = [], []
    for r in rows:
        reason = exclusion_reason(r, review)
        if reason:
            excluded.append([week, r["site_id"], r["basket_id"], r["group_id"], r["listing_id"], r["title_raw"],
                             r["price"], r["pack_qty"], r["pack_unit"], r["unit_price"], reason])
        else:
            r.update(is_brand=int(r["brand_tier"] in ("originator", "branded_generic")),
                     lnp=round(math.log(r["unit_price"]), 6), is_main_site=r["is_main"])
            ready.append([r[c] for c in ANALYSIS_COLUMNS])
    write_csv(out / f"analysis_ready_{week}.csv", ANALYSIS_COLUMNS, ready)
    write_csv(out / f"excluded_{week}.csv", EXCLUDED_COLUMNS, excluded)
    write_csv(out / f"listings_{week}.csv", LISTING_COLUMNS, [[r[c] for c in LISTING_COLUMNS] for r in rows])

    # comparable groups of the analysis-ready rows
    groups = {}
    for row in ready:
        r = dict(zip(ANALYSIS_COLUMNS, row))
        g = groups.setdefault((r["site_id"], r["group_id"]), {"n": 0, "brand": 0, "other": 0, "stock": 0, "p": []})
        g["n"] += 1
        g["brand" if r["is_brand"] else "other"] += 1
        g["stock"] += int(r["in_stock"] == 1)
        g["p"].append(r["unit_price"])
    write_csv(out / f"groups_{week}.csv",
              ["week", "site_id", "group_id", "listings", "n_brand", "n_other", "in_stock", "min_unit_price",
               "median_unit_price", "max_unit_price"],
              [[week, s, g, v["n"], v["brand"], v["other"], v["stock"], min(v["p"]), sorted(v["p"])[len(v["p"]) // 2],
                max(v["p"])] for (s, g), v in sorted(groups.items())])

    # quality per website (Stage 1 checks)
    n_basket = conn.execute("SELECT COUNT(*) FROM basket").fetchone()[0] or 0
    quality = []
    sites = conn.execute("SELECT site_id, is_main FROM sites ORDER BY is_main DESC, site_id").fetchall()
    for s in sites:
        mine = [r for r in rows if r["site_id"] == s["site_id"]]
        ok = [dict(zip(ANALYSIS_COLUMNS, x)) for x in ready if x[1] == s["site_id"]]
        run = conn.execute("SELECT status, n_offbasket FROM runs WHERE site_id=? AND week=? ORDER BY run_id DESC "
                           "LIMIT 1", (s["site_id"], week)).fetchone()
        covered = len({r["basket_id"] for r in ok})
        quality.append([week, s["site_id"], s["is_main"], run["status"] if run else "not run", len(mine),
                        sum(r["price"] is not None for r in mine), sum(r["in_stock"] == 1 for r in mine),
                        sum(r["group_id"] is not None for r in mine),
                        round(sum(r["group_id"] is not None for r in mine) / len(mine), 3) if mine else None,
                        len(ok), covered, n_basket, round(covered / n_basket, 3) if n_basket else None,
                        int(n_basket and covered / n_basket >= 0.70), run["n_offbasket"] if run else None])
    write_csv(out / f"quality_{week}.csv",
              ["week", "site_id", "is_main", "run_status", "basket_listings", "with_price", "in_stock",
               "matched_to_group", "matched_share", "analysis_ready", "basket_groups_covered", "basket_groups_total",
               "basket_coverage", "meets_70pct", "other_medicines_set_aside"], quality)

    off = conn.execute("SELECT week, site_id, basket_id, search_term, listing_id, title_raw, price, url, reason "
                       "FROM offbasket_listings WHERE week=? ORDER BY site_id, basket_id", (week,)).fetchall()
    write_csv(out / f"offbasket_{week}.csv",
              ["week", "site_id", "basket_id", "search_term", "listing_id", "title_raw", "price", "url", "reason"],
              [tuple(r) for r in off])
    return 0


if __name__ == "__main__":
    sys.exit(main())
