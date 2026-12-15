"""Delivery Pharmacy Kenya (deliverypharmacyke.com) - written from the website (HAR file, 9 Nov 2026).

How the website works:
  A normal WordPress / WooCommerce shop. The search page is plain HTML (no browser needed):
      https://deliverypharmacyke.com/?product_cat=&s=<word>&post_type=product
  16 products per page ("Showing 1-16 of 21 results"); the next page is the link
  https://deliverypharmacyke.com/page/2/?product_cat&s=<word>&post_type=product
  Each product card (li.product) has:
      title (h2), price ("KSh 840.00"; a sale shows the old price struck out), product link,
      class "post-<id>" (the product number), class "instock" / "outofstock" / "onbackorder",
      class "product_cat-prescription-only" (prescription medicine).

Rules of this scraper:
  - 3-5 seconds pause between pages; identifies itself with CONTACT_EMAIL (settings.USER_AGENT).
  - HTTP 403 / 429 or a firewall page means the site refuses automated access: the whole pharmacy stops.
  - Products with a price range (several pack sizes on one page) get no price: which pack it is is unknown.
  - Note: the site's product links are sometimes wrong (e.g. "IBUPROFEN DENK 400MG TABLETS 100`S" links
    to a lip-stain page). The product number (post-<id>) is used as listing_id, not the link.

Checked against the live site on 10 November 2026 (full run of all 74 search words).
"""
import logging
import random
import re
import time
from urllib.parse import urlencode

import requests
from bs4 import BeautifulSoup

from config import settings
from processing.cleaning import clean_text, to_price

SITE = "deliverypharmacy_ke"
NAME = "DeliveryPharmacy"

BASE_URL = "https://deliverypharmacyke.com"
MAX_PAGES = 15
DELAY_SECONDS = 3          # pause = 3 + random(0..2) seconds -> 3-5 s
JITTER_SECONDS = 2
MAX_RETRIES = 3
TIMEOUT = (20, 40)

log = logging.getLogger(NAME)


class Blocked(Exception):
    """The site refuses automated access. Stop - do not retry or work around it."""


def polite_sleep():
    time.sleep(DELAY_SECONDS + random.uniform(0, JITTER_SECONDS))


def search_url(term):
    return f"{BASE_URL}/?" + urlencode({"product_cat": "", "s": term, "post_type": "product"})


def get(session, url):
    for attempt in range(MAX_RETRIES):
        try:
            r = session.get(url, timeout=TIMEOUT)
        except requests.RequestException as exc:
            log.warning("  %s (attempt %d/%d)", exc, attempt + 1, MAX_RETRIES)
            time.sleep(5 * 2 ** attempt)
            continue
        low = r.text[:3000].lower()
        if r.status_code in (403, 429) or "just a moment" in low or "sucuri website firewall" in low:
            raise Blocked(f"HTTP {r.status_code} - the site refuses automated access. Stop and check with your "
                          "supervisor; do not try to get around it.")
        if r.status_code == 200:
            return r.text
        log.warning("  HTTP %d (attempt %d/%d)", r.status_code, attempt + 1, MAX_RETRIES)
        time.sleep(5 * 2 ** attempt)
    raise RuntimeError(f"no answer after {MAX_RETRIES} tries: {url}")


def amounts(node):
    return [to_price(a.get_text(" ", strip=True).replace("KSh", "").replace(",", ""))
            for a in node.select(".woocommerce-Price-amount")] if node else []


def parse_card(card):
    classes = card.get("class", [])
    post = next((c for c in classes if re.fullmatch(r"post-\d+", c)), None)
    title = card.select_one(".woocommerce-loop-product__title, h2, h3")
    link = card.select_one("a.woocommerce-LoopProduct-link, a.woocommerce-loop-product__link") or card.find("a", href=True)
    price_box = card.select_one(".price")
    old = amounts(price_box.select_one("del")) if price_box else []
    new = amounts(price_box.select_one("ins")) if price_box else []
    every = amounts(price_box)
    if new:
        price, price_old = new[0], (old[0] if old else None)
    elif len(every) == 1:
        price, price_old = every[0], None
    else:
        price, price_old = None, None          # no price, or a range of pack sizes
    if "outofstock" in classes:
        in_stock = 0
    elif "instock" in classes or "onbackorder" in classes:
        in_stock = 1 if "instock" in classes else 0
    else:
        in_stock = None
    return {
        "post_id": post.split("-")[1] if post else None,
        "name": clean_text(title.get_text(" ", strip=True)) if title else None,
        "url": link["href"] if link else None,
        "price": price,
        "price_old": price_old,
        "in_stock": in_stock,
        "rx_only": int("product_cat-prescription-only" in classes),
        "price_range": len(every) > 1 and not new,
    }


def parse_page(html):
    """(products, next_page_url, announced_total)."""
    soup = BeautifulSoup(html, "html.parser")
    cards = soup.select("ul.products li.product")
    nxt = soup.select_one(".woocommerce-pagination a.next, a.next.page-numbers")
    count = soup.select_one(".woocommerce-result-count")
    total = None
    if count:
        m = re.search(r"of\s+([\d,]+)\s+results|([\d,]+)\s+results", count.get_text(" ", strip=True))
        if m:
            total = int((m.group(1) or m.group(2)).replace(",", ""))
        elif "single result" in count.get_text().lower():
            total = 1
    return [parse_card(c) for c in cards], (nxt["href"] if nxt else None), total


def search_term(session, term):
    items, seen, url, total = [], set(), search_url(term), None
    for page_no in range(1, MAX_PAGES + 1):
        polite_sleep()
        try:
            cards, nxt, announced = parse_page(get(session, url))
        except Blocked:
            raise
        except Exception as exc:
            return items, f"page {page_no}: {exc}"
        total = announced if announced is not None else total
        new = [c for c in cards if c["post_id"] not in seen and c["name"]]
        seen.update(c["post_id"] for c in new)
        items.extend(new)
        log.info("  %r page %d: %d products (%d of %s)", term, page_no, len(new), len(items), total or "?")
        if not nxt or not new:
            break
        url = nxt
    if total and len(items) < total:
        log.warning("  %r: collected %d of %d announced products", term, len(items), total)
    return items, None


def item_to_row(item, term):
    price = item["price"]
    return {
        "listing_id": item["post_id"] or item["name"],
        "url": item["url"],
        "title_raw": item["name"],
        "brand_name": None,
        "price": price,
        "price_old": item["price_old"],
        "currency": "KES" if price is not None else None,
        "in_stock": item["in_stock"],
        "stock_qty": None,                     # the site shows in stock / out of stock only
        "rx_only": item["rx_only"],
        "price_basis": None if price is None else "pack_assumed",
        "search_term": term,
    }


def collect(basket, skip=frozenset()):
    """Yield (group, search_term, rows, error) for every search word in the basket."""
    session = requests.Session()
    session.headers.update({"User-Agent": settings.USER_AGENT, "Accept": "text/html,application/xhtml+xml"})
    for group in basket:
        log.info("Group %s (%s): %s", group["group_id"], group["active_ingredient"], group["search_terms"])
        for term in group["search_terms"]:
            if (group["group_id"], term) in skip:
                log.info("  skipping %r (already collected this week)", term)
                continue
            items, error = search_term(session, term)
            yield group, term, [item_to_row(i, term) for i in items], error
