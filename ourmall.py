"""Our Mall Pharmacy (ourmallpharmacy.com) - written from the website (HAR file, 9 Nov 2026).

How the website works:
  A Next.js website. Its whole product catalogue (1,867 products on 9 Nov 2026) is one JSON list inside
  one of the JavaScript files every visitor's browser downloads (e.g. /_next/static/chunks/0dz1iq8nkvav6.js;
  the name changes when the site is rebuilt). The search box does not ask a server: it filters that list
  in the browser by product name, category, SKU and tags.
  Each product has: id, name, slug (page = /product/<slug>/), price, regular_price, in_stock,
  stock_quantity, category_name, sku, tags.

What this scraper does:
  1. GET https://ourmallpharmacy.com/shop/ and read the list of JavaScript files it loads.
  2. Download them one by one (1-2 s apart) until the one with the catalogue is found - usually a handful
     of requests per week in total.
  3. Search every basket word in that list exactly like the site's search box (no further requests).

Things to know:
  - The catalogue is part of the site's build: prices and stock only change when the owners rebuild the
    site. The date of the file (Last-Modified) is written to the log every run; there is a WARNING when it
    is older than 7 days (accepted for this project: prices do not need to change every week).
  - Some prices are per tablet, others per pack. When the name ends with what one price buys
    ("... 100 Tablet", "... Pack", "... Bottle") that is used. Tablets/capsules without such an ending
    (e.g. "Ibuprofen 200mg Tabs 84S" KSh 5) get price_basis = 'unit_unknown' (no price per tablet).
  - No prescription flag on this site (rx_only stays empty).
  - HTTP 403 / 429 or a firewall page: the pharmacy stops at once (no work-arounds).
"""
import html as htmllib
import json
import logging
import random
import re
import time
import unicodedata
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urljoin

import requests

from config import settings
from processing.cleaning import clean_text, to_price
from processing.normalization import parse_form

SITE = "ourmall_ke"
NAME = "OurMall"

BASE_URL = "https://ourmallpharmacy.com"
SHOP_URL = BASE_URL + "/shop/"
TIMEOUT = (20, 90)                  # the catalogue file is about 7 MB
STALE_DAYS = 7
PER_PIECE_END = re.compile(r"\b(tablets?|capsules?|caplets?)\s*$", re.I)
PER_PACK_END = re.compile(r"\b(packs?|bottles?|tubes?|box(es)?|vials?|sachets?|pieces?|kits?|pcs)\s*$", re.I)

log = logging.getLogger(NAME)


class Blocked(Exception):
    """The site refuses automated access. Stop - do not retry or work around it."""


def get(session, url):
    for attempt in range(3):
        try:
            r = session.get(url, timeout=TIMEOUT)
        except requests.RequestException as exc:
            log.warning("  %s (attempt %d/3)", exc, attempt + 1)
            time.sleep(5 * 2 ** attempt)
            continue
        low = r.text[:3000].lower()
        if r.status_code in (403, 429) or "just a moment" in low or "sucuri website firewall" in low:
            raise Blocked(f"HTTP {r.status_code} - the site refuses automated access. Stop and check with your "
                          "supervisor; do not try to get around it.")
        if r.status_code == 200:
            return r
        log.warning("  HTTP %d for %s (attempt %d/3)", r.status_code, url, attempt + 1)
        time.sleep(5 * 2 ** attempt)
    raise RuntimeError(f"no answer after 3 tries: {url}")


def catalogue_from_js(js):
    """The product list inside  JSON.parse('[{...}]')  of a JavaScript file, or None."""
    if '"category_name"' not in js:
        return None
    start = js.find("JSON.parse('[")
    if start < 0:
        return None
    start += len("JSON.parse('")
    end = js.find("]')", start)
    literal = js[start:end + 1]
    # a JavaScript '...' string: \\ = backslash, \' = quote; the rest is JSON as it is
    text = literal.replace("\\\\", "\x00").replace("\\'", "'").replace("\x00", "\\")
    data = json.loads(text)
    return data if isinstance(data, list) and data and "price" in data[0] else None


def load_catalogue(session):
    """(products, last_modified) from the site."""
    page = get(session, SHOP_URL).text
    scripts = list(dict.fromkeys(re.findall(r'<script[^>]+src="([^"]+?\.js[^"]*)"', page)))
    log.info("Shop page lists %d JavaScript files; looking for the catalogue...", len(scripts))
    for src in scripts:
        time.sleep(1 + random.uniform(0, 1))
        r = get(session, urljoin(BASE_URL, src))
        products = catalogue_from_js(r.text)
        if products:
            modified = r.headers.get("Last-Modified")
            log.info("Catalogue: %d products in %s (file date: %s)", len(products), src, modified or "unknown")
            if modified:
                try:
                    age = (datetime.now(timezone.utc) - parsedate_to_datetime(modified)).days
                    if age > STALE_DAYS:
                        log.warning("Catalogue file is %d days old: prices and stock are as of %s", age, modified)
                except (TypeError, ValueError):
                    pass
            return products, modified
    raise RuntimeError("no JavaScript file with the product catalogue was found (the site may have changed)")


def norm(text):
    text = unicodedata.normalize("NFKD", htmllib.unescape(str(text or "")).lower())
    return "".join(c for c in text if not unicodedata.combining(c))


def matches(product, term):
    """The site's own search rule: the word in the name, category, SKU or one of the tags."""
    t = norm(term.strip())
    return bool(t) and (t in norm(product.get("name")) or t in norm(product.get("category_name"))
                        or t in norm(product.get("sku")) or any(t in norm(tag) for tag in product.get("tags") or []))


def price_basis(name, price):
    if price is None:
        return None
    if PER_PIECE_END.search(name or ""):
        return "unit"
    if PER_PACK_END.search(name or ""):
        return "pack_assumed"
    if parse_form(name or "") in ("tablet", "capsule"):
        return "unit_unknown"
    return "pack_assumed"


def item_to_row(item, term):
    name = clean_text(htmllib.unescape(item.get("name") or ""))
    price = to_price(item.get("price"))
    regular = to_price(item.get("regular_price"))
    qty = item.get("stock_quantity")
    in_stock = item.get("in_stock")
    return {
        "listing_id": str(item.get("id")) if item.get("id") is not None else name,
        "url": f"{BASE_URL}/product/{item['slug']}/" if item.get("slug") else None,
        "title_raw": name,
        "brand_name": None,
        "price": price,
        "price_old": regular if regular is not None and price is not None and regular > price else None,
        "currency": "KES" if price is not None else None,
        "in_stock": int(in_stock) if isinstance(in_stock, bool) else (int(qty > 0) if isinstance(qty, (int, float)) else None),
        "stock_qty": qty if isinstance(qty, (int, float)) else None,
        "rx_only": None,                      # the site has no prescription flag
        "price_basis": price_basis(name, price),
        "search_term": term,
    }


def collect(basket, skip=frozenset()):
    """Yield (group, search_term, rows, error) for every search word in the basket."""
    session = requests.Session()
    session.headers.update({"User-Agent": settings.USER_AGENT})
    products, _ = load_catalogue(session)
    for group in basket:
        log.info("Group %s (%s): %s", group["group_id"], group["active_ingredient"], group["search_terms"])
        for term in group["search_terms"]:
            if (group["group_id"], term) in skip:
                log.info("  skipping %r (already collected this week)", term)
                continue
            found = [p for p in products if matches(p, term)]
            log.info("  %r: %d products", term, len(found))
            yield group, term, [item_to_row(p, term) for p in found], None
