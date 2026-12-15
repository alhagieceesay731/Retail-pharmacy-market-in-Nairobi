r"""Search the Kenya Pharmacy and Poisons Board (PPB) public register of retained products
for a list of names and save every matching row to ppb_register_matches.csv.

    python ppb_register_scraper.py                      uses SEARCH_TERMS below
    python ppb_register_scraper.py panadol amoxil       or give the words here
    python ppb_register_scraper.py --basket                      (uses config/basket.csv of this project)
    python ppb_register_scraper.py --basket C:\path\to\basket.csv
        every medicine group of the pharmacy project -> ppb_register_by_group.csv:
        each group's active ingredient is searched in the "Inn Of Api" column (all registered
        products of that medicine, brands and generics), and each brand name of the group
        (search_terms + brands columns) in "Product Trade Name".

How the site works (read from the page's own code, 9 Nov 2026)
  The register is an "xCRUD" table. The page has no normal form: the search box, the "Go" button and
  the page numbers are JavaScript. Each click sends a POST to
      https://products.pharmacyboardkenya.org/ppb_admin/xcrud/xcrud_ajax.php
  with the table's hidden settings as  xcrud[key], xcrud[instance], xcrud[orderby], xcrud[order],
  xcrud[start], xcrud[limit], xcrud[task]=list,  plus for a search  xcrud[search]=1,
  xcrud[phrase]=<word>, xcrud[column]=<column or empty for all fields>.
  The answer is the HTML of the table for that page, with a new "key" that must be used next time.
  Pagination = the same POST with xcrud[start] = 0, 10, 20, ... (10 rows per page, as on the site).

What this script does
  1. GET the page once (this starts the site's session and gives the first key and instance).
  2. For each word: POST the search, read the table by column name, then POST start = 10, 20, ...
     until the page has no link to the next block of rows.
  3. 2-4 s pause between requests; identifies itself with CONTACT_EMAIL.
"""
import csv
import os
import logging
import random
import re
import sys
import time
from pathlib import Path

import requests
from bs4 import BeautifulSoup

PAGE_URL = "https://products.pharmacyboardkenya.org/ppb_admin/pages/public_view_retention_products.php"
AJAX_URL = "https://products.pharmacyboardkenya.org/ppb_admin/xcrud/xcrud_ajax.php"
SEARCH_TERMS = ["panadol", "amoxil", "glucophage"]


def _env_email():
    """CONTACT_EMAIL from the project's .env file, if there is one."""
    env = Path(__file__).resolve().parent / ".env"
    if env.is_file():
        for line in env.read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.strip().startswith("CONTACT_EMAIL="):
                return line.split("=", 1)[1].strip().strip('"') or None
    return None


# Which column the word is searched in: "product_trade_name" (brand names only) or "" (all fields,
# as the site's default - also finds the word in ingredients, manufacturers, ...)
SEARCH_COLUMN = "product_trade_name"
OUTPUT = "ppb_register_matches.csv"
CONTACT_EMAIL = os.environ.get("CONTACT_EMAIL") or _env_email() or "your-team-email@example.com"
DELAY = (2, 4)                                         # seconds between requests
MAX_PAGES_PER_TERM = 400
TIMEOUT = 60

COLUMNS = {   # site header -> CSV column (matched ignoring case, spaces and the sort arrow)
    "product registration no": "registration_no",
    "product trade name": "trade_name",
    "inn of api": "inn_of_api",
    "dosage form name": "dosage_form",
    "country of origin": "country_of_origin",
    "local foreign": "local_foreign",
    "mah company name": "mah_company",
    "local technical representative": "local_technical_representative",
    "date of registration": "date_of_registration",
    "date of expiry": "expiry_date",
}
GROUP_OUTPUT = "ppb_register_by_group.csv"
# Other spellings used in registers (British / old INN names). Added to each group's synonyms.
INN_SPELLINGS = {"acyclovir": ["aciclovir"], "furosemide": ["frusemide"], "amoxicillin": ["amoxycillin"],
                 "glibenclamide": ["glyburide"], "salbutamol": ["albuterol"], "cetirizine": ["cetrizine"]}
GROUP_FIELDS = ["group_id", "active_ingredient", "found_by", "registration_no", "trade_name", "inn_of_api",
                "inn_cut_short", "has_other_ingredients", "dosage_form", "country_of_origin", "local_foreign",
                "mah_company", "local_technical_representative", "date_of_registration", "expiry_date"]
OUT_FIELDS = ["search_term", "name_matches", "registration_no", "trade_name", "inn_of_api", "inn_cut_short",
              "dosage_form", "country_of_origin", "local_foreign", "mah_company",
              "local_technical_representative", "date_of_registration", "expiry_date"]

log = logging.getLogger("ppb")


def norm(text):
    return re.sub(r"[^a-z ]", "", re.sub(r"\s+", " ", (text or "").lower())).strip()


def pause():
    time.sleep(random.uniform(*DELAY))


def request(session, method, url, data=None):
    for attempt in range(3):
        try:
            r = session.request(method, url, data=data, timeout=TIMEOUT)
            if r.status_code == 200:
                return r
            log.warning("HTTP %d from %s", r.status_code, url)
            if r.status_code in (403, 429):
                raise SystemExit(f"The site refused the request (HTTP {r.status_code}). Stopping - check before retrying.")
        except requests.RequestException as exc:
            log.warning("Request error (%s), attempt %d/3", exc, attempt + 1)
        time.sleep(5 * (attempt + 1))
    return None


def table_state(soup):
    """The xCRUD hidden settings (key, instance, orderby, order, start, limit, task) and the column ids."""
    state = {i["name"]: i.get("value", "") for i in soup.select("input.xcrud-data[name]")}
    columns = {norm(o.get_text()): o["value"] for o in soup.select("select[name=column] option") if o.get("value")}
    return state, columns


def parse_rows(soup):
    table = soup.select_one("table.xcrud-list")
    if table is None:
        return None
    headers = [COLUMNS.get(norm(th.get_text(" ", strip=True))) for th in table.select("thead th")]
    rows = []
    for tr in table.select("tbody tr"):
        raw = [re.sub(r"[ \t\r\n]+", " ", td.get_text(" ")).strip(" ") for td in tr.find_all("td")]
        cells = [c.replace("\x85", "…") for c in raw]        # &#133; = "…" (Python's strip() would drop \x85)
        if len(cells) != len(headers):                    # "Entries not found."
            continue
        row = {h: cells[i] for i, h in enumerate(headers) if h}
        if row.get("registration_no"):
            # long ingredient lists are cut short by the site and end with "…"
            inn = row.get("inn_of_api", "")
            row["inn_cut_short"] = int(inn.endswith("…"))
            row["inn_of_api"] = inn.rstrip("…").strip()
            rows.append(row)
    return rows


def has_next(soup, start, limit):
    return any(int(a["data-start"]) == start + limit for a in soup.select("ul.pagination a[data-start]")
               if a["data-start"].isdigit())


def post_list(session, state, start, term, column):
    data = {f"xcrud[{k}]": v for k, v in state.items()}
    data.update({"xcrud[task]": "list", "xcrud[start]": start, "xcrud[search]": 1,
                 "xcrud[phrase]": term, "xcrud[column]": column})
    pause()
    return request(session, "POST", AJAX_URL, data)


_CACHE = {}


def cached_search(session, state, term, column):
    """The same word in the same column is fetched only once per run (e.g. amoxicillin for G05 and G23)."""
    key = (term.lower(), column)
    if key not in _CACHE:
        _CACHE[key] = search(session, state, term, column)
    return [dict(r) for r in _CACHE[key]]


def search(session, state, term, column):
    found, seen, start = [], set(), 0
    limit = int(state.get("limit") or 10)
    for page_no in range(1, MAX_PAGES_PER_TERM + 1):
        r = post_list(session, state, start, term, column)
        if r is None:
            log.error("%r: page %d could not be loaded", term, page_no)
            break
        soup = BeautifulSoup(r.text, "html.parser")
        rows = parse_rows(soup)
        if rows is None:
            debug = f"ppb_debug_{re.sub(r'[^a-z0-9]+', '_', term.lower())}.html"
            open(debug, "w", encoding="utf-8").write(r.text)
            log.error("%r: the answer had no table (saved to %s)", term, debug)
            break
        new_state, _ = table_state(soup)
        state.update({k: v for k, v in new_state.items() if k in ("key", "instance")})   # the key changes
        new = [x for x in rows if x["registration_no"] not in seen]
        for x in new:
            seen.add(x["registration_no"])
            x.update(search_term=term, name_matches=int(term.lower() in x.get("trade_name", "").lower()))
        found.extend(new)
        log.info("  %r page %d: %d rows (%d total)", term, page_no, len(rows), len(found))
        if not new or not has_next(soup, start, limit):
            break
        start += limit
    return found


def column_id(columns, name):
    found = next((v for v in columns.values() if v.endswith("." + name) or v == name), None)
    if found is None:
        raise SystemExit(f"Column {name!r} is not in the site's search list: {sorted(columns.values())}")
    return found


def read_basket(path):
    with open(path, newline="", encoding="utf-8-sig") as f:
        rows = [r for r in csv.DictReader(f) if r.get("group_id") and
                (r.get("usable") or "1").strip().lower() not in ("0", "no", "false")]
    split = lambda v: [x.strip() for x in (v or "").split(";") if x.strip()]
    return [{"group_id": r["group_id"].strip(), "ingredient": r["active_ingredient"].strip().lower(),
             "synonyms": split(r.get("synonyms")), "brands": split(r.get("search_terms")) + split(r.get("brands"))}
            for r in rows]


COMBINATION_INN = re.compile(r"&|\+|\band\b|,|/|\bwith\b", re.I)


def by_group(session, state, columns, basket_path):
    inn_col, name_col = column_id(columns, "inn_of_api"), column_id(columns, "product_trade_name")
    out = []
    for g in read_basket(basket_path):
        parts = [p for p in re.split(r"[-+/]", g["ingredient"]) if p]
        stems = [p[:6] for p in parts]                     # amoxic, clavul: matches "clavulanic acid" too
        inn_words = list(dict.fromkeys([parts[0], *g["synonyms"], *INN_SPELLINGS.get(parts[0], [])]))
        log.info("Group %s (%s)", g["group_id"], g["ingredient"])
        found = {}
        for word in inn_words:
            for r in cached_search(session, state, word, inn_col):
                inn = r.get("inn_of_api", "").lower()
                # combination groups: every part must be in the ingredient text (unless the site cut it short)
                if len(parts) > 1 and not r.get("inn_cut_short") and not all(st in inn for st in stems):
                    continue
                found.setdefault(r["registration_no"], dict(r, found_by=f"inn:{word}"))
        ingredient_words = {letters for w in inn_words for letters in [re.sub(r"[^a-z]", "", w.lower())]}
        for word in dict.fromkeys(b.lower() for b in g["brands"]):
            if re.sub(r"[^a-z]", "", word) in ingredient_words or len(word) < 4:
                continue                                   # the ingredient itself was searched above
            for r in cached_search(session, state, word, name_col):
                found.setdefault(r["registration_no"], dict(r, found_by=f"trade_name:{word}"))
        for r in found.values():
            # more ingredients than the group's own (e.g. "PARACETAMOL, CODEINE" in the paracetamol group;
            # "ARTEMETHER & LUMEFANTRINE" is not flagged in the artemether-lumefantrine group)
            joins = len(COMBINATION_INN.findall(r.get("inn_of_api", "")))
            r.update(group_id=g["group_id"], active_ingredient=g["ingredient"],
                     has_other_ingredients=int(joins > len(parts) - 1))
            out.append(r)
        log.info("  %s: %d registered products", g["group_id"], len(found))
    with open(GROUP_OUTPUT, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=GROUP_FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(out)
    log.info("%d rows saved to %s", len(out), GROUP_OUTPUT)


def main(terms):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    session = requests.Session()
    session.headers.update({"User-Agent": f"NairobiPharmacyResearch/1.0 (contact: {CONTACT_EMAIL})",
                            "X-Requested-With": "XMLHttpRequest", "Referer": PAGE_URL})
    r = request(session, "GET", PAGE_URL)
    if r is None:
        raise SystemExit("The register page could not be loaded.")
    state, columns = table_state(BeautifulSoup(r.text, "html.parser"))
    if not state.get("key") or not state.get("instance"):
        open("ppb_debug_start.html", "w", encoding="utf-8").write(r.text)
        raise SystemExit("The table settings (key/instance) were not found (page saved to ppb_debug_start.html).")
    if terms[:1] == ["--basket"]:
        basket = terms[1] if len(terms) > 1 else str(Path(__file__).resolve().parent / "config" / "basket.csv")
        return by_group(session, state, columns, basket)
    column = column_id(columns, SEARCH_COLUMN) if SEARCH_COLUMN else ""
    log.info("Searching in %s, %s rows per page", column or "all fields", state.get("limit"))
    all_rows = []
    for term in terms:
        log.info("Searching %r", term)
        all_rows.extend(search(session, state, term, column))
    with open(OUTPUT, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=OUT_FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(all_rows)
    log.info("%d rows saved to %s", len(all_rows), OUTPUT)


if __name__ == "__main__":
    main(sys.argv[1:] or SEARCH_TERMS)
