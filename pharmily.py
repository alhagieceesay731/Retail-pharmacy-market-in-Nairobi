"""Pharmily (pharmily.co.ke) - written from the page code of pharmily.co.ke (HAR file, 9 Nov 2026).

How the website works:
  The search box on every page calls
      GET https://pharmily.co.ke/products-search?search=<word>
  and the answer is a JSON list of products. The page itself uses these fields of each product:
      name, slug (product page = https://pharmily.co.ke/<slug>), sku, sale_price (the price shown),
      price + discount (the old price when discounted), stock / in_stock / status (out of stock),
      is_prescription (1 = "Upload Prescription").
  No login, token or browser is needed.

Rules of this scraper:
  - 3-5 seconds pause between requests; identifies itself with CONTACT_EMAIL (settings.USER_AGENT).
  - HTTP 403 / 429, or a Cloudflare page instead of JSON, means the site refuses automated access:
    the whole pharmacy stops at once (no retrying, no work-arounds).
  - Other errors: up to 3 tries, waiting 5/10/20 s.

PRICE UNIT (checked 10 Nov 2026): Pharmily prices some tablets per tablet and others per pack, and
neither the search answer nor the product page says which (e.g. "Augmentin 375mg Tablets 20s" KSh 99,
"Augmentin 625mg Tablets 14s" KSh 1,499, both shown simply as "Ksh"). Tablets and capsules from its
pharmacy stock list (numeric product codes such as 1100599) therefore get price_basis = 'unit_unknown':
the price is stored as shown, but no price per tablet is calculated and they stay out of analysis_ready.
Products from its online catalogue (codes like "nur-17155880974770") are priced per pack.

Checked against the live site on 9-10 Nov 2026: the search answers automated requests and returns all
matches (the log still warns if a search ever looks cut off).
"""
import logging
import random
import re
import time

import requests

from config import settings
from processing.cleaning import clean_text, to_flag, to_price
from processing.normalization import parse_form

SITE = "pharmily_ke"
NAME = "Pharmily"

BASE_URL = "https://pharmily.co.ke"
SEARCH_URL = BASE_URL + "/products-search"
DELAY_SECONDS = 3          # pause = 3 + random(0..2) seconds -> 3-5 s
JITTER_SECONDS = 2
MAX_RETRIES = 3
TIMEOUT = (20, 30)
CATALOGUE_SKU = re.compile(r"^[a-z]{3}-\d+$")       # e.g. nur-17155880974770: priced per pack
CAP_SUSPECT = {10, 12, 15, 16, 20, 24, 25, 30, 40, 48, 50, 100}   # result counts that may mean "cut off"

log = logging.getLogger(NAME)


class Blocked(Exception):
    """The site refuses automated access. Stop - do not retry or work around it."""


def polite_sleep():
    time.sleep(DELAY_SECONDS + random.uniform(0, JITTER_SECONDS))


def products_from(data):
    """The answer is a list of products; accept {"data": [...]} / {"products": [...]} too."""
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in ("data", "products", "results", "items"):
            if isinstance(data.get(key), list):
                return data[key]
    return None


def fetch(session, term):
    """Products for one search word. Raises Blocked when the site refuses automated access."""
    for attempt in range(MAX_RETRIES):
        try:
            r = session.get(SEARCH_URL, params={"search": term}, timeout=TIMEOUT)
        except requests.RequestException as exc:
            log.warning("  %r: %s (attempt %d/%d)", term, exc, attempt + 1, MAX_RETRIES)
            time.sleep(5 * 2 ** attempt)
            continue
        if r.status_code in (403, 429):
            raise Blocked(f"HTTP {r.status_code} - Pharmily refuses automated access. Stop and check with your "
                          "supervisor; do not try to get around it.")
        if r.status_code != 200:
            log.warning("  %r: HTTP %d (attempt %d/%d)", term, r.status_code, attempt + 1, MAX_RETRIES)
            time.sleep(5 * 2 ** attempt)
            continue
        try:
            data = r.json()
        except ValueError:
            if "cloudflare" in r.text.lower() or "just a moment" in r.text.lower():
                raise Blocked("Cloudflare answered with a check page instead of data - Pharmily refuses automated "
                              "access. Stop and check with your supervisor.")
            raise RuntimeError(f"the answer was not JSON (content-type {r.headers.get('content-type')})")
        items = products_from(data)
        if items is None:
            raise RuntimeError(f"unexpected answer: {str(data)[:200]}")
        return items
    raise RuntimeError(f"no answer after {MAX_RETRIES} tries")


def stock_of(item):
    """(in_stock, stock_qty) the way the page decides 'Out of Stock'."""
    qty = item.get("stock")
    try:
        qty = float(qty) if qty is not None and qty != "" else None
    except (TypeError, ValueError):
        qty = None
    if item.get("in_stock") is False or str(item.get("status") or "").lower() == "out_of_stock":
        return 0, qty
    if qty is not None:
        return int(qty > 0), qty
    if item.get("in_stock") is True:
        return 1, None
    return None, None


def unit_unclear(name, sku):
    """True for tablets/capsules whose price may be per tablet or per pack (see the top of this file)."""
    return parse_form(name or "") in ("tablet", "capsule") and not CATALOGUE_SKU.match(str(sku or "").strip())


def item_to_row(item, term):
    """One product -> standard fields. Fields Pharmily does not provide stay None."""
    price = to_price(item.get("sale_price"))
    if price is None:
        price = to_price(item.get("price"))
    old = to_price(item.get("price"))
    in_stock, stock_qty = stock_of(item)
    slug = clean_text(item.get("slug"))
    return {
        "listing_id": clean_text(item.get("sku")) or clean_text(item.get("id")) or slug,
        "url": f"{BASE_URL}/{slug.lstrip('/')}" if slug else None,
        "title_raw": item.get("name"),
        "brand_name": None,                # not in the search answer
        "price": price,
        "price_old": old if old is not None and price is not None and old > price else None,
        "currency": "KES" if price is not None else None,
        "in_stock": in_stock,
        "stock_qty": stock_qty,
        "rx_only": to_flag(item.get("is_prescription")),
        "price_basis": None if price is None else
        ("unit_unknown" if unit_unclear(item.get("name"), item.get("sku")) else "pack_assumed"),
        "search_term": term,
    }


def collect(basket, skip=frozenset()):
    """Yield (group, search_term, rows, error) for every search word in the basket."""
    session = requests.Session()
    session.headers.update({"User-Agent": settings.USER_AGENT, "Accept": "application/json, text/plain, */*",
                            "X-Requested-With": "XMLHttpRequest", "Referer": BASE_URL + "/"})
    for group in basket:
        log.info("Group %s (%s): %s", group["group_id"], group["active_ingredient"], group["search_terms"])
        for term in group["search_terms"]:
            if (group["group_id"], term) in skip:
                log.info("  skipping %r (already collected this week)", term)
                continue
            if len(term) < 3:                    # the site only searches 3+ letters
                yield group, term, [], None
                continue
            polite_sleep()
            try:
                items = fetch(session, term)
            except Blocked:
                raise                            # stops Pharmily; the other pharmacies still run
            except Exception as exc:
                yield group, term, [], str(exc)
                continue
            if len(items) in CAP_SUSPECT:
                log.warning("  %r: exactly %d products - the search may show only the first %d",
                            term, len(items), len(items))
            log.info("  %r: %d products", term, len(items))
            yield group, term, [item_to_row(i, term) for i in items], None
