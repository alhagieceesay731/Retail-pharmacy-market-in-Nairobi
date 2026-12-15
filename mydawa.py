"""MyDawa (mydawa.com) - written from the website's own code (HAR file, 9 Nov 2026).

How the website works:
  1. GET https://mydawa.com/                     starts the session (cookies)
  2. GET https://mydawa.com/api/antiforgery/token  -> {"token": "...", "headerName": "X-XSRF-TOKEN"}
     (a standard ASP.NET security token every visitor's browser fetches; kept in memory only)
  3. POST https://mydawa.com/productlisting  with JSON
        {"query": "<word>", "productSearch": true, "page": 0, 1, ..., "pageSize": 24}
     and the token in the header. The answer: {"success": true, "total": N, "products": [...]}.
     Each product has: itemNo, name, price, discountedPrice, stock, inStock, prescriptionRequired,
     brands.brandName, molecularComposition, salesUnitOfMeasureLabel, url.
     (The home page calls the same address with {"query": "products", "productSearch": false};
     the search box's "View all results" page /search?parameter=<word> lists the same products.)

Rules of this scraper:
  - 3-5 seconds pause between requests; identifies itself with CONTACT_EMAIL (settings.USER_AGENT).
  - The site is behind the Sucuri firewall. HTTP 403 / 429, or a firewall page instead of JSON, means
    it refuses automated access: the whole pharmacy stops at once (no retrying, no work-arounds).
  - 400 / 401 (token expired): a new token once, then retry. Other errors: up to 3 tries.

Checked against the live site on 9-10 November 2026 (full runs of all 74 search words).
"""
import logging
import random
import time
from collections import Counter

import requests

from config import settings
from processing.cleaning import clean_text, to_flag, to_price

SITE = "mydawa_ke"
NAME = "MyDawa"

BASE_URL = "https://mydawa.com"
TOKEN_URL = BASE_URL + "/api/antiforgery/token"
LISTING_URL = BASE_URL + "/productlisting"
PAGE_SIZE = 24
MAX_PAGES = 20
DELAY_SECONDS = 3          # pause = 3 + random(0..2) seconds -> 3-5 s
JITTER_SECONDS = 2
MAX_RETRIES = 3
TIMEOUT = (20, 30)

log = logging.getLogger(NAME)


class Blocked(Exception):
    """The site refuses automated access. Stop - do not retry or work around it."""


class TokenExpired(Exception):
    pass


def polite_sleep():
    time.sleep(DELAY_SECONDS + random.uniform(0, JITTER_SECONDS))


def check_blocked(r):
    text = (r.text or "")[:3000].lower()
    if r.status_code in (403, 429) or "sucuri website firewall" in text or "access denied" in text:
        raise Blocked(f"HTTP {r.status_code} - MyDawa refuses automated access. Stop and check with your "
                      "supervisor; do not try to get around it.")


def start_session():
    """start_session_once(), tried up to MAX_RETRIES times when the network is slow (waits 15 / 30 s).
    A refusal (Blocked) is never retried."""
    for attempt in range(MAX_RETRIES):
        try:
            return start_session_once()
        except (requests.ConnectionError, requests.Timeout) as exc:
            if attempt == MAX_RETRIES - 1:
                raise
            log.warning("Could not open mydawa.com (%s); trying again (%d/%d)", exc, attempt + 2, MAX_RETRIES)
            time.sleep(15 * 2 ** attempt)


def start_session_once():
    """Session with cookies and the antiforgery token, as the browser does on every visit."""
    session = requests.Session()
    session.headers.update({"User-Agent": settings.USER_AGENT, "Accept": "*/*",
                            "X-Requested-With": "XMLHttpRequest", "Referer": BASE_URL + "/",
                            "Origin": BASE_URL})
    r = session.get(BASE_URL + "/", timeout=TIMEOUT)
    check_blocked(r)
    r.raise_for_status()
    polite_sleep()
    r = session.get(TOKEN_URL, params={"_": int(time.time() * 1000)}, timeout=TIMEOUT)
    check_blocked(r)
    r.raise_for_status()
    try:
        data = r.json()
    except ValueError:
        raise Blocked("the token address did not answer with JSON - probably the firewall. Stop and check.")
    session.headers[data.get("headerName") or "X-XSRF-TOKEN"] = data["token"]
    log.info("Session started (security token received).")
    return session


def fetch_page(session, term, page_no):
    payload = {"query": term, "productSearch": True, "page": page_no, "pageSize": PAGE_SIZE}
    for attempt in range(MAX_RETRIES):
        try:
            r = session.post(LISTING_URL, json=payload, timeout=TIMEOUT)
        except requests.RequestException as exc:
            log.warning("  %r page %d: %s (attempt %d/%d)", term, page_no + 1, exc, attempt + 1, MAX_RETRIES)
            time.sleep(5 * 2 ** attempt)
            continue
        check_blocked(r)
        if r.status_code in (400, 401):
            raise TokenExpired()
        if r.status_code != 200:
            log.warning("  %r page %d: HTTP %d (attempt %d/%d)", term, page_no + 1, r.status_code, attempt + 1,
                        MAX_RETRIES)
            time.sleep(5 * 2 ** attempt)
            continue
        try:
            data = r.json()
        except ValueError:
            raise Blocked("the answer was not JSON - probably the firewall. Stop and check.")
        if not data.get("success", True) or not isinstance(data.get("products"), list):
            raise RuntimeError(f"unexpected answer: {str(data)[:200]}")
        return data
    raise RuntimeError(f"no answer after {MAX_RETRIES} tries")


def search_term(state, term):
    """All products for one search word, page by page. Returns (items, error)."""
    items, seen, total = [], set(), None
    for page_no in range(MAX_PAGES):
        polite_sleep()
        try:
            try:
                data = fetch_page(state["session"], term, page_no)
            except TokenExpired:
                log.warning("Token rejected; starting a new session and retrying once.")
                state["session"] = start_session()
                data = fetch_page(state["session"], term, page_no)
        except Blocked:
            raise
        except Exception as exc:
            return items, f"page {page_no + 1}: {exc}"
        total = data.get("total")
        new = [p for p in data["products"] if p.get("itemNo") not in seen]
        seen.update(p.get("itemNo") for p in new)
        items.extend(new)
        log.info("  %r page %d: %d products (%d of %s)", term, page_no + 1, len(new), len(items), total)
        if not new or (total is not None and len(items) >= total):
            break
    return items, None


# salesUnitOfMeasureLabel = what one price buys. Seen in week 2026-W46: Packets 1135, Bottles 61, Tablets 20,
# Pieces 15, TUBE 11, Boxes 7, Capsules 3, Vial 3. "Tablets"/"Capsules" = the site says the price is per piece
# (e.g. "Glucophage 1000mg Tablets 60's" KSh 12). Everything else is one pack, bottle, tube, box or vial.
PER_PIECE_UNITS = {"tablet", "tablets", "capsule", "capsules"}


def price_basis(price, unit_label):
    if price is None:
        return None
    return "unit" if str(unit_label or "").strip().lower() in PER_PIECE_UNITS else "pack_assumed"


def item_to_row(item, term):
    """One product -> standard fields. Fields MyDawa does not provide stay None."""
    full = to_price(item.get("price"))
    sale = to_price(item.get("discountedPrice"))
    price = sale if sale is not None else full
    stock = item.get("stock")
    in_stock = to_flag(item.get("inStock"))
    if in_stock is None and isinstance(stock, (int, float)):
        in_stock = int(stock > 0)
    url = clean_text(item.get("url")) or (f"/products/{item['webslug']}" if item.get("webslug") else None)
    return {
        "listing_id": clean_text(item.get("itemNo")) or clean_text(item.get("id")),
        "url": BASE_URL + url if url and url.startswith("/") else url,
        "title_raw": item.get("name"),
        "brand_name": (item.get("brands") or {}).get("brandName"),
        "price": price,
        "price_old": full if sale is not None and full is not None and full > sale else None,
        "currency": "KES" if price is not None else None,
        "in_stock": in_stock,
        "stock_qty": stock if isinstance(stock, (int, float)) else None,
        "rx_only": to_flag(item.get("prescriptionRequired")),
        "price_basis": price_basis(price, item.get("salesUnitOfMeasureLabel")),
        "ingredient_hint": clean_text(item.get("molecularComposition")),   # MyDawa's own ingredient field
        "search_term": term,
    }


def collect(basket, skip=frozenset()):
    """Yield (group, search_term, rows, error) for every search word in the basket."""
    state = {"session": start_session()}
    units = Counter()
    try:
        for group in basket:
            log.info("Group %s (%s): %s", group["group_id"], group["active_ingredient"], group["search_terms"])
            for term in group["search_terms"]:
                if (group["group_id"], term) in skip:
                    log.info("  skipping %r (already collected this week)", term)
                    continue
                items, error = search_term(state, term)
                units.update(clean_text(i.get("salesUnitOfMeasureLabel")) or "-" for i in items)
                yield group, term, [item_to_row(i, term) for i in items], error
    finally:
        if units:   # how MyDawa labels what one price buys (e.g. Packets) - shows whether prices are per pack
            log.info("Price units seen: %s", dict(units.most_common()))
