"""Load the Pharmacy and Poisons Board (PPB) register into the table `register`.

    python ppb_register_scraper.py --basket        (writes ppb_register_by_group.csv, about 10-20 min)
    python load_register.py                         (loads it into data/pharma_nairobi.sqlite)
    python load_register.py other_file.csv          (any file written by ppb_register_scraper.py)

Refresh it once a month (project description, Step 3). Loading again updates entries that already exist.
The PPB public list gives no strength, pack size, Rx status or ATC code: those columns stay empty.
"""
import csv
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from config import settings  # noqa: E402
from database import database as db  # noqa: E402

DEFAULT_FILES = ["ppb_register_by_group.csv", "ppb_register_matches.csv"]


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    files = [Path(a) for a in argv] or [settings.ROOT / f for f in DEFAULT_FILES if (settings.ROOT / f).is_file()]
    if not files:
        print("No register file found. Run  python ppb_register_scraper.py --basket  first.")
        return 1
    conn = db.connect(settings.DB_PATH)
    loaded_at = settings.now_nairobi().isoformat(timespec="seconds")
    n = 0
    with db.transaction(conn):
        for path in files:
            with open(path, newline="", encoding="utf-8-sig") as f:
                for r in csv.DictReader(f):
                    reg = (r.get("registration_no") or "").strip()
                    if not reg:
                        continue
                    conn.execute(
                        "INSERT INTO register (reg_id, product_name, active_ingredient, form, manufacturer, country, "
                        "local_foreign, registered_on, expires_on, loaded_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                        "ON CONFLICT (reg_id) DO UPDATE SET product_name=excluded.product_name, "
                        "active_ingredient=excluded.active_ingredient, form=excluded.form, "
                        "manufacturer=excluded.manufacturer, country=excluded.country, "
                        "local_foreign=excluded.local_foreign, registered_on=excluded.registered_on, "
                        "expires_on=excluded.expires_on, loaded_at=excluded.loaded_at",
                        (reg, r.get("trade_name"), r.get("inn_of_api"), r.get("dosage_form"), r.get("mah_company"),
                         r.get("country_of_origin"), r.get("local_foreign"), r.get("date_of_registration"),
                         r.get("expiry_date"), loaded_at))
                    n += 1
            print(f"{path}: read")
    total = conn.execute("SELECT COUNT(*) FROM register").fetchone()[0]
    print(f"{n} rows loaded; the register table now has {total} products ({settings.DB_PATH}).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
