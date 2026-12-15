# Codebook – `data/pharma_nairobi.sqlite`

One SQLite file per city. Source: **W** = website, **B** = `config/basket.csv`, **R** = PPB register,
**D** = derived by the pipeline, **P** = pipeline bookkeeping. Weeks are ISO weeks (Monday–Sunday) in Nairobi time,
e.g. `2026-W46`; the scheduled run is on Sunday 01:00, the last day of its week.

## sites – one row per website
| Field | Type | Source | Definition | Cleaning rule |
|---|---|---|---|---|
| site_id | TEXT PK | P | short code, e.g. `pharmaplus_ke` | fixed in each collector (`SITE`) |
| name | TEXT | P | website name | `scrapers/__init__.py` SITE_INFO |
| base_url | TEXT | P | home page | – |
| city | TEXT | P | city of the study | `.env` CITY (Nairobi) |
| is_main | INTEGER | P | 1 = main website (best basket coverage), others = robustness | `.env` MAIN_SITE |

## runs – one row per website and weekly run
| Field | Type | Source | Definition | Cleaning rule |
|---|---|---|---|---|
| run_id | INTEGER PK | P | run number | autoincrement |
| site_id | TEXT | P | website | – |
| week | TEXT | P | ISO week of the run | Nairobi time |
| started_at, finished_at | TEXT | P | ISO date-time (UTC+3) | – |
| n_rows | INTEGER | D | basket listings with a price row this week | after the run |
| status | TEXT | P | running / success / partial (some search words failed) / failed | a run left `running` is set to failed at the next start |
| error | TEXT | P | error message | – |
| n_priced, n_in_stock | INTEGER | D | listings with a price / marked in stock | – |
| n_basket_groups | INTEGER | D | basket medicines found (of 35) | – |
| n_comparable_groups | INTEGER | D | comparable groups found | – |
| n_offbasket | INTEGER | D | other medicines set aside | – |
| n_errors | INTEGER | D | failed search words | – |
| previous_average | REAL | D | average n_rows of the previous 4 weeks | – |
| volume_warning | INTEGER | D | 1 = more than 30% below previous_average (writes `logs/ALERT_<date>.txt`) | – |

## register – PPB register of retained products
| Field | Type | Source | Definition | Cleaning rule |
|---|---|---|---|---|
| reg_id | TEXT PK | R | product registration number, e.g. `H2026/CTD13459/29676` | – |
| product_name | TEXT | R | trade name | – |
| active_ingredient | TEXT | R | INN of the API (the site shortens long lists) | "…" removed |
| form | TEXT | R | dosage form | – |
| strength, pack_size, rx_status, atc | TEXT | R | not in the PPB public list | empty |
| manufacturer | TEXT | R | marketing authorisation holder | – |
| country | TEXT | R | country of origin | – |
| local_foreign | TEXT | R | Local / Foreign | for extension C |
| registered_on, expires_on | TEXT | R | as shown by PPB | – |
| loaded_at | TEXT | P | when loaded | `load_register.py`, monthly |

## basket – the 35 basket medicines (what is searched)
| Field | Type | Source | Definition | Cleaning rule |
|---|---|---|---|---|
| basket_id | TEXT PK | B | `G01` … `G35` | – |
| category | TEXT | B | therapeutic category, e.g. Pain, Malaria, Antibiotics (PROPOSED, as in the project description's basket table) | – |
| active_ingredient | TEXT | B | e.g. paracetamol; combinations with `-` (artemether-lumefantrine) | lower case |
| form, strength | TEXT | B | the basket's main form and strength, e.g. tablet, 500mg (PROPOSED) | – |
| search_terms | TEXT | B | words searched on every website (`;`) | – |
| synonyms | TEXT | B | other names / spellings of the ingredient (`;`) | used for matching only |
| brands | TEXT | B | single-ingredient brands (`;`), e.g. Calpol | used for matching only |

## product_groups – comparable groups
| Field | Type | Source | Definition | Cleaning rule |
|---|---|---|---|---|
| group_id | TEXT PK | D | basket medicine + form code + strength, e.g. `G01-TAB-500MG`, `G01-LIQ-120MG/5ML` | form codes: TAB, CAP, LIQ, INJ, TOP, DRP, INH, NEB, SUP, SAC |
| active_ingredient | TEXT | B | ingredient of the basket medicine | – |
| form | TEXT | D | tablet, capsule, oral_liquid, injection, topical, eye_ear_drops, inhaler, nebuliser, suppository, sachet | from the name (rules in `processing/normalization.py`) |
| strength_value, strength_unit | REAL, TEXT | D | 500 + `mg`; 120 + `mg/5ml`; 100 + `iu/ml` | from `strength` |
| strength | TEXT | D | strength as text | – |
| basket_id | TEXT | B | basket medicine | – |
| is_basket_main | INTEGER | D | 1 = the basket's main form and strength | – |

## listings – one row per product listing of a website (UNIQUE site_id + listing_id)
| Field | Type | Source | Definition | Cleaning rule |
|---|---|---|---|---|
| listing_key | INTEGER PK | P | internal key | – |
| site_id | TEXT | P | website | – |
| listing_id | TEXT | W | the website's product id (SKU, item number, product number, or the cleaned name where the site has none) | stable across weeks |
| url | TEXT | W | product page | Thyme: link works although its words look unrelated |
| title_raw | TEXT | W | product name as shown | spaces collapsed |
| brand_name | TEXT | W | brand field of the site (PharmaPlus, MyDawa) | a name starting with an originator brand wins over a contradicting brand field |
| manufacturer, country | TEXT | R | from the register once matched | empty until matched |
| active_ingredient | TEXT | B | ingredient of the basket medicine | – |
| form | TEXT | D | dosage form (see product_groups) | from the name |
| form_source | TEXT | D | `name`, `basket` (strength in mg + count, no form word → basket's tablet/capsule), `rule` | – |
| strength | TEXT | D | e.g. `500mg`, `250mg/5ml`, `100iu/ml`, `80/480mg` | first strength in the name; "100iu" for insulin → 100iu/ml; weights of 5 g+ are not strengths |
| strength_source | TEXT | D | `name` or `rule` (`config/strength_rules.csv`, PROPOSED) | – |
| strength_value, strength_unit | REAL, TEXT | D | split of strength | – |
| pack_qty | REAL | W/D | what one price buys: tablets/capsules, ml, g, pieces | from the name (24's, 30 tabs, 10x10, 7 Count, 100ml, 50g); RangeChem pack label; insulin 5x3ml = 15 ml |
| pack_unit | TEXT | D | tablet, capsule, ml, g, piece | – |
| pack_qty_source | TEXT | D | `name`, `name_guess` (bare number after the strength), `site`, `single_item` (injection/inhaler without count) | – |
| basket_id | TEXT | B | basket medicine whose search found it | first basket wins, unless the listing was unusable there (combination) and is a proper product of another |
| group_id | TEXT | D | comparable group; NULL when form or strength is unknown | – |
| reg_id | TEXT | D | register entry (matching model) | NULL until matched |
| brand_tier | TEXT | D | originator / branded_generic / generic / own_brand | originator list in `normalization.py` (to agree with the supervisor); own brand = pharmacy's label |
| match_method | TEXT | D | `name`, `brand`, `site_ingredient` | – |
| match_score | REAL | D | 1.0 for rule matches; for the ML model later | – |
| price_basis | TEXT | W/D | `pack` / `unit` (site says), `pack_assumed` (site says nothing), `unit_unknown` (site mixes, Pharmily tablets) | – |
| rx_only | INTEGER | W | 1 = prescription needed (where the site says) | Delivery Pharmacy: 1 reliable, 0 not proof of OTC; Our Mall: empty |
| is_combination | INTEGER | D | 1 = other active ingredients too | the name has `+`, cold & flu / extra / plus / duo, another active ingredient (another basket medicine or a common partner such as clavulanic acid, tramadol, codeine, pseudoephedrine, valsartan, empagliflozin), or two strengths (`50/12.5mg`); such listings are set aside (offbasket). Basket groups that are combinations themselves (G04, G23) are never flagged |
| first_seen, last_seen | TEXT | P | first / last week seen | – |

## branches
| Field | Type | Source | Definition | Cleaning rule |
|---|---|---|---|---|
| branch_key | INTEGER PK | P | 0 = one price for the whole website | – |
| site_id, branch_id | TEXT | W | e.g. thyme_ke, 7 | UNIQUE |
| address, lat, lon | TEXT, REAL | W | not shown by the websites | empty |

## prices – one row per listing, branch and week (PRIMARY KEY listing_key + branch_key + week)
| Field | Type | Source | Definition | Cleaning rule |
|---|---|---|---|---|
| listing_key | INTEGER | P | listing | – |
| branch_key | INTEGER | P | 0 = whole website | – |
| week, collected_at | TEXT | P | ISO week; date-time of the search | – |
| price | REAL | W | price shown, KES | currency sign and thousands separators removed; 0 → NULL |
| price_old | REAL | W | price before a discount | only when higher than price |
| currency | TEXT | W | KES | – |
| in_stock | INTEGER | W | 1 / 0 / NULL (unknown) | Thyme: 1 = not marked out of stock; RangeChem: NULL for prescription items |
| stock_qty | REAL | W | stock quantity (PharmaPlus, Pharmily, MyDawa, Our Mall) | – |
| rating, reviews_n | REAL, INTEGER | W | rating: RangeChem only; reviews: not shown by these websites | empty when not shown |
| unit_price | REAL | D | price per tablet / capsule / ml / g | price ÷ pack_qty; = price when price_basis is unit; NULL when unit_unknown or no pack size |
| run_id | INTEGER | P | run | – |
| search_term | TEXT | P | search word that found it first that week | – |

Never overwritten (a trigger blocks UPDATE); a second find in the same week is ignored.

## search_log, offbasket_listings
| Table | Fields | Definition |
|---|---|---|
| search_log | run_id, site_id, week, basket_id, search_term, n_rows, n_in_basket, ok, error, logged_at | one row per search word and run; `--resume` skips words with ok = 1 this week |
| offbasket_listings | site_id, week, basket_id, search_term, listing_id, title_raw, price, url, reason, run_id | products the search returned that are not the basket medicine (`another medicine`) or are combinations (`combination product`); never analysed |

## Views
| View | Definition |
|---|---|
| unit_prices | prices × listings with a unit price and a group: week, site_id, group_id, basket_id, brand_tier, branch_key, unit_price, pack_unit, price, price_old, pack_qty, in_stock, reviews_n, listing fields |
| v_weekly_comparison | website × group × week: listings, in stock, n_brand, n_other, min / average / max unit price |
| v_basket_coverage | website × week: basket medicines found (of 35), comparable groups, listings, share matched to a group |

## Analysis-ready rows (`export_csv.py`)
A basket listing of the week is analysis-ready when it has a price, a group (form and strength known), a unit price,
is not marked `exclude` in `config/manual_review.csv`, and its unit price is within 0.5–5,000 KES per
tablet/capsule/piece or 0.05–2,000 KES per ml/g (or marked `keep`). Analyses use in-stock rows (`in_stock = 1`).
Columns: week, site_id, category, basket_id, group_id, active_ingredient, form, strength, brand_name, brand_tier,
is_brand, branch_key, unit_price, lnp, pack_unit, pack_qty, pack_qty_source, price, price_old, currency, in_stock,
stock_qty, rating, reviews_n, rx_only, is_main_site, listing_id, title_raw, url.
`lnp` = ln(unit_price); `is_brand` = 1 for originator and branded generic (base category: generic / own brand).
