"""Settings for the whole project.

Values come from the .env file in the project folder (copy .env.example to .env).
Nothing secret is written in the code. Relative paths are relative to the project folder,
so the same settings work on Linux and on Windows.
"""
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_env_file(path):
    """Read KEY=VALUE lines from .env. Values already set in the environment win."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


_load_env_file(ROOT / ".env")


def _path(name, default):
    p = Path(os.environ.get(name) or default).expanduser()
    return p if p.is_absolute() else ROOT / p


DB_PATH = _path("DB_PATH", "data/pharma_nairobi.sqlite")   # one file per city
TEST_DB_PATH = _path("TEST_DB_PATH", "data/test_run.sqlite")
BASKET_PATH = _path("BASKET_PATH", "config/basket.csv")
LOG_DIR = _path("LOG_DIR", "logs")

CITY = os.environ.get("CITY") or "Nairobi"
# The website with the best basket coverage (35 of 35 groups, real stock numbers) = the main website;
# the others are used for robustness checks (project description, "Choosing the city and websites").
MAIN_SITE = os.environ.get("MAIN_SITE") or "pharmaplus_ke"

# The project brief asks scrapers to identify themselves. Set CONTACT_EMAIL in .env.
CONTACT_EMAIL = os.environ.get("CONTACT_EMAIL") or "research-team@example.org"
USER_AGENT = os.environ.get("USER_AGENT") or f"CenterResearchBot/1.0 (contact: {CONTACT_EMAIL})"

# Optional overrides (normally leave empty - the scrapers obtain these automatically)
PHARMAPLUS_AUTH_TOKEN = os.environ.get("PHARMAPLUS_AUTH_TOKEN") or ""

LOG_LEVEL = (os.environ.get("LOG_LEVEL") or "INFO").upper()

# Nairobi is UTC+3 all year (no daylight saving), so a fixed offset is exact and
# needs no time-zone database (Windows does not ship one).
NAIROBI = timezone(timedelta(hours=3))

VOLUME_DROP_WARNING = 0.30   # warn if a site collects >30 % fewer listings than its recent average
VOLUME_HISTORY_WEEKS = 4


def now_nairobi():
    return datetime.now(NAIROBI)


def week_of(dt):
    """ISO week label such as 2026-W45 (Monday-Sunday weeks)."""
    return dt.strftime("%G-W%V")
