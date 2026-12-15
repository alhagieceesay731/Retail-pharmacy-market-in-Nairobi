"""Small helpers that clean raw values, and the basket reader shared by all scrapers.

Rule: never invent a value. Anything missing or unreadable becomes None (NULL in the database).
"""
import csv
import logging
import math
import re

log = logging.getLogger(__name__)

NULLISH = {"", "null", "none", "nan", "n/a", "na", "-", "unknown"}
TRUTHY = {"1", "y", "yes", "true", "t", "x"}


def clean_text(value):
    """Trim and collapse spaces; null-like values become None."""
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return None
    text = re.sub(r"\s+", " ", str(value)).strip()
    return None if text.lower() in NULLISH else text


def to_number(value):
    """Number or None. Accepts '1,250', 'KES 300', 300, 300.0."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return None if (isinstance(value, float) and (math.isnan(value) or math.isinf(value))) else float(value)
    text = re.sub(r"(?i)(kes|kshs|ksh)\.?", "", str(value)).replace(",", "").strip()
    try:
        return float(text)
    except ValueError:
        return None


def to_price(value):
    """Positive price or None. A price of 0 means 'no price shown' (seen on RangeChem for unavailable items)."""
    number = to_number(value)
    return number if number is not None and number > 0 else None


def to_flag(value):
    """True/False, 1/0, 'true'/'false' -> 1/0. Anything else -> None."""
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)) and not (isinstance(value, float) and math.isnan(value)):
        return int(bool(value))
    if isinstance(value, str) and value.strip().lower() in ("true", "false", "1", "0", "yes", "no"):
        return int(value.strip().lower() in ("true", "1", "yes"))
    return None


def letters_only(text):
    return re.sub(r"[^a-z]", "", str(text or "").lower())


def _split(value):
    out = []
    for item in (value or "").split(";"):
        item = item.strip()
        if item and item.lower() not in [x.lower() for x in out]:
            out.append(item)
    return out


def read_basket(path):
    """Read config/basket.csv. Required columns: group_id, active_ingredient, form, strength, search_terms.

    Optional columns: category (therapeutic category, e.g. Pain, as in the project description's basket table),
    synonyms (';'-separated other names or spellings of the medicine itself),
    brands (';'-separated single-ingredient brand names, used only to recognise products, not for searching),
    usable (rows with usable = no/0 are skipped).
    """
    with open(path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        missing = [c for c in ("group_id", "active_ingredient", "form", "strength", "search_terms")
                   if c not in (reader.fieldnames or [])]
        if missing:
            raise ValueError(f"{path} is missing the column(s): {', '.join(missing)}")
        basket = []
        for row in reader:
            group_id = (row.get("group_id") or "").strip()
            if not group_id:
                continue
            usable = (row.get("usable") or "").strip().lower()
            if usable and usable not in TRUTHY:
                log.info("Skipping %s (usable=%s)", group_id, usable)
                continue
            basket.append({
                "group_id": group_id,
                "category": (row.get("category") or "").strip() or None,
                "active_ingredient": (row.get("active_ingredient") or "").strip(),
                "form": (row.get("form") or "").strip() or None,
                "strength": (row.get("strength") or "").strip() or None,
                "search_terms": _split(row.get("search_terms")),
                "synonyms": _split(row.get("synonyms")),
                "brands": _split(row.get("brands")),
            })
    return basket
