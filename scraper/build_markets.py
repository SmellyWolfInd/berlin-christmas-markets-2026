#!/usr/bin/env python3
"""Parse Berlin.de detail pages, merge with official ODIS WeihnachtsmarktFinder
data, geocode any missing coordinates via Nominatim, and write markets.json / markets.js.
"""
from __future__ import annotations

import json
import re
import time
import unicodedata
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import date, datetime, timedelta
from difflib import SequenceMatcher
from pathlib import Path

from bs4 import BeautifulSoup

ROOT = Path("/workspace/berlin-christmas-markets-2026")
TMP = Path("/tmp/berlin-markets")
PAGES = TMP / "pages"
EN_PAGES = TMP / "en-pages"
LISTINGS = TMP / "listings"
ODIS_PATH = TMP / "odis-berlin-markets.json"
CATALOG_PATH = TMP / "catalog-urls.json"
OUT_JSON = ROOT / "markets.json"
OUT_JS = ROOT / "markets.js"

BERLIN_LAT = (52.33, 52.68)
BERLIN_LON = (13.08, 13.77)
NOMINATIM_UA = "BerlinChristmasMarketMap/1.0 (local research map; contact via github.com/SmellyWolfInd)"

MONTHS = {
    "januar": 1, "january": 1, "jan": 1,
    "februar": 2, "february": 2, "feb": 2,
    "maerz": 3, "märz": 3, "march": 3, "mar": 3,
    "april": 4, "apr": 4,
    "mai": 5, "may": 5,
    "juni": 6, "june": 6, "jun": 6,
    "juli": 7, "july": 7, "jul": 7,
    "august": 8, "aug": 8,
    "september": 9, "sep": 9, "sept": 9,
    "oktober": 10, "october": 10, "oct": 10, "okt": 10,
    "november": 11, "nov": 11,
    "dezember": 12, "december": 12, "dez": 12, "dec": 12,
}

SLUG_TO_NEIGHBORHOOD = {
    "charlottenburg": "Charlottenburg",
    "wilmersdorf": "Wilmersdorf",
    "friedrichshain": "Friedrichshain",
    "kreuzberg": "Kreuzberg",
    "hellersdorf": "Hellersdorf",
    "marzahn": "Marzahn",
    "hohenschoenhausen": "Hohenschönhausen",
    "lichtenberg": "Lichtenberg",
    "koepenick": "Köpenick",
    "treptow": "Treptow",
    "mitte": "Mitte",
    "tiergarten": "Tiergarten",
    "wedding": "Wedding",
    "neukoelln": "Neukölln",
    "pankow": "Pankow",
    "prenzlauer-berg": "Prenzlauer Berg",
    "weissensee": "Weißensee",
    "reinickendorf": "Reinickendorf",
    "schoeneberg": "Schöneberg",
    "tempelhof": "Tempelhof",
    "spandau": "Spandau",
    "steglitz": "Steglitz",
    "zehlendorf": "Zehlendorf",
}
NEIGHBORHOOD_TO_BEZIRK = {
    "Charlottenburg": "Charlottenburg-Wilmersdorf",
    "Wilmersdorf": "Charlottenburg-Wilmersdorf",
    "Friedrichshain": "Friedrichshain-Kreuzberg",
    "Kreuzberg": "Friedrichshain-Kreuzberg",
    "Hellersdorf": "Marzahn-Hellersdorf",
    "Marzahn": "Marzahn-Hellersdorf",
    "Hohenschönhausen": "Lichtenberg",
    "Lichtenberg": "Lichtenberg",
    "Köpenick": "Treptow-Köpenick",
    "Treptow": "Treptow-Köpenick",
    "Mitte": "Mitte",
    "Tiergarten": "Mitte",
    "Wedding": "Mitte",
    "Neukölln": "Neukölln",
    "Pankow": "Pankow",
    "Prenzlauer Berg": "Pankow",
    "Weißensee": "Pankow",
    "Reinickendorf": "Reinickendorf",
    "Schöneberg": "Tempelhof-Schöneberg",
    "Tempelhof": "Tempelhof-Schöneberg",
    "Spandau": "Spandau",
    "Steglitz": "Steglitz-Zehlendorf",
    "Zehlendorf": "Steglitz-Zehlendorf",
}

PROMO_SNIPPETS = (
    "glühwein, gebrannte mandeln und eisstockschießen",
    "welcher weihnachtsmarkt findet heute",
    "oh du fröhliche weihnachtszeit",
    "die wichtigsten informationen für die weihnacht",
    "hundegesetz, auslaufgebiete",
    "mit der weihnachtsmarktsuche",
    "übersicht der in berlin stattfindenden events",
    "in berlin finden jedes jahr über 100",
)

TBA_RE = re.compile(
    r"noch nicht bekannt|nicht bekannt|not yet known|not yet announced|\bTBA\b|steht noch nicht",
    re.I,
)


def norm_txt(s: str) -> str:
    s = unicodedata.normalize("NFKC", s or "")
    s = s.replace("ß", "ss").replace("–", "-").replace("—", "-")
    s = "".join(c for c in unicodedata.normalize("NFD", s) if unicodedata.category(c) != "Mn")
    s = s.lower()
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return " ".join(s.split())


def name_key(s: str) -> str:
    s = norm_txt(s)
    for w in (
        "weihnachtsmarkt", "adventsmarkt", "adventmarkt", "weihnachtsbasar",
        "adventsbasar", "christmas market", "wintermarkt", "winter market",
        "weihnachtszauber", "weihnachtsfest", "weihnachtsrummel", "lichtermarkt",
        "julebasar", "xmas", "berliner", "berlin",
    ):
        s = s.replace(w, " ")
    return " ".join(s.split())


def dl_map(soup: BeautifulSoup) -> dict[str, str]:
    out: dict[str, str] = {}
    for dl in soup.find_all("dl"):
        for dt, dd in zip(dl.find_all("dt"), dl.find_all("dd")):
            k = " ".join(dt.get_text(" ", strip=True).split()).rstrip(":")
            v = " ".join(dd.get_text(" ", strip=True).split())
            v = re.sub(r"\s*Zum Stadtplan\s*$", "", v).strip()
            v = re.sub(r"\s*City map\s*$", "", v).strip()
            if k and v:
                out.setdefault(k, v)
    return out


def is_promo(text: str) -> bool:
    n = norm_txt(text)
    return any(p in n for p in PROMO_SNIPPETS)


def extract_description(soup: BeautifulSoup) -> str:
    chunks = []
    for el in soup.select("div.modul-text_bild.paragraph"):
        t = " ".join(el.get_text(" ", strip=True).split())
        t = re.sub(r"\s+", " ", t).strip()
        if len(t) < 40 or is_promo(t):
            continue
        chunks.append(t)
    if not chunks:
        for el in soup.select(".modul-text_bild p"):
            t = " ".join(el.get_text(" ", strip=True).split())
            if len(t) >= 40 and not is_promo(t):
                chunks.append(t)
    text = " ".join(chunks).strip()
    # keep it to a reasonable length; later we summarize to 2-3 sentences
    return text


def parse_coords(soup: BeautifulSoup):
    el = soup.select_one("[data-marker-lat][data-marker-long]")
    if el:
        try:
            lat = float(el["data-marker-lat"])
            lon = float(el["data-marker-long"])
            if in_berlin(lat, lon):
                return lat, lon, "berlin.de"
        except (TypeError, ValueError):
            pass
    meta = soup.find("meta", attrs={"name": "geo.position"})
    if meta and meta.get("content"):
        m = re.match(r"\s*(-?\d+\.\d+)\s*,\s*(-?\d+\.\d+)", meta["content"])
        if m:
            lat, lon = float(m.group(1)), float(m.group(2))
            if in_berlin(lat, lon):
                return lat, lon, "berlin.de-meta"
    return None, None, None


def in_berlin(lat, lon) -> bool:
    try:
        lat = float(lat)
        lon = float(lon)
    except (TypeError, ValueError):
        return False
    return BERLIN_LAT[0] <= lat <= BERLIN_LAT[1] and BERLIN_LON[0] <= lon <= BERLIN_LON[1]


def parse_odis_date(s: str) -> date | None:
    if not s or s in ("0", "None"):
        return None
    s = s.strip()
    for fmt in ("%d.%m.%y", "%d.%m.%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def daterange(d0: date, d1: date):
    cur = d0
    while cur <= d1:
        yield cur
        cur += timedelta(days=1)


def month_from_token(tok: str) -> int | None:
    tok = tok.lower().replace(".", "")
    return MONTHS.get(tok)


def parse_german_dates(text: str) -> tuple[list[date], bool, list[date], str]:
    """Return (open_or_range_dates, is_explicit_list, closed_dates, note).

    If the text is a continuous range (von-bis), returns [start, end] as a
    2-item span plus is_explicit_list=False. If it lists specific days or
    Advent weekends, returns the full explicit list with is_explicit_list=True.
    """
    if not text or TBA_RE.search(text):
        return [], False, [], "tba"

    raw = text.replace("–", "-").replace("—", "-")
    raw = raw.replace(" bis einschließlich ", " bis ")
    closed: list[date] = []

    # Pull closed phrases out first
    closed_pat = re.compile(
        r"(?:geschlossen(?:\s+am|\s+vom|\s+an)?|closed(?:\s+on)?)\s+([^.;|]+)",
        re.I,
    )
    for m in closed_pat.finditer(raw):
        closed.extend(parse_date_list(m.group(1)))

    # Advent weekends with explicit parenthetical dates
    advent = re.search(
        r"adventswochenenden[^(]{0,40}\(([^)]+)\)", raw, re.I,
    )
    if advent:
        dates = parse_date_list(advent.group(1), default_year=2026)
        if dates:
            return dates, True, closed, "advent-weekend-list"

    if re.search(r"an allen adventswochenenden", raw, re.I):
        # Default Advent weekends 2026: Sat+Sun (and Fri if "wochenende" often Fri-Sun —
        # without explicit days use Sat+Sun, the common Berlin.de meaning)
        dates = []
        # 2026 Advent Sundays: 29 Nov, 6/13/20 Dec; weekends Sat+Sun
        for sunday in (date(2026, 11, 29), date(2026, 12, 6), date(2026, 12, 13), date(2026, 12, 20)):
            dates.append(sunday - timedelta(days=1))
            dates.append(sunday)
        return dates, True, closed, "advent-weekends-default-sat-sun"

    dates = parse_date_list(raw, default_year=2026)
    if not dates:
        return [], False, closed, "unparsed"

    # A two-date "X bis Y" (or "X to Y") spanning more than a few days is a range
    bis = bool(re.search(r"\bbis\b|\bto\b|\buntil\b|\buntil\b", raw, re.I))
    if bis and len(dates) == 2 and (dates[1] - dates[0]).days > 2:
        return dates, False, closed, "range"
    if bis and len(dates) >= 2:
        # "27. bis 29. November, 04. bis 06. ..." already expanded by parse_date_list
        return dates, True, closed, "list"
    return dates, True, closed, "list" if len(dates) >= 1 else "unparsed"


def parse_date_list(text: str, default_year: int = 2026) -> list[date]:
    """Parse mixed German date lists/ranges such as
    '27. bis 29. November, 04. bis 06., 11. bis 13. sowie 18. bis 20. Dezember 2026'
    or '28. und 29. November, 05., 06., 12., 13., 19. und 20. Dezember 2026'
    or '23. November 2026 bis 3. Januar 2027'
    or '5. Dezember 2026'.
    """
    text = text.replace("–", "-").replace("—", "-")
    text = re.sub(r"\s+", " ", text).strip()
    # tokenize remaining month/day/year/bis/und/sowie/commas
    # Work left-to-right collecting day numbers and applying upcoming month/year.
    # Strategy: split on commas / sowie / und that separate groups, but "und" also
    # joins days of the same month ("28. und 29. November").
    # We'll scan with a regex for day, optional bis day, optional month, optional year.
    # Then fill forward/backward months.

    # First, find all (day, optional-endday, optional month, optional year) atoms
    # and also bare year.
    token_re = re.compile(
        r"(?P<d1>\d{1,2})\.\s*(?:(?:bis|and|to|until|-)\s*(?P<d2>\d{1,2})\.\s*)?"
        r"(?P<mon>[A-Za-zäöüÄÖÜß]+)?\s*(?P<year>20\d{2})?",
        re.I,
    )
    atoms = []
    for m in token_re.finditer(text):
        # skip matches that are clearly times (followed by Uhr) if no month and day>31 already impossible
        after = text[m.end():m.end() + 8]
        if re.match(r"\s*uhr", after, re.I):
            continue
        d1 = int(m.group("d1"))
        d2 = int(m.group("d2")) if m.group("d2") else None
        mon = month_from_token(m.group("mon")) if m.group("mon") else None
        year = int(m.group("year")) if m.group("year") else None
        if d1 > 31 or (d2 is not None and d2 > 31):
            continue
        atoms.append({"d1": d1, "d2": d2, "mon": mon, "year": year})

    if not atoms:
        # ODIS-style 23.11.26
        out = []
        for m in re.finditer(r"\b(\d{1,2})\.(\d{1,2})\.(\d{2,4})\b", text):
            dd, mm, yy = int(m.group(1)), int(m.group(2)), int(m.group(3))
            if yy < 100:
                yy += 2000
            try:
                out.append(date(yy, mm, dd))
            except ValueError:
                pass
        return out

    # Fill months/years backwards from the last known, then forwards
    last_mon = None
    last_year = None
    for a in reversed(atoms):
        if a["mon"] is not None:
            last_mon = a["mon"]
        elif last_mon is not None:
            a["mon"] = last_mon
        if a["year"] is not None:
            last_year = a["year"]
        elif last_year is not None:
            a["year"] = last_year
    last_mon = None
    last_year = None
    for a in atoms:
        if a["mon"] is not None:
            last_mon = a["mon"]
        elif last_mon is not None:
            a["mon"] = last_mon
        if a["year"] is not None:
            last_year = a["year"]
        elif last_year is not None:
            a["year"] = last_year
        if a["year"] is None:
            a["year"] = default_year

    dates: list[date] = []
    for a in atoms:
        mon = a["mon"]
        year = a["year"] or default_year
        if mon is None:
            continue
        days = [a["d1"]]
        if a["d2"] is not None:
            if a["d2"] >= a["d1"]:
                days = list(range(a["d1"], a["d2"] + 1))
            else:
                # wrap across month end; handle later if needed (rare in these listings)
                days = [a["d1"], a["d2"]]
        for d in days:
            try:
                dates.append(date(year, mon, d))
            except ValueError:
                pass
    # unique, sorted
    return sorted(set(dates))


def parse_closed_and_hours_exc(text: str) -> tuple[list[date], dict[date, str]]:
    closed: list[date] = []
    hours_exc: dict[date, str] = {}
    if not text:
        return closed, hours_exc
    t = text.replace("–", "-")
    # "geschlossen vom 24. bis 26. Dezember 2026"
    for m in re.finditer(
        r"(?:geschlossen(?:\s+(?:am|vom|an))+|Heiligabend und Silvester geschlossen|"
        r"closed(?:\s+on)?)\s*([^.;|]*)",
        t,
        re.I,
    ):
        chunk = m.group(0)
        if re.search(r"heiligabend und silvester", chunk, re.I):
            closed.extend([date(2026, 12, 24), date(2026, 12, 31)])
            continue
        closed.extend(parse_date_list(m.group(1) or chunk, default_year=2026))
    # "24. Dezember von 11 bis 18 Uhr" special hours
    for m in re.finditer(
        r"(\d{1,2}\.\s*(?:und\s+\d{1,2}\.\s*)?(?:[A-Za-zäöüÄÖÜß]+\s+)?(?:20\d{2})?)"
        r"\s*(?:von\s+)?(\d{1,2}(?::\d{2})?)\s*(?:bis|-)\s*(\d{1,2}(?::\d{2})?)\s*uhr",
        t,
        re.I,
    ):
        ds = parse_date_list(m.group(1), default_year=2026)
        hh = f"{_norm_time(m.group(2))}–{_norm_time(m.group(3))}"
        for d in ds:
            hours_exc[d] = hh
    return closed, hours_exc


def _norm_time(s: str) -> str:
    s = s.strip().replace(".", ":")
    if ":" not in s:
        s = f"{int(s):02d}:00"
    else:
        h, m = s.split(":")[:2]
        s = f"{int(h):02d}:{int(m):02d}"
    return s


DOW_EN = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
DOW_ODIS = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]


def odis_weekdays(m: dict) -> dict[int, str | None]:
    """Map Python weekday (Mon=0) to hours string or None if closed."""
    out = {}
    for i, key in enumerate(DOW_ODIS):
        val = (m.get(key) or "").strip()
        if not val or val == "0":
            out[i] = None
        else:
            # "11:00 - 18:00"
            val = val.replace(" - ", "–").replace("-", "–")
            out[i] = val
    return out


def expand_open_dates(
    start: date | None,
    end: date | None,
    explicit: list[date],
    is_list: bool,
    weekdays: dict[int, str | None] | None,
    closed: list[date],
    hours_exc: dict[date, str],
) -> list[str]:
    closed_set = set(closed)
    dates: list[date] = []
    if is_list and explicit:
        dates = list(explicit)
    elif start and end:
        dates = list(daterange(start, end))
    elif explicit:
        dates = list(explicit)
    elif start:
        dates = [start]

    # Apply weekday pattern when we have a range (not a short explicit list of specific days)
    if weekdays and not is_list:
        open_dows = {i for i, h in weekdays.items() if h}
        if open_dows and len(open_dows) < 7:
            dates = [d for d in dates if d.weekday() in open_dows]

    # hours-exc dates are open even if they would otherwise be excluded
    for d in hours_exc:
        if d not in dates:
            dates.append(d)

    dates = [d for d in dates if d not in closed_set]
    return [d.isoformat() for d in sorted(set(dates))]


def format_date_label(open_iso: list[str], tba: bool, raw: str = "") -> str:
    if tba:
        return "Dates not yet announced (TBA)"
    if not open_iso:
        # fall back to cleaned raw
        return translate_dates_phrase(raw) if raw else "Dates not yet announced (TBA)"
    dates = [date.fromisoformat(x) for x in open_iso]
    if len(dates) == 1:
        return dates[0].strftime("%d %B %Y").lstrip("0")
    # Check if consecutive range
    if dates[-1] == dates[0] + timedelta(days=len(dates) - 1):
        return f"{_fmt_d(dates[0])} to {_fmt_d(dates[-1])}"
    # Weekend pattern or sparse list
    if len(dates) <= 12:
        # group contiguous
        groups = []
        run = [dates[0]]
        for d in dates[1:]:
            if d == run[-1] + timedelta(days=1):
                run.append(d)
            else:
                groups.append(run)
                run = [d]
        groups.append(run)
        bits = []
        for g in groups:
            if len(g) == 1:
                bits.append(_fmt_d(g[0], year=(g[0].year != dates[-1].year or g is groups[-1])))
            else:
                bits.append(f"{_fmt_d(g[0], year=False)}–{_fmt_d(g[-1], year=(g is groups[-1] or g[-1].year != g[0].year))}")
        # Ensure year appears
        label = ", ".join(bits)
        if str(dates[-1].year) not in label:
            label += f" {dates[-1].year}"
        return label
    return f"{_fmt_d(dates[0])} to {_fmt_d(dates[-1])} (selected days — see calendar)"


def _fmt_d(d: date, year: bool = True) -> str:
    if year:
        return d.strftime("%d %b %Y").lstrip("0")
    return d.strftime("%d %b").lstrip("0")


def translate_dates_phrase(text: str) -> str:
    if not text:
        return ""
    if TBA_RE.search(text):
        return "Dates not yet announced (TBA)"
    t = text
    repl = {
        "Januar": "January", "Februar": "February", "März": "March", "April": "April",
        "Mai": "May", "Juni": "June", "Juli": "July", "August": "August",
        "September": "September", "Oktober": "October", "November": "November",
        "Dezember": "December",
        " bis ": " to ", " und ": " and ", " sowie ": " and ",
        "An allen Adventswochenenden": "All Advent weekends",
        "an allen Adventswochenenden": "all Advent weekends",
    }
    for a, b in repl.items():
        t = t.replace(a, b)
    t = re.sub(r"(\d+)\.\s+", r"\1 ", t)
    return t.strip()


def translate_hours(text: str) -> str:
    if not text:
        return "Opening hours not yet announced (TBA)"
    if TBA_RE.search(text):
        return "Opening hours not yet announced (TBA)"
    t = text
    pairs = [
        ("Montag bis Freitag", "Mon–Fri"),
        ("Montag bis Sonntag", "Mon–Sun"),
        ("Montag bis Donnerstag", "Mon–Thu"),
        ("Dienstag bis Freitag", "Tue–Fri"),
        ("Dienstag bis Sonntag", "Tue–Sun"),
        ("Mittwoch bis Freitag", "Wed–Fri"),
        ("Mittwoch bis Sonntag", "Wed–Sun"),
        ("Donnerstag bis Sonntag", "Thu–Sun"),
        ("Freitag und Samstag", "Fri–Sat"),
        ("Freitag bis Sonntag", "Fri–Sun"),
        ("Samstag und Sonntag", "Sat–Sun"),
        ("Samstag bis Sonntag", "Sat–Sun"),
        ("Sonntag bis Donnerstag", "Sun–Thu"),
        ("Sonntag bis Mittwoch", "Sun–Wed"),
        ("Montag", "Mon"), ("Dienstag", "Tue"), ("Mittwoch", "Wed"),
        ("Donnerstag", "Thu"), ("Freitag", "Fri"), ("Samstag", "Sat"), ("Sonntag", "Sun"),
        ("täglich", "daily"), "Täglich",
        ("von ", ""),
        (" bis ", "–"),
        (" Uhr", ""),
        ("uhr", ""),
        ("geschlossen vom", "closed"),
        ("geschlossen von", "closed"),
        ("geschlossen am", "closed"),
        ("geschlossen an", "closed"),
        ("Heiligabend", "Christmas Eve"),
        ("Silvester", "New Year's Eve"),
        ("und", "and"),
        ("sowie", "and"),
        ("jeweils", ""),
        ("an ", ""),
    ]
    # handle Täglich separately after list? I mixed a tuple. Fix:
    t = t.replace("Täglich", "daily").replace("täglich", "daily")
    for item in pairs:
        if isinstance(item, tuple):
            t = t.replace(item[0], item[1])
    t = re.sub(r"\s+", " ", t).strip()
    t = t.replace(" ,", ",").replace(" ;", ";")
    # "11 bis 22" already became "11–22" if " bis " replaced; also "11-22"
    t = re.sub(r"\b(\d{1,2})(?::(\d{2}))?–(\d{1,2})(?::(\d{2}))?\b",
               lambda m: f"{int(m.group(1)):02d}:{m.group(2) or '00'}–{int(m.group(3)):02d}:{m.group(4) or '00'}",
               t)
    return t.strip(" ,;|")


def translate_costs(text: str) -> tuple[str, bool, bool, bool]:
    """Returns (label, is_free, is_paid, is_tba)."""
    if not text or TBA_RE.search(text):
        return "Admission not yet announced (TBA)", False, False, True
    raw = text.strip()
    n = norm_txt(raw)
    # always free
    if n in {"kostenlos", "eintritt frei", "frei", "free", "free admission", "kein eintritt"} or (
        re.search(r"^(eintritt\s+)?(frei|kostenlos)\b", n) and "euro" not in n and "€" not in raw
    ):
        return "Free", True, False, False
    # Parkeintritt only
    if "parkeintritt" in n or "park admission" in n or "nur parkeintritt" in n:
        label = raw
        label = label.replace("Nur Parkeintritt", "Park admission only")
        label = label.replace("Parkeintritt", "park admission")
        label = re.sub(r"(\d+[.,]?\d*)\s*Euro", r"€\1", label)
        label = label.replace("ermäßigt", "reduced")
        label = label.replace("Kinder bis einschließlich", "children up to")
        label = label.replace("Kinder bis", "children up to")
        label = label.replace("Jahre Eintritt frei", "years free")
        label = label.replace("Eintritt frei", "free")
        return label.strip(), False, True, False

    label = raw
    label = re.sub(r"(\d+[.,]?\d*)\s*Euro", r"€\1", label)
    label = label.replace("Euro", "€")
    label = label.replace("kostenlos", "free")
    label = label.replace("Eintritt frei", "free admission")
    label = label.replace("frei für", "free for")
    label = label.replace("frei von", "free")
    label = label.replace("Kinder unter", "children under")
    label = label.replace("Kinder bis einschließlich", "children up to")
    label = label.replace("Kinder bis", "children up to")
    label = label.replace("Jahren", "years")
    label = label.replace("Jahre", "years")
    label = label.replace("ermäßigt", "reduced")
    label = label.replace("Montag bis Freitag", "Mon–Fri")
    label = label.replace("zwischen", "")
    label = label.replace(" und ", " and ")
    label = label.replace(" sowie ", " and ")
    label = label.replace("ausgenommen", "except")
    label = label.replace("Dezember", "December")
    label = label.replace("November", "November")
    label = label.replace("Januar", "January")
    label = label.replace("je nach Uhrzeit und Wochentag", "depending on time and weekday")
    label = label.replace("Zwischen", "")
    label = label.replace("davon geht", "of which")
    label = label.replace("an einen Tierschutzverein", "goes to an animal-welfare group")
    label = re.sub(r"\s+", " ", label).strip(" ,;")
    # "2 Euro, frei von Montag..." style already handled
    is_free = bool(re.search(r"^free\b", label, re.I)) and not re.search(r"€\d", label)
    is_paid = (not is_free) and bool(re.search(r"€\s*\d|\d+\s*€", label))
    if re.search(r"\bfree\b", label, re.I) and not is_paid:
        is_free = True
    return label, is_free, is_paid, False



def polish_hours(text: str) -> str:
    if not text:
        return "Opening hours not yet announced (TBA)"
    t = text
    # typo leftover from prior season in a few official listings
    t = re.sub(r"\b(24)\.(?:-|–)?(26)\.12\.24\b", r"\1–\2 December 2026", t)
    t = t.replace("14-22Uhr", "14:00–22:00")
    t = t.replace("14-22 Uhr", "14:00–22:00")
    phrases = [
        ("Montag bis Samstag", "Mon–Sat"),
        ("Montag bis Freitag", "Mon–Fri"),
        ("Montag bis Sonntag", "Mon–Sun"),
        ("Montag bis Donnerstag", "Mon–Thu"),
        ("Dienstag bis Donnerstag", "Tue–Thu"),
        ("Dienstag bis Freitag", "Tue–Fri"),
        ("Dienstag bis Sonntag", "Tue–Sun"),
        ("Mittwoch bis Freitag", "Wed–Fri"),
        ("Mittwoch bis Sonntag", "Wed–Sun"),
        ("Donnerstag bis Sonntag", "Thu–Sun"),
        ("Freitag bis Sonntag", "Fri–Sun"),
        ("Freitag und Samstag", "Fri–Sat"),
        ("Samstag und Sonntag", "Sat–Sun"),
        ("Samstag bis Sonntag", "Sat–Sun"),
        ("Sonntag bis Donnerstag", "Sun–Thu"),
        ("Sonntag bis Mittwoch", "Sun–Wed"),
        ("Heiligabend und Silvester", "Christmas Eve and New Year's Eve"),
        ("Heiligabend und Sylvester", "Christmas Eve and New Year's Eve"),
        ("Heiligabend", "Christmas Eve"),
        ("Silvester", "New Year's Eve"),
        ("Sylvester", "New Year's Eve"),
        ("Feiertage", "public holidays"),
        ("Totensonntag", "Sunday of the Dead"),
        ("Volkstrauertag", "National Day of Mourning"),
        ("geschlossen", "closed"),
        ("Täglich", "daily"),
        ("täglich", "daily"),
        ("Mittwochs", "Wed"), ("Donnerstags", "Thu"), ("Freitags", "Fri"),
        ("Samstags", "Sat"), ("Sonntags", "Sun"), ("Montags", "Mon"),
        ("Dienstags", "Tue"),
        ("Mittwoch", "Wed"), ("Donnerstag", "Thu"), ("Freitag", "Fri"),
        ("Samstag", "Sat"), ("Sonntag", "Sun"), ("Montag", "Mon"),
        ("Dienstag", "Tue"),
        ("Mo.-Sa.", "Mon–Sat"), ("Mo–Sa", "Mon–Sat"), ("Mo.-Sa", "Mon–Sat"),
        ("So.", "Sun"), ("Mo.", "Mon"), ("Di.", "Tue"), ("Mi.", "Wed"),
        ("Do.", "Thu"), ("Fr.", "Fri"), ("Sa.", "Sat"),
        ("Suns", "Sun"), ("Januar", "January"), ("Februar", "February"),
        ("März", "March"), ("April", "April"), ("Mai", "May"),
        ("Juni", "June"), ("Juli", "July"), ("August", "August"),
        ("September", "September"), ("Oktober", "October"),
        ("November", "November"), ("Dezember", "December"),
        ("und", "and"), ("sowie", "and"), (" bzw. ", " / "),
        (" je nach Uhrzeit and Wochentag", " depending on time and weekday"),
        ("je nach Uhrzeit und Wochentag", "depending on time and weekday"),
    ]
    for a, b in phrases:
        t = t.replace(a, b)
    # "3 January 2027 bis 20 Uhr" = until 20:00 (not a 2027–20 range)
    t = re.sub(
        r"\bbis\s+(\d{1,2})(?::(\d{2}))?\s*(?:Uhr|uhr)?\b",
        lambda m: f"until {int(m.group(1)):02d}:{m.group(2) or '00'}",
        t,
    )
    t = re.sub(r"\bvon\s+", "", t)
    t = t.replace(" bis ", "–").replace(" - ", "–")
    t = re.sub(r"\bUhr\b", "", t, flags=re.I)
    # 11-22 or 11–22 -> 11:00–22:00, avoid swallowing years (20xx)
    def timesub(m):
        a, b, c, d = m.group(1), m.group(2), m.group(3), m.group(4)
        if len(a) == 4:  # year
            return m.group(0)
        return f"{int(a):02d}:{b or '00'}–{int(c):02d}:{d or '00'}"
    t = re.sub(r"\b(\d{1,2})(?::(\d{2}))?\s*[–-]\s*(\d{1,2})(?::(\d{2}))?\b", timesub, t)
    t = re.sub(r"(\d{1,2})\.\s+(January|February|March|April|May|June|July|August|September|October|November|December)",
               r"\1 \2", t)
    t = re.sub(r"\s*\|\s*", "; ", t)
    t = re.sub(r"\s+,", ",", t)
    t = re.sub(r"\s+", " ", t).strip(" ,;|")
    t = t.replace("12: 00:00", "12:00").replace("00:00–", "00–")
    t = re.sub(r"(\d{2}): 00:00–", r"\1:00–", t)
    return t


def polish_costs(text: str) -> str:
    if not text:
        return "Admission not yet announced (TBA)"
    t = text
    phrases = [
        ("Montag bis Freitag", "Mon–Fri"),
        ("Dienstag bis Freitag", "Tue–Fri"),
        ("Freitag bis Sonntag", "Fri–Sun"),
        ("Samstag und Sonntag", "Sat–Sun"),
        ("Samstag and Sonntag", "Sat–Sun"),
        ("Mittwoch and Donnerstag", "Wed–Thu"),
        ("Mittwoch und Donnerstag", "Wed–Thu"),
        ("Montag", "Mon"), ("Dienstag", "Tue"), ("Mittwoch", "Wed"),
        ("Donnerstag", "Thu"), ("Freitag", "Fri"), ("Samstag", "Sat"), ("Sonntag", "Sun"),
        ("Montags", "Mon"),
        ("für children", "for children"),
        ("free für children", "free for children"),
        ("frei für", "free for"),
        ("frei von", "free"),
        (" frei", " free"),
        ("fünf years", "five years"),
        (" bis ", "–"),
        (" and ", " and "),
        ("je nach Uhrzeit and Wochentag", "depending on time and weekday"),
        ("je nach Uhrzeit und Wochentag", "depending on time and weekday"),
        ("Uhr", ""),
        ("Decemberember", "December"),
    ]
    for a, b in phrases:
        t = t.replace(a, b)
    t = re.sub(r"€(\d+),(\d{2})", r"€\1.\2", t)
    t = re.sub(r"(\d+),(\d{2})\s*€", r"€\1.\2", t)
    # "free Mon–Fri 11 and 14" or "11–14" missing :00
    t = re.sub(r"free Mon–Fri (\d{1,2}) and (\d{1,2})",
               lambda m: f"free Mon–Fri {int(m.group(1)):02d}:00–{int(m.group(2)):02d}:00", t)
    t = re.sub(r"except (\d{1,2})\.?–\s*(\d{1,2})\.? and (\d{1,2})\.?\s*(December|January|November)?",
               lambda m: f"except {m.group(1)}–{m.group(2)} and {m.group(3)} {m.group(4) or 'December'}".strip(),
               t)
    t = re.sub(r"\s+", " ", t).strip(" ,;")
    t = t.replace("30 and €67", "€30–€67")
    t = t.replace("6–€10", "€6–€10").replace("6 bis €10", "€6–€10")
    if t.startswith("30 and") or t.startswith("and €"):
        t = t.replace("30 and €67", "€30–€67")
    if t.startswith("and €"):
        t = "€" + t[5:]
    return t


NAME_ALIASES = {
    "://glühweingarten": "Glühweingarten at about blank",
}


def summarize_en(en_text: str, de_text: str, name: str, odis_en: str) -> str:
    """Build a concise 2-3 sentence English description."""
    # Prefer a clean English source
    src = ""
    for cand in (en_text, odis_en):
        if cand and len(cand) > 60 and not is_promo(cand) and not TBA_RE.search(cand):
            src = cand
            break
    if src:
        sents = split_sentences(src)
        # drop cobblestone/accessibility preamble if first sentence is only that
        cleaned = []
        for s in sents:
            n = norm_txt(s)
            if n.startswith("partly cobbled") or n.startswith("cobbled streets") or n.startswith("kopfstein"):
                continue
            cleaned.append(s.strip())
        sents = cleaned or sents
        out = " ".join(sents[:3]).strip()
        if len(out) > 80:
            return out
    # Fallback: short English blurb from German first sentences (light translation of common patterns)
    if de_text and not is_promo(de_text):
        # Use a compact original English summary based on the German, not a raw dump
        return summarize_from_german(de_text, name)
    if name:
        return f"{name} is a 2026 Berlin Christmas market. Check the Berlin.de listing for the latest details."
    return "A 2026 Berlin Christmas market. Check the Berlin.de listing for the latest details."


def split_sentences(text: str) -> list[str]:
    text = re.sub(r"\s+", " ", text).strip()
    parts = re.split(r"(?<=[.!?])\s+(?=[A-ZÄÖÜ])", text)
    return [p.strip() for p in parts if p.strip()]


def summarize_from_german(de: str, name: str) -> str:
    """Write a short English description from German source text without dumping it verbatim."""
    n = norm_txt(de)
    bits = []
    # setting
    if "gendarmenmarkt" in n:
        bits.append(f"{name} is set on Berlin’s historic Gendarmenmarkt square.")
    elif "schloss charlottenburg" in n:
        bits.append(f"{name} is held in the illuminated grounds of Charlottenburg Palace.")
    elif "rotes rathaus" in n or "neptunbrunnen" in n:
        bits.append(f"{name} fills the square between the Red City Hall and the Neptune Fountain.")
    elif "kulturbrauerei" in n:
        bits.append(f"{name} occupies the brick courtyards of the Kulturbrauerei in Prenzlauer Berg.")
    elif "domane dahlem" in n or "domäne dahlem" in n:
        bits.append(f"{name} takes place on the rural grounds of the Domäne Dahlem organic estate.")
    elif "britzer garten" in n:
        bits.append(f"{name} is a new waterfront market at the Britzer Garten model-boat harbour.")
    else:
        bits.append(f"{name} is a 2026 Berlin Christmas market.")

    extras = []
    if any(w in n for w in ["kunsthandwerk", "handgefertigt", "handwerk"]):
        extras.append("handmade arts and crafts")
    if any(w in n for w in ["eisbahn", "eislaufen", "schlittschuh", "eisstock"]):
        extras.append("ice skating or curling")
    if any(w in n for w in ["riesenrad", "fahrgeschaeft", "fahrgeschäft", "karussell", "rummel"]):
        extras.append("rides and fairground attractions")
    if any(w in n for w in ["mittelalter", "historisch", "ritter"]):
        extras.append("a historic or medieval setting")
    if any(w in n for w in ["familie", "kinder", "weihnachtsmann"]):
        extras.append("family-friendly entertainment")
    if any(w in n for w in ["nachhaltig", "bio", "oeko", "öko", "vegan", "fairer"]):
        extras.append("a sustainable or eco-minded offer")
    if any(w in n for w in ["livemusik", "live-musik", "buehne", "bühne", "konzert"]):
        extras.append("live music or shows")
    if extras:
        bits.append("It features " + ", ".join(extras[:3]) + ".")
    else:
        # second sentence from a trimmed translation-like clause
        sents = split_sentences(de)
        if sents:
            # keep German out of the popup if possible; add a generic second line
            bits.append("Stalls offer seasonal food, gifts and a festive atmosphere typical of Berlin’s Advent season.")
    return " ".join(bits[:3])


# ---------- feature tagging ----------
FEATURE_RULES = [
    ("Ice Skating / Curling", [
        r"eisbahn", r"eislaufen", r"schlittschuh", r"eisstock", r"ice skating", r"ice rink", r"curling",
        r"ice stock", r"eislauf",
    ]),
    ("Rides & Ferris Wheel", [
        r"riesenrad", r"fahrgeschaeft", r"fahrgeschäft", r"karussell", r"kettenkarussell",
        r"autoscooter", r"rummel", r"ferris", r"fairground", r"funfair", r"rides",
    ]),
    ("Arts & Crafts", [
        r"kunsthandwerk", r"handgefertigt", r"handwerkskunst", r"handmade", r"arts and crafts",
        r"manufaktur", r"unikate", r"handicraft", r"craftspeople", r"craftspeople", r"kunsthandwerker",
    ]),
    ("Historic / Medieval", [
        r"mittelalter", r"medieval", r"historischer weihnacht", r"historische weihnacht",
        r"ritterburg", r"historic market", r"historisch",
    ]),
    ("Family & Kids", [
        r"familien", r"familie mit kind", r"kinderprogramm", r"weihnachtsmann", r"kinderworkshop",
        r"family-friendly", r"families with children", r"for kids", r"kinderschminken",
        r"kettenkarussell", r"spielplatz", r"kinderbauernhof",
    ]),
    ("Nordic / International", [
        r"lucia", r"finnisch", r"finnish", r"schwedisch", r"swedish", r"daenisch", r"dänisch",
        r"danish", r"norwegisch", r"norwegian", r"julebasar", r"japanisch", r"japanese",
        r"englisch", r"british", r"sinterklaas", r"international",
    ]),
    ("Sustainable / Eco / Vegan", [
        r"nachhaltig", r"sustainable", r"umwelt", r"\boeko", r"\böko", r"\bbio\b", r"vegan",
        r"fairer weihnacht", r"fair trade", r"abfallvermeidung", r"oekomarkt", r"ökomarkt",
    ]),
    ("Indoor", [
        r"\bindoor\b", r"in der halle", r"im rathaus", r"markthalle", r"im alpinia",
        r"im lichthof", r"in der jva", r"im flughafen", r"hangar", r"atelier gardens",
    ]),
    ("Live Music / Shows", [
        r"livemusik", r"live-musik", r"live music", r"buehnenprogramm", r"bühnenprogramm",
        r"konzert", r"blaeser", r"bläser", r"chor\b", r"unterhaltungsprogramm", r"animation",
        r"eisbahnshow", r"street artists", r"puppeteer",
    ]),
    ("Dog-Friendly", [
        r"hundeweihnacht", r"hundeauslauf", r"hundemarkt", r"dog christmas", r"dog-friendly",
        r"mit hund", r"hunde willkommen",
    ]),
    ("Design / Alternative", [
        r"holy shit", r"weihnachtsrodeo", r"designermarkt", r"design market", r"designer christmas",
        r"kinky", r"goerzwerk", r"schaurig",
    ]),
    ("Culinary", [
        r"kulinarisch", r"all inclusive", r"wein-nachtsmarkt", r"weinnacht", r"wine market",
        r"culinary",
    ]),
    ("LGBTQIA+", [
        r"lgbtq", r"lgbtiq", r"christmas avenue", r"winterdays", r"queer",
    ]),
    ("Flea Market / Vintage", [
        r"flohmarkt", r"flea market", r"flowmarkt", r"vintage",
    ]),
]


def unique_and_tags(text: str, flags: dict, costs_free: bool, costs_paid: bool,
                    open_iso: list[str], hours_str: str, name: str) -> tuple[list[str], list[str]]:
    blob = " ".join([name or "", text or "", hours_str or ""]).lower()
    blob_n = norm_txt(blob)
    tags = []

    if costs_free and not costs_paid:
        tags.append("Free Entry")
    elif costs_paid:
        tags.append("Paid Entry")

    if flags.get("international"):
        if "Nordic / International" not in tags:
            pass  # still require textual or flag
    for tag, pats in FEATURE_RULES:
        if any(re.search(p, blob_n) or re.search(p, blob) for p in pats):
            tags.append(tag)
    if flags.get("international") and "Nordic / International" not in tags:
        tags.append("Nordic / International")
    if flags.get("barrierefrei"):
        tags.append("Accessible")
    if flags.get("action") and "Rides & Ferris Wheel" not in tags:
        # ODIS "action" = attractions/rides/entertainment — use a broader tag only if not already tagged
        # Don't auto-add rides; action can mean entertainment. Skip unless text supports it.
        pass

    # Open late: any hours ending after 19:00
    if re.search(r"(?:–|-|bis\s*)(?:19:[3-9]|2[0-3]:)", hours_str or "") or re.search(
        r"\b(?:20|21|22|23):\d{2}\b", hours_str or ""
    ):
        tags.append("Open Late")
    # Open past Dec 26
    if any(d > "2026-12-26" for d in open_iso):
        tags.append("Open Past Dec 26")

    # de-dupe preserving order
    seen = set()
    tags_out = []
    for t in tags:
        if t not in seen:
            seen.add(t)
            tags_out.append(t)

    uniques = build_unique_features(name, text, tags_out, flags, costs_free, hours_str)
    return tags_out, uniques


def build_unique_features(name, text, tags, flags, costs_free, hours_str) -> list[str]:
    feats = []
    n = norm_txt(" ".join([name or "", text or ""]))
    t = text or ""

    def add(s):
        if s and s not in feats:
            feats.append(s)

    if "gendarmenmarkt" in n:
        add("Historic Gendarmenmarkt square setting")
        add("Craft demonstrations in a large tent")
        add("Heated, covered dining area")
        add("Part of admission supports social projects")
    if "neptunbrunnen" in n or ("rotes rathaus" in n and "eisbahn" in n):
        add("Ice rink around the Neptune Fountain")
        add("19th-century Berlin façades and street theatre")
    if "charlottenburg" in n and "schloss" in n:
        add("Palace courtyard with festive illuminations")
    if "kulturbrauerei" in n or "lucia" in n:
        add("Nordic Lucia market in brick courtyards")
        add("Santa visits and kids’ workshops")
    if "hundeweihnacht" in n or "hundeauslauf" in n:
        add("Held in a Grunewald dog-walking area")
        add("Pet-themed stalls and decorations")
    if "all inclusive" in n or "spreespeicher" in n:
        add("All-inclusive food and drinks")
        add("Waterfront site near Oberbaumbrücke")
    if "britzer garten" in n or "winter wonderland" in n:
        add("First edition, lakeside at Britzer Garten")
        add("Live music and a small entertainment programme")
    if "krampus" in n or "goerzwerk" in n or "schaurig" in n:
        add("Krampus walk in the historic Goerzwerk")
        add("Family entertainment alongside the spooky theme")
    if "borsigturm" in n or "weihnachtsrummel" in n or "nordberliner" in n:
        add("Christmas fairground with rides at Borsigturm")
    if "domane dahlem" in n or "domäne" in n:
        add("Organic farm setting with animals and fields")
        add("Brass music in the afternoon")
    if "kadewe" in n:
        add("Stalls outside the KaDeWe department store")
    if "spandau" in n and "altstadt" in n:
        add("Old-town streets of Spandau")
    if "lohmuehleninsel" in n or "lohmühleninsel" in n:
        add("New waterfront market at the Flutgraben")
    if "holy shit" in n:
        add("Independent design and illustration market")
    if "kinky" in n:
        add("Alternative / queer nightlife Christmas market")
    if "christmas avenue" in n or "lgbtq" in n or "winterdays" in n:
        add("LGBTQIA+ winter days and Christmas Avenue")
    if "jva tegel" in n or "tegel prison" in n:
        add("Advent bazaar inside Tegel Prison")
    if "tierheim" in n or "animal shelter" in n:
        add("Supports the Berlin animal shelter")
    if re.search(r"\braw\b|raw-gelande|raw gelande|mittelalter", n):
        add("Medieval traders, artisans and camp atmosphere")
    if "potsdamer platz" in n:
        add("Winter world with a large ice rink")
    if "alexanderplatz" in n:
        add("Big central market at Alexanderplatz")
    if "humboldt" in n:
        add("Market around the Humboldt Forum / Schlossplatz")
    if "markusplatz" in n:
        add("New 2026 neighbourhood market with a sustainability focus")

    # generic from tags if we still have few
    tag_labels = {
        "Ice Skating / Curling": "Ice skating or curling",
        "Rides & Ferris Wheel": "Rides and fairground attractions",
        "Arts & Crafts": "Handmade arts and crafts",
        "Historic / Medieval": "Historic or medieval theme",
        "Family & Kids": "Family and children’s programme",
        "Nordic / International": "Nordic or international stalls",
        "Sustainable / Eco / Vegan": "Sustainable, eco or vegan focus",
        "Indoor": "Indoor or covered setting",
        "Live Music / Shows": "Live music or entertainment",
        "Dog-Friendly": "Dog-friendly",
        "Design / Alternative": "Design and alternative makers",
        "Culinary": "Strong food-and-drink focus",
        "LGBTQIA+": "LGBTQIA+ programme",
        "Flea Market / Vintage": "Flea-market and vintage stalls",
        "Open Late": "Open after 19:00",
        "Open Past Dec 26": "Stays open after 26 December",
        "Free Entry": "Free admission",
        "Paid Entry": "Paid admission",
        "Accessible": "Wheelchair accessible",
    }
    for t in tags:
        if t in tag_labels:
            add(tag_labels[t])
    if flags.get("short_distance") and flags.get("train"):
        add(f"Short walk from {flags['train']}")

    return feats[:8]


def listing_neighborhoods() -> dict[str, list[str]]:
    mid_nb = defaultdict(list)
    if not LISTINGS.exists():
        return mid_nb
    for p in LISTINGS.glob("*.html"):
        slug = p.stem
        nb = SLUG_TO_NEIGHBORHOOD.get(slug)
        if not nb:
            continue
        html = p.read_text(errors="replace")
        for mid in set(re.findall(r"/(?:weihnachtsmarkt|en/christmas-markets)/(\d+)-", html)):
            if nb not in mid_nb[mid]:
                mid_nb[mid].append(nb)
    return mid_nb


def parse_de_page(mid: str, catalog: dict) -> dict:
    path = PAGES / f"{mid}.html"
    soup = BeautifulSoup(path.read_text(errors="replace"), "lxml")
    d = dl_map(soup)
    h1 = " ".join((soup.h1.get_text(" ", strip=True) if soup.h1 else "").split())
    name_de = (
        d.get("Weihnachtsmarkt")
        or d.get("Weihnachts-Rummel")
        or d.get("Event")
        or d.get("Location")
        or h1
    )
    name_de = re.sub(r"\s*2026\s*$", "", name_de).strip()
    dates_raw = d.get("Termine") or d.get("Termin") or d.get("Datum") or ""
    hours_raw = d.get("Öffnungszeiten") or ""
    costs_raw = d.get("Eintritt") or d.get("Eintrittspreis") or d.get("Preis") or ""
    address = d.get("Adresse") or ""
    lat, lon, csrc = parse_coords(soup)
    desc_de = extract_description(soup)
    source = catalog.get(mid, {}).get("de") or f"https://www.berlin.de/weihnachtsmarkt/{mid}"
    en_url = catalog.get(mid, {}).get("en")
    return {
        "mid": mid,
        "name_de": name_de,
        "h1": h1,
        "dates_raw": dates_raw,
        "hours_raw": hours_raw,
        "costs_raw": costs_raw,
        "address": address,
        "lat": lat,
        "lon": lon,
        "coord_source": csrc,
        "desc_de": desc_de,
        "source_url": source,
        "source_url_en": en_url,
    }


def parse_en_page(mid: str) -> dict:
    path = EN_PAGES / f"{mid}.html"
    if not path.exists():
        return {}
    soup = BeautifulSoup(path.read_text(errors="replace"), "lxml")
    d = dl_map(soup)
    h1 = " ".join((soup.h1.get_text(" ", strip=True) if soup.h1 else "").split())
    name_en = d.get("Christmas Market") or d.get("Event") or h1
    name_en = re.sub(r"\s*2026\s*$", "", name_en).strip()
    dates_raw = d.get("Dates") or d.get("Date") or ""
    hours_raw = d.get("Opening Hours") or ""
    costs_raw = d.get("Admission Fee") or d.get("Admission") or ""
    address = d.get("Address") or ""
    desc = extract_description(soup)
    # English pages often have weaker hours ("Not yet known") — ignore TBA if DE has data
    return {
        "name_en": name_en,
        "dates_raw_en": dates_raw,
        "hours_raw_en": hours_raw,
        "costs_raw_en": costs_raw,
        "address_en": address,
        "desc_en": desc,
    }


def haversine_m(lat1, lon1, lat2, lon2) -> float:
    from math import radians, sin, cos, sqrt, atan2
    R = 6371000.0
    p1, p2 = radians(lat1), radians(lat2)
    dp = radians(lat2 - lat1)
    dl = radians(lon2 - lon1)
    a = sin(dp / 2) ** 2 + cos(p1) * cos(p2) * sin(dl / 2) ** 2
    return 2 * R * atan2(sqrt(a), sqrt(1 - a))


def match_odis(de: dict, odis_list: list[dict], used: set) -> dict | None:
    best = None
    best_score = 0.0
    de_key = name_key(de["name_de"] or de["h1"])
    de_addr = norm_txt(de.get("address") or "")
    for i, o in enumerate(odis_list):
        if i in used:
            continue
        score = 0.0
        o_key = name_key(o.get("name") or o.get("shortname") or "")
        if de_key and o_key:
            if de_key == o_key:
                score += 0.85
            else:
                score += 0.72 * SequenceMatcher(None, de_key, o_key).ratio()
            # token overlap
            dt, ot = set(de_key.split()), set(o_key.split())
            if dt and ot:
                overlap = len(dt & ot) / len(dt | ot)
                score = max(score, 0.5 + 0.5 * overlap)
        # coords
        if de["lat"] and o.get("lat") and o.get("lng"):
            try:
                dist = haversine_m(de["lat"], de["lon"], float(o["lat"]), float(o["lng"]))
                if dist < 80:
                    score += 0.35
                elif dist < 180:
                    score += 0.2
                elif dist > 2500:
                    score -= 0.25
            except (TypeError, ValueError):
                pass
        o_addr = norm_txt(" ".join([o.get("strasse") or "", o.get("plz_ort") or ""]))
        if de_addr and o_addr:
            if SequenceMatcher(None, de_addr, o_addr).ratio() > 0.7:
                score += 0.15
        if score > best_score:
            best_score = score
            best = (i, o, score)
    if best and best_score >= 0.62:
        return best
    return None


def parse_odis_exceptions(o: dict) -> tuple[list[date], dict[date, str]]:
    closed = []
    hours_exc: dict[date, str] = {}
    ce = o.get("closed-exc") or ""
    if ce and str(ce).strip() not in ("0", "None"):
        for part in str(ce).split(","):
            d = parse_odis_date(part.strip())
            if d:
                closed.append(d)
    he = o.get("hours-exc") or ""
    if he and str(he).strip() not in ("0", "None"):
        # "03.01.27= 12:00 - 20:00, 25.12.26= 12:00 - 22:00"
        for part in str(he).split(","):
            if "=" in part:
                ds, hs = part.split("=", 1)
                d = parse_odis_date(ds.strip())
                if d:
                    hours_exc[d] = hs.strip().replace(" - ", "–")
    return closed, hours_exc


def geocode(query: str) -> tuple[float, float] | None:
    params = {
        "q": query,
        "format": "jsonv2",
        "limit": 3,
        "addressdetails": 1,
        "countrycodes": "de",
        "viewbox": "13.08,52.68,13.77,52.33",
        "bounded": 1,
    }
    url = "https://nominatim.openstreetmap.org/search?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": NOMINATIM_UA, "Accept": "application/json"})
    time.sleep(1.05)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode())
    except Exception as e:
        print(f"  nominatim error for {query!r}: {e}")
        return None
    for hit in data:
        try:
            lat, lon = float(hit["lat"]), float(hit["lon"])
        except (KeyError, TypeError, ValueError):
            continue
        if in_berlin(lat, lon):
            # prefer berlin city, not Brandenburg fringe already bounded
            return lat, lon
    return None


def maps_url(lat, lon, address=""):
    if lat is not None and lon is not None:
        dest = f"{lat},{lon}"
    elif address:
        dest = urllib.parse.quote(address)
    else:
        return ""
    return f"https://www.google.com/maps/dir/?api=1&destination={dest}"


def build_record(de: dict, en: dict, odis: dict | None, neighborhood: str | None) -> dict:
    name_de = de["name_de"]
    name_en = (en.get("name_en") or "").strip()
    if not name_en or TBA_RE.search(name_en) or name_en.lower() in {"christmas market"}:
        name_en = ""
    display = name_en or name_de

    # Dates: prefer Berlin.de if concrete; else ODIS
    de_dates, de_is_list, de_closed, de_note = parse_german_dates(de.get("dates_raw") or "")
    closed, hours_exc = parse_closed_and_hours_exc(de.get("hours_raw") or "")
    closed.extend(de_closed)

    weekdays = None
    o_start = o_end = None
    if odis:
        o_closed, o_hexc = parse_odis_exceptions(odis)
        # If Berlin.de didn't list closures, use ODIS
        if not closed:
            closed.extend(o_closed)
        else:
            # union
            closed.extend(o_closed)
        hours_exc = {**o_hexc, **hours_exc}  # DE special hours win
        o_start = parse_odis_date(odis.get("von"))
        o_end = parse_odis_date(odis.get("bis"))
        weekdays = odis_weekdays(odis)

    tba = de_note == "tba" and not (o_start and o_end)
    start = end = None
    explicit: list[date] = []
    is_list = False
    if de_note != "tba" and de_dates:
        if de_is_list:
            explicit = de_dates
            is_list = True
            start, end = de_dates[0], de_dates[-1]
        else:
            start, end = de_dates[0], de_dates[-1] if len(de_dates) > 1 else de_dates[0]
    elif o_start:
        start, end = o_start, o_end or o_start
        tba = False

    open_iso = [] if tba else expand_open_dates(start, end, explicit, is_list, weekdays, closed, hours_exc)

    # Hours string
    hours = ""
    if de.get("hours_raw") and not TBA_RE.search(de["hours_raw"]):
        hours = translate_hours(de["hours_raw"])
    elif odis and (odis.get("oeffnungszeiten") or "").strip():
        hours = translate_hours(odis["oeffnungszeiten"])
    elif en.get("hours_raw_en") and not TBA_RE.search(en.get("hours_raw_en") or ""):
        hours = en["hours_raw_en"]
    else:
        hours = "Opening hours not yet announced (TBA)"

    costs_src = ""
    if de.get("costs_raw") and not TBA_RE.search(de["costs_raw"]):
        costs_src = de["costs_raw"]
    elif en.get("costs_raw_en") and not TBA_RE.search(en.get("costs_raw_en") or ""):
        costs_src = en["costs_raw_en"]
    costs_label, is_free, is_paid, costs_tba = translate_costs(costs_src)
    if costs_tba and odis and str(odis.get("immer-kostenlos")) == "1":
        costs_label, is_free, is_paid, costs_tba = "Free", True, False, False
    elif not is_free and not is_paid and not costs_tba and odis and str(odis.get("immer-kostenlos")) == "1":
        is_free = True
        if costs_label and costs_label != "Free":
            pass
        else:
            costs_label = "Free"

    # Address
    address = de.get("address") or en.get("address_en") or ""
    if not address and odis:
        street = (odis.get("strasse") or "").strip()
        plz = (odis.get("plz_ort") or "").strip()
        address = ", ".join(x for x in (street, plz) if x)

    # Coords
    lat, lon, csrc = de.get("lat"), de.get("lon"), de.get("coord_source")
    if (lat is None or lon is None) and odis and odis.get("lat") and odis.get("lng"):
        try:
            olat, olon = float(odis["lat"]), float(odis["lng"])
            if in_berlin(olat, olon):
                lat, lon, csrc = olat, olon, "odis"
        except (TypeError, ValueError):
            pass

    # District
    district = None
    nb = neighborhood
    if odis and odis.get("bezirk") and odis["bezirk"] != "Brandenburg":
        district = odis["bezirk"]
        if odis["bezirk"] in ("Wedding",):
            district = "Mitte"
            nb = nb or "Wedding"
    if not district and nb:
        district = NEIGHBORHOOD_TO_BEZIRK.get(nb, nb)

    flags = {}
    if odis:
        flags = {
            "international": str(odis.get("international")) == "1",
            "barrierefrei": str(odis.get("barrierefrei")) == "1",
            "action": str(odis.get("action")) == "1",
            "short_distance": str(odis.get("short_distance")) == "1",
            "train": odis.get("train") or "",
            "website": odis.get("w3") or "",
        }

    desc_blob = " ".join([
        en.get("desc_en") or "",
        (odis or {}).get("bemerkungen_en") or "",
        de.get("desc_de") or "",
        (odis or {}).get("bemerkungen") or "",
        name_de, display, hours, costs_label,
    ])
    description = summarize_en(
        en.get("desc_en") or "",
        de.get("desc_de") or "",
        display,
        (odis or {}).get("bemerkungen_en") or "",
    )
    tags, uniques = unique_and_tags(
        desc_blob, flags, is_free, is_paid, open_iso, hours, display
    )

    dates_label = format_date_label(open_iso, tba, de.get("dates_raw") or "")
    rec = {
        "id": f"de-{de['mid']}",
        "name": display,
        "name_en": name_en or display,
        "name_de": name_de,
        "district": district or "",
        "neighborhood": nb or "",
        "address": address,
        "lat": lat,
        "lon": lon,
        "coord_source": csrc,
        "dates_label": dates_label,
        "dates_tba": bool(tba),
        "start": start.isoformat() if start else None,
        "end": end.isoformat() if end else None,
        "open_dates": open_iso,
        "closed_dates": [d.isoformat() for d in sorted(set(closed))],
        "hours": hours,
        "costs": costs_label,
        "costs_tba": bool(costs_tba),
        "free_entry": bool(is_free and not is_paid),
        "description": description,
        "features": tags,
        "unique_features": uniques,
        "source_url": de["source_url"],
        "source_url_en": de.get("source_url_en") or "",
        "maps_url": maps_url(lat, lon, address),
        "website": flags.get("website") or "",
        "sources": ["berlin.de"] + (["odis"] if odis else []),
    }
    return rec


def odis_only_record(o: dict, idx: int) -> dict:
    name = (o.get("name") or o.get("shortname") or "Christmas market").strip()
    start = parse_odis_date(o.get("von"))
    end = parse_odis_date(o.get("bis"))
    closed, hours_exc = parse_odis_exceptions(o)
    weekdays = odis_weekdays(o)
    tba = not (start and end)
    open_iso = [] if tba else expand_open_dates(start, end, [], False, weekdays, closed, hours_exc)
    hours = translate_hours(o.get("oeffnungszeiten") or "")
    is_free = str(o.get("immer-kostenlos")) == "1"
    costs = "Free" if is_free else "Admission not yet announced (TBA)"
    street = (o.get("strasse") or "").strip()
    plz = (o.get("plz_ort") or "").strip()
    address = ", ".join(x for x in (street, plz) if x)
    try:
        lat, lon = float(o["lat"]), float(o["lng"])
        if not in_berlin(lat, lon):
            lat = lon = None
            csrc = None
        else:
            csrc = "odis"
    except (KeyError, TypeError, ValueError):
        lat = lon = csrc = None
    district = o.get("bezirk") or ""
    if district == "Wedding":
        district = "Mitte"
        nb = "Wedding"
    else:
        nb = ""
    flags = {
        "international": str(o.get("international")) == "1",
        "barrierefrei": str(o.get("barrierefrei")) == "1",
        "action": str(o.get("action")) == "1",
        "short_distance": str(o.get("short_distance")) == "1",
        "train": o.get("train") or "",
        "website": o.get("w3") or "",
    }
    blob = " ".join([name, o.get("bemerkungen_en") or "", o.get("bemerkungen") or "", hours])
    desc = summarize_en(o.get("bemerkungen_en") or "", o.get("bemerkungen") or "", name, o.get("bemerkungen_en") or "")
    tags, uniques = unique_and_tags(blob, flags, is_free, not is_free, open_iso, hours, name)
    return {
        "id": f"odis-{o.get('id') or idx}",
        "name": name,
        "name_en": name,
        "name_de": name,
        "district": district,
        "neighborhood": nb,
        "address": address,
        "lat": lat,
        "lon": lon,
        "coord_source": csrc,
        "dates_label": format_date_label(open_iso, tba, ""),
        "dates_tba": bool(tba),
        "start": start.isoformat() if start else None,
        "end": end.isoformat() if end else None,
        "open_dates": open_iso,
        "closed_dates": [d.isoformat() for d in sorted(set(closed))],
        "hours": hours,
        "costs": costs,
        "costs_tba": (not is_free),
        "free_entry": is_free,
        "description": desc,
        "features": tags,
        "unique_features": uniques,
        "source_url": "https://weihnachtsmaerkte.odis-berlin.de/",
        "source_url_en": "https://weihnachtsmaerkte.odis-berlin.de/?lang=en",
        "maps_url": maps_url(lat, lon, address),
        "website": flags.get("website") or "",
        "sources": ["odis"],
    }


def self_test_dates():
    # Britzer Garten style
    d, is_list, _, note = parse_german_dates(
        "An allen Adventswochenenden 2026 (27. bis 29. November, 04. bis 06., 11. bis 13. sowie 18. bis 20. Dezember)"
    )
    assert is_list and date(2026, 11, 27) in d and date(2026, 11, 29) in d, (d, note)
    assert date(2026, 12, 4) in d and date(2026, 12, 20) in d
    assert date(2026, 12, 7) not in d
    # Domäne Dahlem style
    d, is_list, _, note = parse_german_dates(
        "An allen Adventswochenenden 2026 (28. und 29. November, 05., 06., 12., 13., 19. und 20. Dezember 2026)"
    )
    assert date(2026, 11, 28) in d and date(2026, 11, 29) in d
    assert date(2026, 11, 27) not in d
    assert date(2026, 12, 5) in d and date(2026, 12, 20) in d
    # range
    d, is_list, _, note = parse_german_dates("23. November bis 31. Dezember 2026")
    assert not is_list and d[0] == date(2026, 11, 23) and d[-1] == date(2026, 12, 31), (d, note)
    # cross year
    d, is_list, _, note = parse_german_dates("23. November 2026 bis 3. Januar 2027")
    assert not is_list and d[0] == date(2026, 11, 23) and d[-1] == date(2027, 1, 3), (d, note)
    # single
    d, is_list, _, note = parse_german_dates("5. Dezember 2026")
    assert is_list and d == [date(2026, 12, 5)], (d, note)
    # two days
    d, is_list, _, note = parse_german_dates("28. und 29. November 2026")
    assert set(d) == {date(2026, 11, 28), date(2026, 11, 29)}
    print("date parser self-test OK")


def main():
    self_test_dates()
    catalog = json.loads(CATALOG_PATH.read_text()) if CATALOG_PATH.exists() else {}
    odis_list = json.loads(ODIS_PATH.read_text()) if ODIS_PATH.exists() else []
    # safety: drop Brandenburg
    odis_list = [m for m in odis_list if (m.get("bezirk") or "") != "Brandenburg"]
    mid_nb = listing_neighborhoods()

    de_ids = sorted({p.stem for p in PAGES.glob("*.html")}, key=lambda x: int(x))
    print(f"Parsing {len(de_ids)} Berlin.de pages; {len(odis_list)} ODIS Berlin markets")

    records = []
    used_odis = set()
    need_geocode = []

    for mid in de_ids:
        de = parse_de_page(mid, catalog)
        en = parse_en_page(mid)
        match = match_odis(de, odis_list, used_odis)
        odis = None
        if match:
            used_odis.add(match[0])
            odis = match[1]
        nbs = mid_nb.get(mid) or []
        # prefer a single neighborhood; if several, pick the most specific (not a generic listing)
        nb = nbs[0] if nbs else None
        rec = build_record(de, en, odis, nb)
        if rec["lat"] is None or rec["lon"] is None:
            need_geocode.append(rec)
        records.append(rec)

    # ODIS-only Berlin markets
    odis_only = []
    for i, o in enumerate(odis_list):
        if i in used_odis:
            continue
        rec = odis_only_record(o, i)
        if rec["lat"] is None:
            need_geocode.append(rec)
        odis_only.append(rec)
        records.append(rec)

    print(f"Matched Berlin.de↔ODIS: {len(used_odis)}; ODIS-only: {len(odis_only)}; need geocode: {len(need_geocode)}")
    for rec in need_geocode:
        queries = []
        if rec.get("address"):
            queries.append(rec["address"] + (", Berlin" if "berlin" not in rec["address"].lower() else ""))
        queries.append(f"{rec['name_de'] or rec['name']}, Berlin, Germany")
        if rec.get("name") and rec["name"] != rec.get("name_de"):
            queries.append(f"{rec['name']}, Berlin, Germany")
        got = None
        for q in queries:
            print(f"  geocode {rec['id']}: {q}")
            got = geocode(q)
            if got:
                break
        if got:
            rec["lat"], rec["lon"] = got
            rec["coord_source"] = "nominatim"
            rec["maps_url"] = maps_url(rec["lat"], rec["lon"], rec.get("address") or "")
            print(f"    -> {got}")
        else:
            print(f"    FAILED {rec['id']} {rec['name']}")

    # Final sanity
    bad_coords = [r for r in records if r["lat"] is None or r["lon"] is None or not in_berlin(r["lat"], r["lon"])]
    print(f"Records: {len(records)}; missing/outside Berlin coords: {len(bad_coords)}")
    for r in bad_coords:
        print("  NO COORD", r["id"], r["name"], r.get("address"))

    # Polish display strings and clean a few official-source quirks
    for rec in records:
        alias = NAME_ALIASES.get(rec["name"]) or NAME_ALIASES.get(rec.get("name_de") or "")
        if alias:
            rec["name"] = alias
            rec["name_en"] = alias
        rec["hours"] = polish_hours(rec.get("hours") or "")
        rec["costs"] = polish_costs(rec.get("costs") or "")
        # rebuild maps url if needed
        if rec.get("lat") is not None and not rec.get("maps_url"):
            rec["maps_url"] = maps_url(rec["lat"], rec["lon"], rec.get("address") or "")

    # Sort by name
    records.sort(key=lambda r: (r.get("name") or "").lower())

    payload = {
        "generated": datetime.now().astimezone().isoformat(timespec="seconds"),
        "season": "2026",
        "source": "berlin.de Weihnachtsmarkt directory + official ODIS WeihnachtsmarktFinder (Berlin only)",
        "count": len(records),
        "markets": records,
    }
    OUT_JSON.write_text(json.dumps(payload, ensure_ascii=False, indent=2))
    OUT_JS.write_text(
        "window.CHRISTMAS_MARKETS = " + json.dumps(payload, ensure_ascii=False) + ";\n"
    )
    print(f"Wrote {OUT_JSON} and {OUT_JS}")

    # coverage stats
    tba = sum(1 for r in records if r["dates_tba"])
    confirmed = len(records) - tba
    geo_src = defaultdict(int)
    for r in records:
        geo_src[r.get("coord_source") or "missing"] += 1
    print("dates confirmed", confirmed, "TBA", tba)
    print("coord sources", dict(geo_src))
    feats = defaultdict(int)
    for r in records:
        for f in r["features"]:
            feats[f] += 1
    print("features", dict(sorted(feats.items(), key=lambda x: -x[1])))


if __name__ == "__main__":
    main()
