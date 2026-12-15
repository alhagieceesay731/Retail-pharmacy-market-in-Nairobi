"""Thyme Pharmacy - taken from Thymepharmacy.ipynb (the scraper cell plus its "Patcher" cell, which is the
version the notebook's full run used).

How the website works (unchanged from the notebook):
  * The shop is built by JavaScript (Next.js), so a headless Chromium (Playwright) reads the search page
    https://thymepharmacy.co.ke/shop?search=<word> .
  * The branch is chosen by the cookie 'thyme_branch_id' (the notebook uses branch 7); the scraper sets it,
    no clicking needed.
  * The script waits until product links and a non-zero price appear (or a "no results" message), scrolls
    until no new product links appear, and clicks "Next"/"Load more" if present (at most 5 pages per word).
  * One card = one product: from each "KSh ..." price it climbs to the repeated block (the card) and reads
    the name, the price (struck-through old prices ignored) and the product link from INSIDE that card.
    Cards with no valid name, a price of 0, no product link or links to several products are dropped.
    The header, menus, footer, cart drawer and wishlist panel are ignored.
  * Thyme's link words often do not match the product, but the card's link opens the right product
    (the notebook checked 12 of 12 random links), so the link is kept as it is.
  * "Out of stock"/"Sold out" on the card = 0; otherwise in stock (notebook setting - verify on the site).
  * 3-5 seconds pause between page loads; 2 tries per word.

Changes from the notebook: brand is no longer guessed from the first word (the cards show no brand);
the product ID is the product name (stable from week to week); debug files go to logs/ instead of /content/.
"""
import html as htmllib
import logging
import random
import re
import time
from urllib.parse import quote_plus

from bs4 import BeautifulSoup

from config import settings
from processing.cleaning import to_price
from processing.normalization import pack_from_name

SITE = "thyme_ke"
NAME = "Thyme"

BASE_URL = "https://thymepharmacy.co.ke"
SEARCH_URL = BASE_URL + "/shop?search={q}"
BRANCH_ID = "7"                 # stored by the site in the cookie 'thyme_branch_id'

DELAY_SECONDS = 3               # pause between page loads: 3 + random(0..2) seconds -> 3-5 s
JITTER_SECONDS = 2
MAX_ATTEMPTS = 2
MAX_PAGES_PER_TERM = 5
MAX_SCROLLS = 15
SCROLL_PAUSE_MS = 900
NAV_TIMEOUT_MS = 45_000
WAIT_RESULTS_MS = 20_000
MAX_CARD_TEXT_CHARS = 700
ASSUME_IN_STOCK_IF_NOT_MARKED_OUT = True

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
PRICE_RE = re.compile(r"(?:KSh|KES|Ksh)\.?\s*([\d,]+(?:\.\d+)?)", re.I)
PRICE_ONLY_RE = re.compile(r"^\s*(?:KSh|KES|Ksh)\.?\s*[\d,]+(?:\.\d+)?\s*$", re.I)
SLUG_RE = re.compile(r"/product/([^/?#]+)")
BUTTON_OR_BADGE_RE = re.compile(
    r"^(out of stock|add to cart|add|buy now|in stock|sold out|notify me|view|view details|select options|"
    r"quick view|upload prescription|prescription (required|medicine)|image intentionally hidden|"
    r"sale!?|new|hot|-?\d+%( off)?|save \d+%?)$", re.I)
NON_PRODUCT_RE = re.compile(
    r"^(your cart is empty\.?|cart|my cart|wishlist|my wishlist|compare|login|log in|sign in|register|menu|home|shop|"
    r"filters?|sort by.*|added to (cart|wishlist)|no (products?|results?).*|loading\.*)$"
    r"|search results? for|your (cart|wishlist) is empty|continue shopping", re.I)
EXCLUDED_ANCESTOR_TAGS = {"header", "nav", "footer", "aside", "dialog"}
EXCLUDED_ANCESTOR_HINTS = ("cart", "wishlist", "drawer", "modal", "sidebar", "mini-cart", "offcanvas", "popup")
FOUND_PATTERNS = [
    re.compile(r"found\s+(\d+)\s+products?", re.I),
    re.compile(r"(\d+)\s+(?:products?|results?|items?)\s+found", re.I),
    re.compile(r"showing\s+\d+\s*[-–]\s*\d+\s+of\s+(\d+)", re.I),
    re.compile(r"\bof\s+(\d+)\s+(?:products?|results?|items?)", re.I),
]


def clean_node_text(node):
    return re.sub(r"\s+", " ", node.get_text(" ", strip=True)).strip()


def tidy_name(text):
    """Collapse spaces and repair HTML entities such as '&amp;' / '&Amp;'."""
    text = re.sub(r"&amp;", "&", htmllib.unescape(text), flags=re.I)
    return re.sub(r"\s+", " ", text).strip()


def slug_of(href):
    m = SLUG_RE.search(href or "")
    return m.group(1) if m else ""


def in_excluded_area(node):
    """True inside header/nav/footer/aside/dialog or a cart/wishlist/drawer/modal wrapper."""
    for parent in node.parents:
        if parent.name in EXCLUDED_ANCESTOR_TAGS or (parent.get("role") or "").lower() == "dialog":
            return True
        hint = " ".join([" ".join(parent.get("class") or []), parent.get("id") or ""]).lower()
        if hint and any(h in hint for h in EXCLUDED_ANCESTOR_HINTS):
            return True
    return False


def price_elements(root):
    """Elements whose whole text is a price like 'KSh 96' (innermost ones only)."""
    found = []
    for el in root.find_all(True):
        text = clean_node_text(el)
        if PRICE_ONLY_RE.match(text) and not any(PRICE_ONLY_RE.match(clean_node_text(c)) for c in el.find_all(True)):
            found.append(el)
    return found


def is_struck(el, stop):
    node = el
    while node is not None and node is not stop:
        classes = " ".join(node.get("class") or []).lower()
        if node.name in ("del", "s", "strike") or "line-through" in classes:
            return True
        node = node.parent
    return False


def valid_name(name):
    return bool(name) and len(name) >= 3 and bool(re.search(r"[A-Za-z]", name)) \
        and not NON_PRODUCT_RE.search(name) and not PRICE_ONLY_RE.match(name) and not BUTTON_OR_BADGE_RE.match(name)


def parse_name(card, anchors):
    """Name from INSIDE the card: heading, name/title element, link title, image alt, longest text line."""
    for sel in ("h1", "h2", "h3", "h4", "h5", "h6", "[class*='title' i]", "[class*='name' i]"):
        for el in card.select(sel):
            text = tidy_name(clean_node_text(el))
            if valid_name(text):
                return text
    for a in anchors:
        for attr in ("title", "aria-label"):
            text = tidy_name(a.get(attr) or "")
            if valid_name(text):
                return text
    for img in card.select("img[alt]"):
        text = tidy_name(img.get("alt") or "")
        if valid_name(text):
            return text
    lines = [tidy_name(s) for s in card.stripped_strings]
    lines = [s for s in lines if valid_name(s)]
    return max(lines, key=len) if lines else ""


def parse_price(card):
    """Lowest non-struck price inside the card ('KSh 1,050.50' -> 1050.5); None if none."""
    amounts = []
    for el in price_elements(card):
        if is_struck(el, card):
            continue
        m = PRICE_RE.search(clean_node_text(el))
        if m:
            amounts.append(float(m.group(1).replace(",", "")))
    return min(amounts) if amounts else None


def find_card(price_el):
    """Climb from a price to its card: the repeated block whose siblings (in the grid) also hold prices."""
    node = price_el
    for _ in range(12):
        parent = node.parent
        if parent is None or parent.name in ("body", "html", "[document]", "main"):
            break
        siblings = [c for c in parent.find_all(True, recursive=False)
                    if PRICE_RE.search(clean_node_text(c)) and len(clean_node_text(c)) >= 25]
        if len(siblings) >= 2:
            break
        if len(clean_node_text(parent)) > MAX_CARD_TEXT_CHARS:
            break
        node = parent
    return node


def extract_products(html, stats=None):
    """One dict per product card (notebook "Patcher" version). Name, price and link come from the same card."""
    stats = stats if stats is not None else {}
    soup = BeautifulSoup(html, "html.parser")
    for junk in soup(["script", "style", "noscript", "template"]):
        junk.decompose()
    root = soup.find("main") or soup

    items, seen_cards, seen_slugs = [], set(), set()
    for price_el in price_elements(root):
        if in_excluded_area(price_el):
            continue
        card = find_card(price_el)
        if id(card) in seen_cards:
            continue
        seen_cards.add(id(card))
        if in_excluded_area(card):
            continue
        price = parse_price(card)
        if price is None:
            continue
        anchors = card.select("a[href]")
        name = parse_name(card, anchors)
        slugs = []
        for a in anchors:
            s = slug_of(a.get("href"))
            if s and s not in slugs:
                slugs.append(s)
        reason = None
        if not valid_name(name):
            reason = "no valid name"
        elif price <= 0:
            reason = "price is 0"
        elif not slugs:
            reason = "no product link"
        elif len(slugs) > 1:
            reason = "several different product links"
        if reason:
            stats[reason] = stats.get(reason, 0) + 1
            continue
        slug = slugs[0]
        if slug in seen_slugs:
            continue
        seen_slugs.add(slug)
        text = clean_node_text(card).lower()
        if "out of stock" in text or "sold out" in text:
            in_stock = 0
        elif "add to cart" in text or "in stock" in text or ASSUME_IN_STOCK_IF_NOT_MARKED_OUT:
            in_stock = 1
        else:
            in_stock = None
        items.append({"key": slug, "name": name, "price": price, "in_stock": in_stock,
                      "product_url": f"{BASE_URL}/product/{slug}"})
    return items


def announced_total(body_text):
    for pattern in FOUND_PATTERNS:
        m = pattern.search(body_text)
        if m:
            return int(m.group(1))
    return None


def infer_price_basis(name, price, pack_qty):
    """Thyme lists single pieces as their own products ("Nurofen Cold & Flu Tabs 1'S"), so a listed price
    is the price of the pack named. (The notebook borrowed GoodLife's "cheap pack = price per piece" rule;
    in week 2026-W45 that rule turned "Tramadol 50mg Caps 10'S - KSh 70" into KSh 70 per capsule, so it
    is no longer used for Thyme.)"""
    return None if price is None else "pack_assumed"


def listing_id(name):
    """Stable product ID: the name, spaces tidied, lower case (the link words are scrambled on this site)."""
    return re.sub(r"\s+", " ", name or "").strip().lower() or None


def item_to_row(item, term):
    price = to_price(item["price"])
    pack = pack_from_name(item["name"])
    return {
        "listing_id": listing_id(item["name"]),
        "url": item["product_url"],
        "title_raw": item["name"],
        "brand_name": None,                      # the cards show no brand
        "price": price,
        "currency": "KES" if price is not None else None,
        "in_stock": item["in_stock"],
        "pack_qty": pack,
        "price_basis": infer_price_basis(item["name"], price, pack),
        "branch_id": BRANCH_ID,                  # prices are for this Thyme branch
        "search_term": term,
    }


# ---------------------------------------------------------------- driving the browser
WAIT_JS = r"""() => {
  const links = document.querySelectorAll("a[href*='/product/']").length;
  const text = document.body.innerText;
  return (links > 0 && /(KSh|KES)\s*[1-9]/i.test(text)) || /found\s+0\s+products?|no (products?|results?)/i.test(text);
}"""
COUNT_JS = r"""() => new Set([...document.querySelectorAll("a[href*='/product/']")].map(a => a.getAttribute('href'))).size"""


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
    path = settings.LOG_DIR / f"thyme_debug_{re.sub(r'[^a-z0-9]+', '_', term.lower())}.html"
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
        log.warning("  %r: no product links with prices, and no 'no results' message, within %d s",
                    term, WAIT_RESULTS_MS // 1000)
        save_debug_html(page, term)
        return []

    body = page.inner_text("body")
    found_total = announced_total(body)
    if not re.search(r"(KSh|KES)\s*[1-9]", body, re.I):
        log.info("  %r: the site reports no results", term)
        return []

    products, seen, stats = [], set(), {}
    for page_no in range(1, MAX_PAGES_PER_TERM + 1):
        scroll_until_stable(page)
        new = 0
        for item in extract_products(page.content(), stats):
            if item["key"] in seen:
                continue
            seen.add(item["key"])
            products.append(item)
            new += 1
        log.info("  %r page %d: %d new products (%d so far, the site says %s)",
                 term, page_no, new, len(products), found_total if found_total is not None else "?")
        if page_no == 1 and not products:
            log.warning("  %r: product links exist but no valid product was extracted", term)
            save_debug_html(page, term)
        if found_total is not None and len(products) >= found_total:
            break
        if new == 0 or not click_next(page):
            break
    else:
        log.warning("  %r: stopped at %d pages; there may be more results", term, MAX_PAGES_PER_TERM)
    if stats:
        log.warning("  %r: dropped products (counted per page): %s", term, stats)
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
            context.add_cookies([{"name": "thyme_branch_id", "value": BRANCH_ID, "url": BASE_URL}])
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
