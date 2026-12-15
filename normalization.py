"""Turn each scraper's rows into the standard records of the project description.

Each scraper fills what its website provides. finalize() then adds, the same way for all pharmacies:
  - whether the listing is the basket medicine at all (in_basket) and how that was decided (match_method);
  - form, strength (text, value, unit), pack size and pack unit (tablet / capsule / ml / g / piece);
  - group_id = basket medicine + dosage form + strength, e.g. "G01-TAB-500MG"  (the project's
    "comparable group": same active ingredient, form and strength);
  - unit price (per tablet, capsule, ml or g), brand tier, combination flag.
"""
import csv
import re
from pathlib import Path

from .cleaning import clean_text, letters_only

# Fields stored once per listing (table listings) and once per listing and week (table prices)
LISTING_FIELDS = [
    "site_id", "listing_id", "url", "title_raw", "brand_name", "manufacturer", "country", "active_ingredient",
    "form", "form_source", "strength", "strength_source", "strength_value", "strength_unit", "pack_qty", "pack_unit", "pack_qty_source",
    "basket_id", "group_id", "reg_id", "brand_tier", "match_method", "match_score", "price_basis", "rx_only",
    "is_combination",
]
PRICE_FIELDS = [
    "week", "collected_at", "price", "price_old", "currency", "in_stock", "stock_qty", "rating", "reviews_n",
    "unit_price", "branch_id",
]
RECORD_FIELDS = LISTING_FIELDS + PRICE_FIELDS + ["in_basket", "offbasket_reason", "search_term"]

# price_basis values:
#   unit          the site says the price is per piece (PharmaPlus flag)
#   pack          the site says the price is for the whole pack (PharmaPlus flag)
#   unit_inferred a per-piece price guessed by the old GoodLife/Thyme notebook rule (older rows only)
#   pack_assumed  the site gives no information; the notebook assumed a pack price
#   unit_unknown  the site mixes per-piece and per-pack prices without saying which (Pharmily tablets):
#                 the price is kept, but no price per unit is calculated
UNIT_BASES = {"unit", "unit_inferred"}

# ---------------------------------------------------------------- brand tier
# Originator brands from the notebooks. The last line was added during conversion - please confirm.
ORIGINATORS = [
    "panadol", "nurofen", "brufen", "voltaren", "cataflam", "coartem", "amoxil", "glucophage",
    "norvasc", "losec", "clarityne", "claritin", "zyrtec", "zithromax", "ciprobay", "rocephin",
    "cozaar", "tenormin", "lipitor", "daonil", "ventolin", "augmentin", "flagyl", "diflucan",
    "zovirax", "tramal", "lasix", "aldactone", "coumadin", "plavix", "eltroxin", "adalat", "valium",
    "claritine", "actrapid", "mixtard", "humalog", "lantus", "novorapid",
]
# whole words only, so "tramal" does not match "tramadol"
ORIGINATOR_RE = re.compile(r"\b(" + "|".join(ORIGINATORS) + r")\b", re.I)

# Words that mark a pharmacy's own label, per site
OWN_BRAND = {
    "pharmaplus_ke": {"contains": ["pharmaplus"], "starts": ["w-"]},
    "rangechem_ke": {"contains": ["rangechem"], "starts": []},
    # Thyme: only the full words "thyme pharmacy" - "thyme" alone is also a herb (e.g. "BH Pep Thyme Caps")
    "thyme_ke": {"contains": ["thyme pharmacy"], "starts": []},
    "pharmily_ke": {"contains": ["pharmily"], "starts": []},
    "mydawa_ke": {"contains": ["mydawa"], "starts": []},
    "deliverypharmacy_ke": {"contains": ["delivery pharmacy"], "starts": []},
    "ourmall_ke": {"contains": ["our mall"], "starts": []},
}


def brand_tier(site, title, brand, ingredient, synonyms=()):
    """originator > own_brand > generic > branded_generic (same order as the notebooks)."""
    t = (title or "").lower().strip()
    b = (brand or "").lower().strip()
    if ORIGINATOR_RE.search(b) or ORIGINATOR_RE.search(t):
        return "originator"
    own = OWN_BRAND.get(site, {})
    if any(m in b or m in t for m in own.get("contains", [])) or \
            any(b.startswith(p) or t.startswith(p) for p in own.get("starts", [])):
        return "own_brand"
    names = {letters_only(x) for x in [ingredient, *synonyms, *re.split(r"[-+/ ]+", ingredient or "")]
             if len(letters_only(x)) >= 4}
    if b:
        bk = letters_only(b)
        if any(bk == n or (len(bk) >= 4 and (bk in n or n in bk)) for n in names):
            return "generic"           # the "brand" is just the medicine name
        return "branded_generic"
    first_word = letters_only(t.split()[0]) if t.split() else ""
    if first_word and any(first_word == n or first_word.startswith(n) for n in names):
        return "generic"               # e.g. "Paracetamol Suspension 60ML"
    return "branded_generic"           # e.g. "Anamol Paed Susp (Paracetamol)"


# ---------------------------------------------------------------- group matching
def _word_found(word, text):
    word = word.strip().lower()
    if len(letters_only(word)) < 3:
        return False
    return re.search(r"\b" + re.escape(word), text) is not None


# Not medicines, even when the name contains the medicine's name (e.g. "Insulin Syringes 1ml")
ACCESSORY_RE = re.compile(r"\b(syringes?|needles?|lancets?|test strips?|glucometers?|cool(?:er|ing) (?:bag|pouch|case)|"
                          r"pouch|water bottle|cooler)\b", re.I)


def match_basket(group, title, hint=None):
    """How the listing is linked to the basket medicine, or None if it is another medicine.

    'name'            the product name shows the active ingredient or a synonym (for a combination
                      such as artemether-lumefantrine: every part, e.g. "Artemether/Lumefantrine")
    'brand'           the name shows a brand of the medicine from basket.csv (search_terms / brands),
                      e.g. "Panadol", "Calpol", "Augmentin"
    'site_ingredient' the website's own ingredient field shows it (MyDawa "molecular composition")
    """
    text = (title or "").lower()
    if ACCESSORY_RE.search(text):
        return None
    ingredient = (group["active_ingredient"] or "").lower()
    parts = [p for p in re.split(r"[-+/]", ingredient) if p]
    if len(parts) > 1:
        found = all(_word_found(p[:6], text) for p in parts)          # amoxic + clavul
    else:
        found = _word_found(ingredient, text)
    if found or any(_word_found(w, text) for w in group.get("synonyms", [])):
        return "name"
    ingredient_words = {letters_only(p) for p in [ingredient, *parts]}
    brands = [w for w in [*group.get("search_terms", []), *group.get("brands", [])]
              if letters_only(w) not in ingredient_words]
    if any(_word_found(w, text) for w in brands):
        return "brand"
    if hint:
        h = hint.lower()
        if (all(_word_found(p[:6], h) for p in parts) if len(parts) > 1 else _word_found(ingredient, h)):
            return "site_ingredient"
    return None


def name_shows_group(group, title):
    """True if the product name shows the basket medicine (see match_basket)."""
    return match_basket(group, title) is not None


# ---------------------------------------------------------------- pack size
APOS = r"[`'’´]"
_MULTI_PACK = re.compile(r"\b(\d{1,3})\s*[x×]\s*(\d{1,3})\b(?![.,]\d)(?!\s*(?:mg|mcg|g|gm|ml|iu|%))", re.I)   # 10x10 -> 100
# Last resort, a guess: a bare number at the very end, right after a strength: "Panadol joint 665mg 24" -> 24
_TRAILING_NUMBER = re.compile(r"\b\d+(?:\.\d+)?\s*(?:mg|mcg|g|gm|ml|iu)\s+(\d{1,4})\s*$", re.I)
PACK_PATTERNS = [   # tried in order; the first match wins (PharmaPlus notebook patterns + a few additions)
    re.compile(rf"(?<![\d.])(\d{{1,4}})\s*{APOS}\s*s\b", re.I),                 # 24's  100`s  Capsules14's
    re.compile(rf"\b(\d{{1,4}})s\s*{APOS}", re.I),                            # 3s`
    re.compile(r"\b(\d{1,4})s\b", re.I),                                      # 30s  30S
    re.compile(r"\b(\d{1,4})\s+s\b", re.I),                                   # 32 s
    re.compile(r"\b(\d{1,4})\s*(?:x\s*)?(?:tablets?|tabs?|capsules?|caps?|caplets?|sachets?|satchets?|"
               r"ampoules?|vials?|lozenges?|pills?|pcs|pieces?|softgels?|suppositor(?:y|ies)|"
               r"patch(?:es)?|plasters?|strips?|sticks?|pens?|cartridges?|count)\b", re.I),   # 100 Tablets, 7 Count
    re.compile(r"\b(?:pack|box|bottle|bag|carton)\s+of\s+(\d{1,4})\b", re.I),  # pack of 20
    re.compile(r"\b(\d{1,4})\s*(?:pack|pk)\b", re.I),                           # 50 PACK
    re.compile(r"\bx\s*(\d{1,4})\b", re.I),                                   # x30
]


def pack_from_label(label):
    """RangeChem pack tag such as 'Box 100' or 'BOX30' -> 100 / 30 (RangeChem notebook rule)."""
    m = re.search(r"(\d+)", label or "")
    qty = int(m.group(1)) if m else None
    return qty if qty and 1 <= qty <= 1000 else None


def pack_with_source(name):
    """(pack size, how it was found) from the product name.

    'name'        written clearly: 24's, 30 tabs, 7 Count, 10x10, pack of 20
    'name_guess'  only a bare number at the end after the strength ("665mg 24") - check these
    (None, None)  no pack size in the name
    """
    text = name or ""
    m = _MULTI_PACK.search(text)
    if m:
        qty = int(m.group(1)) * int(m.group(2))
        return (qty, "name") if 1 <= qty <= 1000 else (None, None)
    for pattern in PACK_PATTERNS:
        m = pattern.search(text)
        if m:
            qty = int(m.group(1))
            return (qty, "name") if 1 <= qty <= 1000 else (None, None)
    m = _TRAILING_NUMBER.search(text)
    if m and 2 <= int(m.group(1)) <= 1000:
        return int(m.group(1)), "name_guess"
    return None, None


def pack_from_name(name):
    """Pack size written in the product name, or None if there is none."""
    return pack_with_source(name)[0]


def pack_source(title, pack_qty):
    """How the stored pack size was found: 'name', 'name_guess', 'site' (a site field such as RangeChem's
    'Box 30') or 'none' (no pack size: the listed price is used as it is)."""
    qty, source = pack_with_source(title)
    if not pack_qty:
        return "none"
    return source if qty == pack_qty else "site"


# ---------------------------------------------------------------- combination products
# A product with other active ingredients besides the group's medicine, e.g. "Panadol Cold & Flu",
# "Panadol Extra" (paracetamol + caffeine), "DICLOWARE P (Diclofenac/Paracetamol/Chlorzoxazone)".
COMBINATION_RE = re.compile(r"[a-z)]\s*\+\s*[a-z(]|\d\s*(?:mg|mcg|g|iu)\s*\+|\bc/f\b|cold\s*(?:&|and)\s*flu|\bflu\b(?!-)|\bplus\b|\bextra\b|\bduo\b|"
                            r"\bnight(?:time|ime)?\b", re.I)
_TWO_NAMES_RE = re.compile(r"([a-z]{4,})\s*/\s*([a-z]{4,})", re.I)          # DICLOFENAC/PARACETAMOL
_FLAVOURS = {"orange", "strawberry", "lemon", "honey", "ginger", "blackcurrant", "cherry", "mint", "vanilla",
             "banana", "berry", "mango", "apple"}


# Other active ingredients that appear in combination products sold with a basket medicine, e.g.
# "Fleming (amoxicillin 500mg / clavulanic acid 125mg)", "Jardymet - empagliflozin / metformin",
# "Trampa (paracetamol 325 + tramadol 37.5mg)", "Cetrizet D (cetirizine & pseudoephedrine)".
# The basket's own ingredients are added from basket.csv (other_ingredients); a name that mentions one of
# these, besides the group's own medicine, is a combination product.
PARTNER_STEMS = ["clavul", "clav\\b", "clamlan", "tramad", "caffein", "codein", "pseudoephed", "phenylephr",
                 "chlorzox", "chlorphen", "orphenad", "aceclof", "lornox", "empaglif", "dapaglif", "sitaglip",
                 "vildaglip", "vidaglip", "linaglip", "saxaglip", "glimepir", "gliclaz", "pioglit", "valsart",
                 "telmisart", "olmesart", "irbesart", "candesart", "perindop", "indapam", "bisopro", "nebivol",
                 "ezetim", "rosuvast", "clarithro", "lansopra", "domperid", "flucloxa", "cloxacil", "sulbact",
                 "tazobact", "tinidaz", "amodiaq", "sulfadox", "pyrimeth", "piperaq", "dextrometh", "guaifen",
                 "hyoscin", "simethic", "hctz\\b"]


def _stem_re(stems):
    return re.compile(r"\b(?:" + "|".join(stems) + r")", re.I) if stems else None


def other_ingredient_re(group, basket_ingredients=()):
    """Regex of active ingredients that are NOT this group's medicine (cached per group)."""
    key = (group.get("group_id"), tuple(basket_ingredients))
    if key not in _OTHER_CACHE:
        own = {w.lower()[:6] for w in re.split(r"[-\s]+", group.get("active_ingredient") or "") if w}
        own |= {w.lower()[:6] for w in group.get("synonyms", [])}
        stems = [st for st in PARTNER_STEMS if st[:6] not in own]
        for ing in basket_ingredients:
            for part in re.split(r"[-\s]+", ing):
                # the whole name except its last 2 letters ("hydrochlorothiazi"), so that a salt such as
                # "tramadol hydrochloride" is not mistaken for hydrochlorothiazide
                if len(part) >= 6 and part.lower()[:6] not in own:
                    stems.append(re.escape(part.lower()[:max(6, len(part) - 2)]))
        _OTHER_CACHE[key] = _stem_re(sorted(set(stems)))
    return _OTHER_CACHE[key]


_OTHER_CACHE = {}


def _basket_ingredients(path=Path(__file__).resolve().parent.parent / "config" / "basket.csv"):
    """Active ingredients of all basket medicines (config/basket.csv), e.g. metformin, amlodipine."""
    try:
        with open(path, newline="", encoding="utf-8-sig") as f:
            return sorted({(r.get("active_ingredient") or "").strip().lower() for r in csv.DictReader(f)} - {""})
    except OSError:
        return []


BASKET_INGREDIENTS = _basket_ingredients()


def is_combination(group, title):
    """1 if the name shows a combination product. Groups that are combinations themselves
    (artemether-lumefantrine, amoxicillin-clavulanate) are never flagged."""
    if "-" in (group.get("active_ingredient") or ""):
        return 0
    text = title or ""
    if COMBINATION_RE.search(text):
        return 1
    other = other_ingredient_re(group, BASKET_INGREDIENTS)
    if other and other.search(text):
        return 1
    if _STRENGTH_COMBO.search(text):
        return 1                   # two strengths, e.g. "Cozaar Comp 50/12.5mg", "Panadol Period Pain 500mg/65mg"
    return int(any(not ({a.lower(), b.lower()} & _FLAVOURS) for a, b in _TWO_NAMES_RE.findall(text)))


def fix_brand(title, brand):
    """If the name starts with an originator brand that the site's brand field does not mention,
    the name wins (PharmaPlus listed "Panadol extra tablets 60's" with brand "Gaviscon")."""
    m = ORIGINATOR_RE.match((title or "").strip())
    if brand and m and m.group(1).lower() not in brand.lower():
        return m.group(1).capitalize()
    return brand


# ---------------------------------------------------------------- strength and form
_STRENGTH_COMBO = re.compile(r"(\d+(?:\.\d+)?)\s*(mg|mcg|g|iu)?\s*/\s*(\d+(?:\.\d+)?)\s*(mg|mcg|g|iu)\b(?!\s*/)", re.I)
_STRENGTH = re.compile(r"(\d+(?:\.\d+)?)\s*(mg|mcg|µg|g|gm|iu|%)(?:\s*/\s*(\d+(?:\.\d+)?)?\s*(ml|mls))?(?![a-z])", re.I)


def parse_strength(name):
    """First strength in the name, written in a tidy way: '500mg', '80/12.5mg', '100iu/ml', '250mg/5ml'."""
    text = name or ""
    m = _STRENGTH_COMBO.search(text)
    if m:
        unit = m.group(4).lower()
        return f"{float(m.group(1)):g}/{float(m.group(3)):g}{unit}"
    for m in _STRENGTH.finditer(text):
        value, unit = float(m.group(1)), m.group(2).lower().replace("µg", "mcg").replace("gm", "g")
        if unit == "g" and value >= 5 and not m.group(4):
            continue                    # '75gm', '50g' = weight of a cream or soap, not a strength
        out = f"{value:g}{unit}"
        if m.group(4):
            out += f"/{float(m.group(3)):g}ml" if m.group(3) else "/ml"
        return out
    return None


FORMS = [  # first match wins
    ("injection", r"inject|\binj\b|\bvials?\b|ampoule|\bamps?\b|infusion|\biv\b|solostar|flexpen|penfill|"
                  r"cartridge|catridge|\bpens?\b|pre-?filled|syringe|insulin|humalog|mixtard|actrapid|insulatard|lantus|"
                  r"novorapid|novomix"),
    ("inhaler", r"inhaler|evohaler|accuhaler|turbuhaler|rotacap|puffer|\bmdi\b"),
    ("nebuliser", r"nebule|nebuli[sz]|respirator"),
    ("eye_ear_drops", r"eye ?drops?|ear ?drops?|eye ointment|ophthalmic"),
    ("suppository", r"suppositor|pessar|\bsupps?\b"),
    ("capsule", r"capsule|\bcaps?\b|softgel|gelcap"),
    ("tablet", r"tablet|\btabs?\b|caplet|eff[ae]r?[ae]?v[ae]?scent|\beff\b|dispersible|chewable|\bretard\b|\bsr\b|\bxr\b|"
                r"\bmelt(?:let)?s?\b"),
    ("oral_liquid", r"syrup|\bsyr\b|suspension|\bsusp\b|elixir|oral solution|liquid|linctus|mixture|\bdrops?\b"),
    ("sachet", r"sachet|satchet|granule"),
    ("topical", r"cream|ointment|\bgel\b|lotion|soap|shampoo|\bspray\b|plaster|patch"),
]
FORMS_RE = [(form, re.compile(pattern, re.I)) for form, pattern in FORMS]


def parse_form(name):
    for form, rx in FORMS_RE:
        if rx.search(name or ""):
            return form
    return None


# ---------------------------------------------------------------- volume, weight, pack unit
_VOLUME = re.compile(r"(\d+(?:\.\d+)?)\s*(ml|mls|litres?|liters?|ltrs?|l)\b", re.I)
_WEIGHT = re.compile(r"(\d+(?:\.\d+)?)\s*(g|gm|gms|grams?)\b", re.I)


def _amount_not_ratio(pattern, text, minimum):
    """First amount that is not the '/5ml' part of a strength such as 250mg/5ml."""
    for m in pattern.finditer(text or ""):
        before = text[max(0, m.start() - 3):m.start()]
        after = text[m.end():m.end() + 2]
        if before.rstrip().endswith("/") or after.strip().startswith("/"):
            continue
        value = float(m.group(1))
        if m.group(2).lower().startswith(("l", "lt")) and not m.group(2).lower().startswith("ml"):
            value *= 1000
        if value >= minimum:
            return value
    return None


def volume_ml(name):
    """Bottle / tube volume in ml: 'Syrup 250mg/5ml 100ml' -> 100."""
    return _amount_not_ratio(_VOLUME, name, 1)


def weight_g(name):
    """Cream / gel weight in g: 'Cream 5% 10g' -> 10 (only used for creams, gels, ointments)."""
    return _amount_not_ratio(_WEIGHT, name, 2)


PIECE_FORMS = {"tablet": "tablet", "capsule": "capsule", "suppository": "piece", "sachet": "piece"}
LIQUID_FORMS = {"oral_liquid", "eye_ear_drops", "nebuliser"}
SINGLE_ITEM_FORMS = {"injection", "inhaler"}      # one vial / inhaler when no count is written


def measure(form, title, pack_qty=None, pack_source=None, strength=None):
    """(pack_qty, pack_unit, pack_qty_source): what the price buys.

    Tablets / capsules: number of pieces. Syrups / drops: ml. Creams / gels: g (or ml).
    Injections and inhalers: number of vials/ampoules/inhalers (1 when no count is written).
    """
    parsed, parsed_source = pack_with_source(title)
    if pack_qty:
        count, count_source = pack_qty, (parsed_source if parsed == pack_qty else (pack_source or "site"))
    else:
        count, count_source = parsed, parsed_source
    if form in PIECE_FORMS:
        return (count, PIECE_FORMS[form], count_source) if count else (None, PIECE_FORMS[form], None)
    if form in LIQUID_FORMS:
        ml = volume_ml(title)
        if ml:
            return ml, "ml", "name"
        return (count, "piece", count_source) if count else (None, "ml", None)
    if form == "topical":
        g, ml = weight_g(title), volume_ml(title)
        if g:
            return g, "g", "name"
        if ml:
            return ml, "ml", "name"
        return (count, "piece", count_source) if count else (None, "g", None)
    if form == "injection" and strength and "iu/ml" in strength:
        m = re.search(r"(\d{1,2})\s*[x×]\s*(\d+(?:\.\d+)?)\s*ml", title or "", re.I)    # "cartridge 5x3.0ml"
        if m:
            return int(m.group(1)) * float(m.group(2)), "ml", "name"
        ml = volume_ml(title)                      # insulin: price per ml (vials of 10 ml, cartridges 5 x 3 ml)
        if ml:
            return (ml * count if count and count <= 10 else ml), "ml", "name"
    if form in SINGLE_ITEM_FORMS:
        return (count, "piece", count_source) if count else (1, "piece", "single_item")
    return (count, "piece", count_source) if count else (None, None, None)


def price_per_unit(price, price_basis, pack_qty):
    """Price per tablet / capsule / ml / g. None when it cannot be known:
    no price, the site does not say what the price is for (unit_unknown), or no pack size."""
    if price is None or price_basis in (None, "unit_unknown"):
        return None
    if price_basis in UNIT_BASES:
        return round(price, 4)
    if not pack_qty:
        return None
    return round(price / pack_qty, 4)


def strength_parts(strength):
    """'500mg' -> (500.0, 'mg');  '250mg/5ml' -> (250.0, 'mg/5ml');  '80/12.5mg' -> (80.0, 'mg', combo)."""
    if not strength:
        return None, None
    m = re.match(r"(\d+(?:\.\d+)?)(?:/\d+(?:\.\d+)?)?(.*)$", strength)
    if not m:
        return None, None
    return float(m.group(1)), (m.group(2) or None)


FORM_CODES = {"tablet": "TAB", "capsule": "CAP", "oral_liquid": "LIQ", "injection": "INJ", "topical": "TOP",
              "eye_ear_drops": "DRP", "inhaler": "INH", "nebuliser": "NEB", "suppository": "SUP", "sachet": "SAC"}


def group_key(basket_id, form, strength):
    """The comparable group: basket medicine + dosage form + strength, e.g. G01-TAB-500MG."""
    if not (basket_id and form and strength):
        return None
    return f"{basket_id}-{FORM_CODES.get(form, form.upper())}-{strength.upper()}"


# ---------------------------------------------------------------- strength rules (config/strength_rules.csv)
STRENGTH_RULES_PATH = Path(__file__).resolve().parent.parent / "config" / "strength_rules.csv"


def load_strength_rules(path=STRENGTH_RULES_PATH):
    """Products whose name never gives the strength, but whose strength is fixed (e.g. Panadol Advance =
    paracetamol 500 mg). Rules are PROPOSED in the file and must be confirmed by the supervisor."""
    path = Path(path)
    if not path.is_file():
        return []
    with open(path, newline="", encoding="utf-8-sig") as f:
        return [(r["basket_id"].strip(), re.compile(r["pattern"], re.I), r["form"].strip() or None,
                 r["strength"].strip().lower()) for r in csv.DictReader(f) if r.get("pattern")]


STRENGTH_RULES = load_strength_rules()


def strength_rule(basket_id, title):
    for rule_basket, pattern, form, strength in STRENGTH_RULES:
        if rule_basket == basket_id and pattern.search(title or ""):
            return form, strength
    return None


# ---------------------------------------------------------------- one call for all
def finalize(rows, site, group, collected_at, week):
    """Standard records for one search word's rows (all found through one basket medicine)."""
    out = []
    for row in rows:
        rec = {field: row.get(field) for field in RECORD_FIELDS}
        title = clean_text(row.get("title_raw")) or ""
        rec.update(site_id=site, collected_at=collected_at, week=week, title_raw=title or None,
                   basket_id=group["group_id"])
        rec["brand_name"] = fix_brand(title, clean_text(row.get("brand_name")))
        method = match_basket(group, title, row.get("ingredient_hint"))
        rec["is_combination"] = is_combination(group, title)
        if method and rec["is_combination"]:
            method = None          # e.g. "Telmisartan/Amlodipine": another medicine, not the basket's amlodipine
            rec["offbasket_reason"] = "combination product"
        elif not method:
            rec["offbasket_reason"] = "another medicine"
        rec["in_basket"] = method is not None
        rec["match_method"] = method or "search_only"
        rec["match_score"] = 1.0 if method else None
        rec["active_ingredient"] = group["active_ingredient"] if method else None
        rec["form"] = row.get("form") or parse_form(title)
        rec["form_source"] = "name" if rec["form"] else None
        rec["strength"] = row.get("strength") or parse_strength(title)
        rec["strength_source"] = "name" if rec["strength"] else None
        if rec["form"] == "injection" and rec["strength"] and re.fullmatch(r"\d+(?:\.\d+)?iu", rec["strength"]):
            rec["strength"] += "/ml"               # insulin: "100iu" in a name means 100 IU per ml (U-100)
        rule = strength_rule(group["group_id"], title) if method and not rec["strength"] else None
        if rule and rec["form"] and rule[0] and rec["form"] != rule[0]:
            rule = None            # e.g. "Calpol 6+ Fastmelts" tablets must not get the 6+ syrup's 250mg/5ml
        if rule:
            rec["strength"], rec["strength_source"] = rule[1], "rule"
            if not rec["form"] and rule[0]:
                rec["form"], rec["form_source"] = rule[0], "rule"
        if not rec["form"] and method and group.get("form") in ("tablet", "capsule") and rec["strength"] \
                and "ml" not in rec["strength"] and not volume_ml(title) and pack_from_name(title):
            # e.g. "Atenolol 25mg 28s": a strength in mg and a count of pieces, no word for the form:
            # the basket's solid form (tablet / capsule) is used; form_source says so
            rec["form"], rec["form_source"] = group["form"], "basket"
        rec["strength_value"], rec["strength_unit"] = strength_parts(rec["strength"])
        rec["pack_qty"], rec["pack_unit"], rec["pack_qty_source"] = measure(
            rec["form"], title, row.get("pack_qty"), "site" if row.get("pack_qty") else None, rec["strength"])
        rec["unit_price"] = price_per_unit(rec["price"], rec["price_basis"], rec["pack_qty"])
        if rec["price_basis"] in UNIT_BASES and rec["pack_unit"] in ("ml", "g") and rec["unit_price"] is not None:
            # the site says the price is for ONE piece (e.g. one 3 ml insulin cartridge): price per ml = price / ml per piece
            multi = re.search(r"(\d{1,2})\s*[x×]\s*\d+(?:\.\d+)?\s*(?:ml|g)", title, re.I)
            pieces = int(multi.group(1)) if multi else pack_from_name(title)
            rec["unit_price"] = round(rec["price"] / (rec["pack_qty"] / pieces), 4) if pieces else None
        rec["group_id"] = None if rec["is_combination"] or not method else \
            group_key(group["group_id"], rec["form"], rec["strength"])
        rec["brand_tier"] = brand_tier(site, title, rec["brand_name"], group["active_ingredient"],
                                       group.get("synonyms", []))
        if not rec["listing_id"]:                       # last resort: name + price (RangeChem notebook rule)
            rec["listing_id"] = f"{title}|{rec['price']}"
        out.append(rec)
    return out
