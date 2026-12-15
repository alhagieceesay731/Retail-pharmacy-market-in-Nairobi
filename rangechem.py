"""RangeChem - taken from RangeChem_Scraper.ipynb.

How the website works (unchanged from the notebook):
  * The search page https://www.rangechem.co.ke/search?q=<word> is built by JavaScript, so a
    headless Chromium (Playwright) is needed to see the products.
  * The script waits until prices ("KES ...") or a "no results" message appear, scrolls down until
    no new prices appear, and clicks "Next"/"Load more" if present (at most 5 pages per word).
  * Product cards are found from the prices: from each price, it climbs up to the repeated block
    (the card) and reads name, price (struck-through old prices are ignored), stock button,
    rating, prescription label, pack label ("Box 10") and product link.
  * 3-5 seconds pause between page loads; 2 tries per word.

Changes from the notebook (see README):
  * the page heading 'Search results for "..."' is no longer taken as a product name
    (it happened when a search returned a single product);
  * a price of 0 is stored as "no price" (unavailable items showed KES 0);
  * brand is not guessed from the first word any more (the site shows no brand) -> brand_name NULL;
  * debug HTML is written to logs/ instead of /content/.
"""
import logging
import random
import re
import time
from urllib.parse import quote_plus, urljoin

from bs4 import BeautifulSoup

from config import settings
from processing.cleaning import to_price
from processing.normalization import pack_from_label

SITE = "rangechem_ke"
NAME = "RangeChem"

BASE_URL = "https://www.rangechem.co.ke"
SEARCH_URL = BASE_URL + "/search?q={q}"

DELAY_SECONDS = 3          # pause between page loads: 3 + random(0..2) seconds -> 3-5 s
JITTER_SECONDS = 2
MAX_ATTEMPTS = 2           # tries per search word
MAX_PAGES_PER_TERM = 5     # "Next" / "Load more" clicks per word (safety cap)
MAX_SCROLLS = 15
SCROLL_PAUSE_MS = 900
NAV_TIMEOUT_MS = 45_000
WAIT_RESULTS_MS = 20_000
MAX_CARD_TEXT_CHARS = 700

NEXT_SELECTORS = [
    "a[rel='next']",
    "button:has-text('Load more')",
    "button:has-text('Show more')",
    "a:has-text('Load more')",
    "a:has-text('Next')",
    "button:has-text('Next')",
    "[aria-label*='next' i]",
]

log = logging.getLogger(NAME)

# ---------------------------------------------------------------- reading the rendered HTML
PRICE_RE = re.compile(r"(?:KES|KSh|Ksh)\.?\s*([\d,]+(?:\.\d+)?)", re.I)
PRICE_ONLY_RE = re.compile(r"^\s*(?:KES|KSh|Ksh)\.?\s*[\d,]+(?:\.\d+)?\s*$", re.I)
RATING_RE = re.compile(r"^[0-5](?:\.\d)?$")
PACK_RE = re.compile(r"^(?:(?:box|pack|bottle|strip|sachet|tube|btl)\s*\d*|\d+\s*x)$", re.I)
STOCK_BUTTON_RE = re.compile(r"^(out of stock|add to cart|upload prescription|in stock|sold out)$", re.I)
NOISE_RE = re.compile(r"^(prescription medicine|image intentionally hidden|sale!?|new|hot|-?\d+%( off)?|quick view)$", re.I)
HEADING_RE = re.compile(r"^(search results for\b|found\s+\d+\s+products?\b|showing\s+\d+)", re.I)   # added
FOUND_RE = re.compile(r"found\s+(\d+)\s+products?", re.I)


def clean_node_text(node):
    return re.sub(r"\s+", " ", node.get_text(" ", strip=True)).strip()


def price_elements(root):
    """Elements whose whole text is a price like 'KES 96' (innermost ones only)."""
    found = []
    for el in root.find_all(True):
        text = clean_node_text(el)
        if PRICE_ONLY_RE.match(text) and not any(PRICE_ONLY_RE.match(clean_node_text(c)) for c in el.find_all(True)):
            found.append(el)
    return found


def is_struck(el, stop):
    """True if the price sits inside <del>/<s>/<strike> or a 'line-through' element (old price)."""
    node = el
    while node is not None and node is not stop:
        classes = " ".join(node.get("class") or []).lower()
        if node.name in ("del", "s", "strike") or "line-through" in classes:
            return True
        node = node.parent
    return False


def find_card(price_el):
    """Climb from a price to the card that contains it (the block whose siblings also hold prices)."""
    node = price_el
    for _ in range(12):
        parent = node.parent
        if parent is None or parent.name in ("body", "html", "[document]"):
            break
        siblings = [c for c in parent.find_all(True, recursive=False)
                    if PRICE_RE.search(clean_node_text(c)) and len(clean_node_text(c)) >= 25]
        if len(siblings) >= 2:
            break
        if len(clean_node_text(parent)) > MAX_CARD_TEXT_CHARS:
            break
        node = parent
    return node


def parse_card(card):
    strings = [re.sub(r"\s+", " ", s).strip() for s in card.stripped_strings]
    strings = [s for s in strings if s]
    lowered = " ".join(strings).lower()

    amounts = []
    for el in price_elements(card):
        if is_struck(el, card):
            continue
        m = PRICE_RE.search(clean_node_text(el))
        if m:
            amounts.append(float(m.group(1).replace(",", "")))
    price = min(amounts) if amounts else None

    if "out of stock" in lowered or "sold out" in lowered:
        in_stock = 0
    elif "add to cart" in lowered or "in stock" in lowered:
        in_stock = 1
    else:
        in_stock = None                         # e.g. prescription-only items show no stock button
    rx_only = 1 if ("upload prescription" in lowered or "prescription medicine" in lowered) else 0
    rating = next((float(s) for s in strings if RATING_RE.match(s)), None)
    pack_label = next((s for s in strings if PACK_RE.match(s)), None)

    candidates = [s for s in strings
                  if not (PRICE_ONLY_RE.match(s) or RATING_RE.match(s) or PACK_RE.match(s)
                          or STOCK_BUTTON_RE.match(s) or NOISE_RE.match(s) or HEADING_RE.match(s))]
    name = max(candidates, key=len) if candidates else ""

    link = card.find("a", href=lambda h: h and "/product" in h)
    href = link["href"].split("?")[0] if link else ""
    return {"key": href or f"{name}|{price}", "name": name, "price": price, "in_stock": in_stock,
            "rating": rating, "rx_only": rx_only, "pack_label": pack_label, "href": href}


def extract_products(html):
    """All product cards in the rendered HTML (one dict per distinct card)."""
    soup = BeautifulSoup(html, "html.parser")
    items, seen_cards, seen_keys = [], set(), set()
    for price_el in price_elements(soup):
        card = find_card(price_el)
        if id(card) in seen_cards:
            continue
        seen_cards.add(id(card))
        item = parse_card(card)
        # The notebook required a price here; prices of 0 (unavailable items) are kept but stored as NULL.
        if item["price"] is None or not item["name"] or item["key"] in seen_keys:
            continue
        seen_keys.add(item["key"])
        items.append(item)
    return items


def listing_id(name):
    """Stable product ID for RangeChem: the name, spaces tidied, lower case."""
    return re.sub(r"\s+", " ", name or "").strip().lower() or None


def item_to_row(item, term):
    price = to_price(item["price"])
    return {
        # The product name is the ID: the link is found for only a few cards, and "name|price" would give
        # the same product a new ID whenever its price changes, so weeks could not be linked.
        "listing_id": listing_id(item["name"]),
        "url": urljoin(BASE_URL, item["href"]) if item["href"] else None,
        "title_raw": item["name"],
        "brand_name": None,                     # the cards show no brand
        "price": price,
        "currency": "KES" if price is not None else None,
        "in_stock": item["in_stock"],
        "rating": item["rating"],
        "rx_only": item["rx_only"],
        "pack_qty": pack_from_label(item["pack_label"]),
        "price_basis": "pack_assumed",          # notebook: DEFAULT_UOM_FLAG = 0 (price is for the whole pack)
        "search_term": term,
    }


# ---------------------------------------------------------------- driving the browser
WAIT_JS = r"() => /KES\s*\d|found\s+0\s+products?|no (products?|results?)/i.test(document.body.innerText)"
COUNT_JS = r"() => (document.body.innerText.match(/KES\s*\d/g) || []).length"


def polite_sleep():
    time.sleep(DELAY_SECONDS + random.uniform(0, JITTER_SECONDS))


def scroll_until_stable(page):
    last, stable = -1, 0
    for _ in range(MAX_SCROLLS):
        page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        page.wait_for_timeout(SCROLL_PAUSE_MS)
        count = page.evaluate(COUNT_JS)
        stable = stable + 1 if count == last else 0
        last = count
        if stable >= 2:
            break


def click_next(page):
    for selector in NEXT_SELECTORS:
        try:
            loc = page.locator(selector).first
            if loc.count() == 0 or not loc.is_visible() or not loc.is_enabled():
                continue
            if (loc.get_attribute("aria-disabled") or "").lower() == "true":
                continue
            loc.scroll_into_view_if_needed(timeout=3000)
            polite_sleep()
            loc.click(timeout=5000)
            page.wait_for_timeout(1500)
            return True
        except Exception:
            continue
    return False


_debug_saved = 0


def save_debug_html(page, term):
    global _debug_saved
    if _debug_saved >= 2:
        return
    _debug_saved += 1
    settings.LOG_DIR.mkdir(parents=True, exist_ok=True)
    path = settings.LOG_DIR / f"rangechem_debug_{re.sub(r'[^a-z0-9]+', '_', term.lower())}.html"
    try:
        path.write_text(page.content()[:400_000], encoding="utf-8")
        log.info("  Saved the page HTML to %s for inspection", path)
    except Exception as exc:
        log.warning("  Could not save debug HTML: %s", exc)


def collect_results(page, term):
    """Open the search page for one word and read all products (notebook logic)."""
    from playwright.sync_api import TimeoutError as PlaywrightTimeout

    url = SEARCH_URL.format(q=quote_plus(term))
    response = page.goto(url, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
    if response is not None and response.status >= 400:
        raise RuntimeError(f"HTTP {response.status} for {url}")
    try:
        page.wait_for_function(WAIT_JS, timeout=WAIT_RESULTS_MS)
    except PlaywrightTimeout:
        log.warning("  %r: neither prices nor a 'no results' message appeared within %d s", term, WAIT_RESULTS_MS // 1000)
        save_debug_html(page, term)
        return []

    body = page.inner_text("body")
    found_match = FOUND_RE.search(body)
    found_total = int(found_match.group(1)) if found_match else None
    if not PRICE_RE.search(body):
        log.info("  %r: the site reports no results", term)
        return []

    products, seen = [], set()
    for page_no in range(1, MAX_PAGES_PER_TERM + 1):
        scroll_until_stable(page)
        new = 0
        for item in extract_products(page.content()):
            if item["key"] in seen:
                continue
            seen.add(item["key"])
            products.append(item)
            new += 1
        log.info("  %r page %d: %d new products (%d so far, the site says %s)",
                 term, page_no, new, len(products), found_total if found_total is not None else "?")
        if page_no == 1 and not products:
            log.warning("  %r: prices are on the page but no product cards were recognised", term)
            save_debug_html(page, term)
        if found_total is not None and len(products) >= found_total:
            break
        if new == 0 or not click_next(page):
            break
    else:
        log.warning("  %r: stopped at %d pages; there may be more results", term, MAX_PAGES_PER_TERM)
    if found_total is not None and len(products) < found_total:
        log.warning("  %r: collected %d of %d announced products", term, len(products), found_total)
    return products


def collect(basket, skip=frozenset()):
    """Yield (group, search_term, rows, error) for every search word in the basket."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, args=["--no-sandbox"])
        try:
            context = browser.new_context(user_agent=settings.USER_AGENT, viewport={"width": 1366, "height": 900},
                                          locale="en-KE")
            page = context.new_page()
            first_request = True
            for group in basket:
                log.info("Group %s (%s): %s", group["group_id"], group["active_ingredient"], group["search_terms"])
                for term in group["search_terms"]:
                    if (group["group_id"], term) in skip:
                        log.info("  skipping %r (already collected this week)", term)
                        continue
                    if not first_request:
                        polite_sleep()
                    first_request = False
                    products, error = None, None
                    for attempt in range(1, MAX_ATTEMPTS + 1):
                        try:
                            products = collect_results(page, term)
                            break
                        except Exception as exc:
                            error = f"{type(exc).__name__}: {exc}"
                            log.warning("  %r attempt %d/%d failed: %s", term, attempt, MAX_ATTEMPTS, exc)
                            if attempt < MAX_ATTEMPTS:
                                polite_sleep()
                    if products is None:
                        yield group, term, [], error
                    else:
                        yield group, term, [item_to_row(p, term) for p in products], None
        finally:
            browser.close()
