"""PharmaPlus Kenya - taken from Pharmaplus_scraper.ipynb, updated for the website change of November 2026.

How the website works:
  1. A headless Chromium opens a search page of https://shop.pharmaplus.co.ke/ . The page's own
     JavaScript calls the search API; we note how it does that. No login or API key: it is what every
     visitor gets, and it is kept in memory only.
       - since 8 Nov 2026 (seen in Chrome): the shop calls its own address,
         https://shop.pharmaplus.co.ke/api/bff/ecm/read_live_search/fetch?...&_user_id_=<guest number>,
         with no Authorization header. We copy the guest number and the browser's cookies.
       - before (the notebook): https://webpool.pharmaplus.co.ke/ecmws/read_live_search/fetch with an
         "Authorization" header. Still supported, in case the site goes back.
  2. GET <search API>?keyword=<word>&page=<0,1,..>&size=24 returns the same JSON as before:
     {"content": [products], "page": {"totalPages": N}}.
  3. 401/403 -> open the shop again once and retry. Other errors -> up to 4 tries, waiting 5/10/20 s.
  4. 2-5 seconds pause after every page.

Playwright is needed only for step 1. The data itself comes from the JSON API with requests.
"""
import logging
import random
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qs, urlparse

import requests

from config import settings
from processing.cleaning import clean_text, to_flag, to_price

SITE = "pharmaplus_ke"
NAME = "PharmaPlus"

SHOP_URL = "https://shop.pharmaplus.co.ke/"
BOOTSTRAP_URL = SHOP_URL + "products/search/paracetamol"     # a search page makes the shop call the API
SEARCH_PATH = "read_live_search/fetch"
BFF_API_URL = SHOP_URL + "api/bff/ecm/read_live_search/fetch"  # since Nov 2026
API_URL = "https://webpool.pharmaplus.co.ke/ecmws/read_live_search/fetch"   # before (notebook)
API_HOST = "webpool.pharmaplus.co.ke"
PAGE_SIZE = 24
MAX_PAGES = 100
DELAY_SECONDS = 2          # pause = 2 + random(0..3) seconds  -> 2-5 s
JITTER_SECONDS = 3
MAX_RETRIES = 4
TIMEOUT = (20, 30)         # (connect, read) seconds
TOKEN_ATTEMPTS = 3         # opening the shop to see how it searches: tries, with a pause in between
TOKEN_RETRY_WAIT = 60      # seconds

log = logging.getLogger(NAME)


class AuthExpired(Exception):
    """The API answered 401/403: the access is stale."""


# ---------------------------------------------------------------- step 1: how to call the API
def access_from_requests(seen, cookies):
    """seen = [(url, headers)] of the shop's search calls. Returns what requests needs to call the API:
    {"api_url", "headers", "params", "cookies"}, or None if no usable call was seen."""
    for url, headers in seen:                           # old way: Authorization header to webpool
        if API_HOST in url and headers.get("authorization"):
            return {"api_url": API_URL, "params": {}, "cookies": {},
                    "headers": {"Authorization": headers["authorization"],
                                "Accept": headers.get("accept", "application/json, text/plain, */*"),
                                "Origin": SHOP_URL.rstrip("/"), "Referer": SHOP_URL,
                                "User-Agent": settings.USER_AGENT}}
    for url, headers in seen:                           # new way: the shop's own /api/bff/ address
        if "/api/bff/" in url:
            user_id = parse_qs(urlparse(url).query).get("_user_id_", [None])[0]
            return {"api_url": BFF_API_URL, "params": {"_user_id_": user_id} if user_id else {},
                    "cookies": dict(cookies),
                    "headers": {"Accept": headers.get("accept", "application/json, text/plain, */*"),
                                "Referer": BOOTSTRAP_URL, "User-Agent": settings.USER_AGENT}}
    return None


def _capture_access():
    from playwright.sync_api import sync_playwright   # only needed here

    log.info("Opening the shop in headless Chromium to see how it searches...")
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, args=["--no-sandbox"])
        try:
            context = browser.new_context(viewport={"width": 1366, "height": 800})
            page = context.new_page()
            seen = []
            context.on("request", lambda r: seen.append(r) if SEARCH_PATH in r.url else None)
            page.goto(BOOTSTRAP_URL, wait_until="domcontentloaded", timeout=60_000)
            for _ in range(30):                 # wait up to ~30 s for the page's own search call
                page.wait_for_timeout(1000)
                if seen:
                    break
            page.wait_for_timeout(2000)
            calls = [(r.url, r.all_headers()) for r in seen]
            cookies = {c["name"]: c["value"] for c in context.cookies() if "pharmaplus" in c.get("domain", "")}
        finally:
            browser.close()
    access = access_from_requests(calls, cookies)
    if not access:
        raise RuntimeError(f"The shop made no usable search call ({len(calls)} search requests seen).")
    return access


def get_access():
    """How to call the API. Uses PHARMAPLUS_AUTH_TOKEN from .env if set (old webpool API), otherwise
    opens the shop. A slow page is tried again after a pause."""
    if settings.PHARMAPLUS_AUTH_TOKEN:
        access = access_from_requests([(API_URL, {"authorization": settings.PHARMAPLUS_AUTH_TOKEN})], {})
    else:
        # Playwright's sync API cannot run inside an asyncio loop; a worker thread avoids that everywhere.
        for attempt in range(1, TOKEN_ATTEMPTS + 1):
            try:
                with ThreadPoolExecutor(max_workers=1) as pool:
                    access = pool.submit(_capture_access).result()
                break
            except Exception as exc:
                if attempt == TOKEN_ATTEMPTS:
                    raise
                log.warning("Attempt %d/%d to open the shop failed (%s). Trying again in %d s...",
                            attempt, TOKEN_ATTEMPTS, exc, TOKEN_RETRY_WAIT)
                time.sleep(TOKEN_RETRY_WAIT)
    log.info("Search API: %s%s", access["api_url"],
             f" (guest {access['params']['_user_id_']})" if access["params"].get("_user_id_") else "")
    return access


# ---------------------------------------------------------------- step 2: API pages
def polite_sleep():
    time.sleep(DELAY_SECONDS + random.uniform(0, JITTER_SECONDS))


def fetch_page(session, access, term, page_no):
    params = {"keyword": term, "page": page_no, "size": PAGE_SIZE, **access["params"]}
    for attempt in range(MAX_RETRIES):
        try:
            r = session.get(access["api_url"], params=params, headers=access["headers"],
                            cookies=access["cookies"], timeout=TIMEOUT)
        except requests.RequestException as exc:
            log.warning("Request error for %r page %d: %s", term, page_no, exc)
        else:
            if r.status_code == 200:
                try:
                    return r.json()
                except ValueError:
                    log.warning("Non-JSON answer for %r page %d", term, page_no)
            elif r.status_code in (401, 403):
                raise AuthExpired(f"HTTP {r.status_code}")
            else:
                log.warning("HTTP %d for %r page %d", r.status_code, term, page_no)
        if attempt < MAX_RETRIES - 1:
            time.sleep(5 * 2 ** attempt)
    return None


def search_term(session, state, term):
    """All products for one search word. Returns (items, error)."""
    items, page_no, total_pages = [], 0, 1
    while page_no < total_pages and page_no < MAX_PAGES:
        try:
            data = fetch_page(session, state["access"], term, page_no)
        except AuthExpired:
            log.warning("Access rejected; opening the shop again and retrying once.")
            state["access"] = get_access()
            data = fetch_page(session, state["access"], term, page_no)   # a second rejection stops the site
        if data is None:
            polite_sleep()
            return items, f"page {page_no} failed after {MAX_RETRIES} tries"
        page_info = data.get("page") if isinstance(data.get("page"), dict) else {}
        try:
            total_pages = int(page_info.get("totalPages", 1))
        except (TypeError, ValueError):
            total_pages = 1
        items.extend(i for i in (data.get("content") or []) if isinstance(i, dict))
        log.info("  %r page %d/%d: %d items so far", term, page_no + 1, max(total_pages, 1), len(items))
        page_no += 1
        polite_sleep()
    return items, None


# ---------------------------------------------------------------- step 3: standard row
def item_to_row(item, term):
    """One API product -> standard fields. Fields PharmaPlus does not provide stay None."""
    stock = item.get("in_stock")
    if isinstance(stock, bool):
        in_stock, stock_qty = int(stock), None
    elif isinstance(stock, (int, float)):
        in_stock, stock_qty = int(stock > 0), stock
    else:
        in_stock, stock_qty = None, None
    flag = to_flag(item.get("selling_uom_below_pack_size"))   # 1 = price per piece, 0 = price per pack
    price = to_price(item.get("price"))
    return {
        "listing_id": clean_text(item.get("product_code")) or clean_text(item.get("product_key")),
        "url": None,                       # the notebook never shows a product-page address
        "title_raw": item.get("item_name"),
        "brand_name": item.get("brand"),
        "price": price,
        "price_old": to_price(item.get("promo_original_value")),
        "currency": "KES" if price is not None else None,
        "in_stock": in_stock,
        "stock_qty": stock_qty,
        "rx_only": to_flag(item.get("requires_prescription")),
        "price_basis": None if flag is None else ("unit" if flag else "pack"),
        "search_term": term,
    }


def collect(basket, skip=frozenset()):
    """Yield (group, search_term, rows, error) for every search word in the basket."""
    session = requests.Session()
    state = {"access": get_access()}
    for group in basket:
        log.info("Group %s (%s): %s", group["group_id"], group["active_ingredient"], group["search_terms"])
        for term in group["search_terms"]:
            if (group["group_id"], term) in skip:
                log.info("  skipping %r (already collected this week)", term)
                continue
            items, error = search_term(session, state, term)
            yield group, term, [item_to_row(i, term) for i in items], error
