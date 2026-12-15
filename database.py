"""The SQLite database of the project (one file per city): the layout of the project description.

Tables
  sites           one row per pharmacy website (site_id, name, base_url, city, is_main)
  runs            one row per pharmacy and weekly run: when, status, row counts, errors
  register        the national medicines register (PPB), loaded with load_register.py
  basket          the basket medicines from config/basket.csv (what is searched)
  product_groups  comparable groups = active ingredient + dosage form + strength (e.g. G01-TAB-500MG)
  listings        one row per product listing of a website (UNIQUE site_id + listing_id); updated
                  when the website changes the name, link etc.
  branches        branch_key 0 = one price for the whole website; other rows = branches with own prices
  prices          one row per listing, branch and week (PRIMARY KEY) - never overwritten
  search_log      one row per search word and run (lets --resume skip words already done)
  offbasket_listings  products a website's search also showed that are NOT the basket medicine
                  (e.g. esomeprazole for "omeprazole"); kept for checking, never analysed
Views
  unit_prices          price per tablet / capsule / ml / g, with group, tier and stock (the description's view)
  v_weekly_comparison  website x comparable group x week: listings, in stock, min / average / max unit price
  v_basket_coverage    website x week: basket medicines and comparable groups found
"""
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from processing.normalization import LISTING_FIELDS

SCHEMA = """
CREATE TABLE IF NOT EXISTS sites (
    site_id TEXT PRIMARY KEY, name TEXT, base_url TEXT, city TEXT, is_main INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS runs (
    run_id INTEGER PRIMARY KEY AUTOINCREMENT,
    site_id TEXT REFERENCES sites, week TEXT NOT NULL, started_at TEXT NOT NULL, finished_at TEXT,
    n_rows INTEGER, status TEXT NOT NULL,          -- running / success / partial / failed
    error TEXT,
    n_priced INTEGER, n_in_stock INTEGER, n_basket_groups INTEGER, n_comparable_groups INTEGER,
    n_offbasket INTEGER, n_errors INTEGER, previous_average REAL, volume_warning INTEGER
);

CREATE TABLE IF NOT EXISTS register (
    reg_id TEXT PRIMARY KEY, product_name TEXT, active_ingredient TEXT, form TEXT, strength TEXT,
    pack_size TEXT, manufacturer TEXT, country TEXT, local_foreign TEXT, rx_status TEXT, atc TEXT,
    registered_on TEXT, expires_on TEXT, loaded_at TEXT
);

CREATE TABLE IF NOT EXISTS basket (
    basket_id TEXT PRIMARY KEY, category TEXT, active_ingredient TEXT, form TEXT, strength TEXT,
    search_terms TEXT, synonyms TEXT, brands TEXT
);

CREATE TABLE IF NOT EXISTS product_groups (
    group_id TEXT PRIMARY KEY, active_ingredient TEXT, form TEXT, strength_value REAL, strength_unit TEXT,
    strength TEXT, basket_id TEXT REFERENCES basket, is_basket_main INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS listings (
    listing_key INTEGER PRIMARY KEY AUTOINCREMENT,
    site_id TEXT REFERENCES sites, listing_id TEXT NOT NULL,
    url TEXT, title_raw TEXT, brand_name TEXT, manufacturer TEXT, country TEXT, active_ingredient TEXT,
    form TEXT, form_source TEXT, strength TEXT, strength_source TEXT, strength_value REAL, strength_unit TEXT,
    pack_qty REAL, pack_unit TEXT, pack_qty_source TEXT,
    basket_id TEXT REFERENCES basket, group_id TEXT REFERENCES product_groups, reg_id TEXT REFERENCES register,
    brand_tier TEXT CHECK (brand_tier IN ('originator','branded_generic','generic','own_brand')),
    match_method TEXT, match_score REAL, price_basis TEXT, rx_only INTEGER, is_combination INTEGER,
    first_seen TEXT, last_seen TEXT,
    UNIQUE (site_id, listing_id)
);
CREATE INDEX IF NOT EXISTS ix_listings_group ON listings (group_id);

CREATE TABLE IF NOT EXISTS branches (
    branch_key INTEGER PRIMARY KEY, site_id TEXT REFERENCES sites, branch_id TEXT,
    address TEXT, lat REAL, lon REAL,
    UNIQUE (site_id, branch_id)
);
INSERT OR IGNORE INTO branches (branch_key, site_id, branch_id, address)
    VALUES (0, NULL, 'website', 'one price for the whole website');

CREATE TABLE IF NOT EXISTS prices (
    listing_key INTEGER NOT NULL REFERENCES listings,
    branch_key INTEGER NOT NULL DEFAULT 0 REFERENCES branches,
    week TEXT NOT NULL, collected_at TEXT, price REAL, price_old REAL, currency TEXT,
    in_stock INTEGER, stock_qty REAL, rating REAL, reviews_n INTEGER, unit_price REAL,
    run_id INTEGER REFERENCES runs, search_term TEXT,
    PRIMARY KEY (listing_key, branch_key, week)
);
CREATE INDEX IF NOT EXISTS ix_prices_week ON prices (week);

CREATE TRIGGER IF NOT EXISTS prices_are_history
BEFORE UPDATE ON prices
BEGIN
    SELECT RAISE(ABORT, 'prices are weekly records and cannot be changed');
END;

CREATE TABLE IF NOT EXISTS search_log (
    run_id INTEGER, site_id TEXT, week TEXT, basket_id TEXT, search_term TEXT,
    n_rows INTEGER, n_in_basket INTEGER, ok INTEGER, error TEXT, logged_at TEXT
);

CREATE TABLE IF NOT EXISTS offbasket_listings (
    site_id TEXT, week TEXT, basket_id TEXT, search_term TEXT, listing_id TEXT, title_raw TEXT,
    price REAL, url TEXT, reason TEXT, run_id INTEGER,
    UNIQUE (site_id, week, basket_id, listing_id)
);

CREATE VIEW IF NOT EXISTS unit_prices AS
SELECT p.week, l.site_id, l.group_id, l.basket_id, l.brand_tier, p.branch_key,
       p.unit_price, l.pack_unit, p.price, p.price_old, l.pack_qty, p.in_stock, p.reviews_n,
       l.listing_key, l.listing_id, l.title_raw, l.form, l.strength, l.rx_only, l.reg_id
FROM prices p JOIN listings l USING (listing_key)
WHERE p.unit_price IS NOT NULL AND l.group_id IS NOT NULL;

CREATE VIEW IF NOT EXISTS v_weekly_comparison AS
SELECT week, site_id, group_id,
       COUNT(*) AS listings,
       SUM(CASE WHEN in_stock = 1 THEN 1 ELSE 0 END) AS in_stock,
       SUM(CASE WHEN brand_tier IN ('originator', 'branded_generic') THEN 1 ELSE 0 END) AS n_brand,
       SUM(CASE WHEN brand_tier IN ('generic', 'own_brand') THEN 1 ELSE 0 END) AS n_other,
       ROUND(MIN(unit_price), 2) AS min_unit_price,
       ROUND(AVG(unit_price), 2) AS avg_unit_price,
       ROUND(MAX(unit_price), 2) AS max_unit_price
FROM unit_prices
GROUP BY week, site_id, group_id;

CREATE VIEW IF NOT EXISTS v_basket_coverage AS
SELECT p.week, l.site_id,
       COUNT(DISTINCT l.basket_id) AS basket_groups_found,
       (SELECT COUNT(*) FROM basket) AS basket_groups_total,
       COUNT(DISTINCT l.group_id) AS comparable_groups,
       COUNT(*) AS listings,
       ROUND(AVG(CASE WHEN l.group_id IS NOT NULL THEN 1.0 ELSE 0 END), 3) AS matched_share
FROM prices p JOIN listings l USING (listing_key)
GROUP BY p.week, l.site_id;
"""

LISTING_UPDATE = [f for f in LISTING_FIELDS if f not in ("site_id", "listing_id")]


def connect(db_path):
    """Open (and if needed create) the database."""
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=60)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 60000")
    conn.execute("PRAGMA foreign_keys = OFF")        # listings may point to a register entry loaded later
    conn.executescript(SCHEMA)
    if "category" not in [r[1] for r in conn.execute("PRAGMA table_info(basket)")]:
        conn.execute("ALTER TABLE basket ADD COLUMN category TEXT")      # databases made before 10 Nov 2026
        conn.commit()
    return conn


@contextmanager
def transaction(conn):
    """Everything inside is saved together, or not at all."""
    try:
        yield conn
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


def save_site(conn, site_id, name, base_url, city, is_main):
    with transaction(conn):
        conn.execute("INSERT INTO sites (site_id, name, base_url, city, is_main) VALUES (?, ?, ?, ?, ?) "
                     "ON CONFLICT (site_id) DO UPDATE SET name=excluded.name, base_url=excluded.base_url, "
                     "city=excluded.city, is_main=excluded.is_main", (site_id, name, base_url, city, int(is_main)))


def save_basket(conn, basket):
    with transaction(conn):
        for g in basket:
            conn.execute(
                "INSERT OR REPLACE INTO basket (basket_id, category, active_ingredient, form, strength, "
                "search_terms, synonyms, brands) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (g["group_id"], g.get("category"), g["active_ingredient"], g.get("form"), g.get("strength"),
                 ";".join(g.get("search_terms", [])), ";".join(g.get("synonyms", [])),
                 ";".join(g.get("brands", []))))


def start_run(conn, site, week, started_at):
    with transaction(conn):
        cur = conn.execute("INSERT INTO runs (site_id, week, started_at, status) VALUES (?, ?, ?, 'running')",
                           (site, week, started_at))
    return cur.lastrowid


def mark_interrupted_runs(conn, site, finished_at):
    """Runs still marked 'running' (the computer was switched off, etc.) are marked failed."""
    with transaction(conn):
        cur = conn.execute("UPDATE runs SET status='failed', finished_at=?, "
                           "error='interrupted (the program stopped before finishing)' "
                           "WHERE site_id=? AND status='running'", (finished_at, site))
    return cur.rowcount


def finish_run(conn, run_id, status, finished_at, stats=None, error_message=None):
    stats = stats or {}
    with transaction(conn):
        conn.execute(
            "UPDATE runs SET status=?, finished_at=?, n_rows=?, n_priced=?, n_in_stock=?, n_basket_groups=?, "
            "n_comparable_groups=?, n_offbasket=?, n_errors=?, previous_average=?, volume_warning=?, error=? "
            "WHERE run_id=?",
            (status, finished_at, stats.get("listings"), stats.get("priced"), stats.get("in_stock"),
             stats.get("groups"), stats.get("comparable_groups"), stats.get("offbasket"), stats.get("errors"),
             stats.get("previous_average"), stats.get("volume_warning"), error_message, run_id))


def _branch_key(conn, site, branch_id):
    if not branch_id:
        return 0
    conn.execute("INSERT OR IGNORE INTO branches (site_id, branch_id) VALUES (?, ?)", (site, str(branch_id)))
    return conn.execute("SELECT branch_key FROM branches WHERE site_id=? AND branch_id=?",
                        (site, str(branch_id))).fetchone()[0]


def _save_group(conn, rec, basket_row):
    if not rec.get("group_id"):
        return
    main = int(bool(basket_row) and (basket_row["form"] or "") == (rec["form"] or "") and
               (basket_row["strength"] or "").lower() == (rec["strength"] or "").lower())
    conn.execute(
        "INSERT OR IGNORE INTO product_groups (group_id, active_ingredient, form, strength_value, strength_unit, "
        "strength, basket_id, is_basket_main) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (rec["group_id"], rec["active_ingredient"], rec["form"], rec["strength_value"], rec["strength_unit"],
         rec["strength"], rec["basket_id"], main))


def _upsert_listing(conn, rec):
    """listing_key of the listing. A listing already linked to another basket medicine keeps that link."""
    row = conn.execute("SELECT listing_key, basket_id, group_id FROM listings WHERE site_id=? AND listing_id=?",
                       (rec["site_id"], rec["listing_id"])).fetchone()
    if row is None:
        cols = LISTING_FIELDS + ["first_seen", "last_seen"]
        cur = conn.execute(f"INSERT INTO listings ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                           [rec.get(c) for c in LISTING_FIELDS] + [rec["week"], rec["week"]])
        return cur.lastrowid
    # same basket medicine: refresh; found earlier only as a combination/unusable row of another medicine
    # (e.g. "Myclav 625 (amoxicillin + clavulanic acid)" under amoxicillin) but a proper product of this one: move
    if row["basket_id"] == rec["basket_id"] or (row["group_id"] is None and rec.get("group_id")):
        conn.execute(f"UPDATE listings SET {', '.join(f + '=?' for f in LISTING_UPDATE)}, last_seen=? "
                     "WHERE listing_key=?", [rec.get(f) for f in LISTING_UPDATE] + [rec["week"], row["listing_key"]])
    else:
        conn.execute("UPDATE listings SET last_seen=? WHERE listing_key=?", (rec["week"], row["listing_key"]))
    return row["listing_key"]


def save_term(conn, run_id, site, week, basket_id, term, records, error, logged_at):
    """Save one search word's products and its log line in one transaction.

    Basket products: the listing is inserted or updated, and its price for this week is added once
    (INSERT OR IGNORE): re-running a week never overwrites a price.
    Other medicines the search also showed go to offbasket_listings.
    Returns the number of new weekly prices.
    """
    new = 0
    with transaction(conn):
        basket_row = conn.execute("SELECT form, strength FROM basket WHERE basket_id=?", (basket_id,)).fetchone()
        for rec in records:
            if not rec.get("in_basket"):
                conn.execute(
                    "INSERT OR IGNORE INTO offbasket_listings (site_id, week, basket_id, search_term, listing_id, "
                    "title_raw, price, url, reason, run_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (site, week, basket_id, term, rec["listing_id"], rec["title_raw"], rec["price"], rec["url"],
                     rec.get("offbasket_reason") or "another medicine", run_id))
                continue
            _save_group(conn, rec, basket_row)
            key = _upsert_listing(conn, rec)
            cur = conn.execute(
                "INSERT OR IGNORE INTO prices (listing_key, branch_key, week, collected_at, price, price_old, "
                "currency, in_stock, stock_qty, rating, reviews_n, unit_price, run_id, search_term) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (key, _branch_key(conn, site, rec.get("branch_id")), week, rec["collected_at"], rec["price"],
                 rec["price_old"], rec["currency"], rec["in_stock"], rec["stock_qty"], rec["rating"],
                 rec["reviews_n"], rec["unit_price"], run_id, term))
            new += cur.rowcount
        conn.execute(
            "INSERT INTO search_log (run_id, site_id, week, basket_id, search_term, n_rows, n_in_basket, ok, error, "
            "logged_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (run_id, site, week, basket_id, term, len(records), sum(1 for r in records if r.get("in_basket")),
             int(error is None), error, logged_at))
    return new


def terms_done(conn, site, week):
    """(basket_id, search_term) pairs already collected successfully this week (used by --resume)."""
    rows = conn.execute("SELECT DISTINCT basket_id, search_term FROM search_log WHERE site_id=? AND week=? AND ok=1",
                        (site, week)).fetchall()
    return {(r[0], r[1]) for r in rows}


def week_stats(conn, site, week):
    """Basic quality numbers for one pharmacy and week."""
    row = conn.execute(
        "SELECT COUNT(*) AS listings, "
        "SUM(CASE WHEN p.price IS NOT NULL THEN 1 ELSE 0 END) AS priced, "
        "SUM(CASE WHEN p.in_stock = 1 THEN 1 ELSE 0 END) AS in_stock, "
        "COUNT(DISTINCT l.basket_id) AS groups, "
        "COUNT(DISTINCT l.group_id) AS comparable_groups "
        "FROM prices p JOIN listings l USING (listing_key) WHERE l.site_id=? AND p.week=?", (site, week)).fetchone()
    stats = {k: (row[k] or 0) for k in row.keys()}
    stats["offbasket"] = conn.execute("SELECT COUNT(DISTINCT listing_id) FROM offbasket_listings "
                                      "WHERE site_id=? AND week=?", (site, week)).fetchone()[0]
    return stats


def previous_listing_counts(conn, site, week, n_weeks):
    rows = conn.execute(
        "SELECT p.week, COUNT(*) AS n FROM prices p JOIN listings l USING (listing_key) "
        "WHERE l.site_id=? AND p.week < ? GROUP BY p.week ORDER BY p.week DESC LIMIT ?",
        (site, week, n_weeks)).fetchall()
    return [r["n"] for r in rows]
