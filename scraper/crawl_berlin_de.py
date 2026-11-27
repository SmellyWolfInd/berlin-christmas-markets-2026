#!/usr/bin/env python3
"""Crawl Berlin.de Christmas market directory (2026 season).

Collects listing/district/category pages, then every German detail page
(and matching English page when available). Polite rate-limiting + 429 backoff.
"""
from __future__ import annotations

import json
import random
import re
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path("/tmp/berlin-markets")
PAGES = ROOT / "pages"
EN_PAGES = ROOT / "en-pages"
LISTINGS = ROOT / "listings"
PAGES.mkdir(parents=True, exist_ok=True)
EN_PAGES.mkdir(parents=True, exist_ok=True)
LISTINGS.mkdir(parents=True, exist_ok=True)

UA = "BerlinChristmasMarketMap/1.0 (research archive of public berlin.de listings; local map build)"
BASE = "https://www.berlin.de"

DISTRICTS = [
    "charlottenburg", "friedrichshain", "hellersdorf", "hohenschoenhausen",
    "kreuzberg", "koepenick", "lichtenberg", "marzahn", "mitte", "neukoelln",
    "pankow", "prenzlauer-berg", "reinickendorf", "schoeneberg", "spandau",
    "steglitz", "tempelhof", "tiergarten", "treptow", "wedding", "weissensee",
    "wilmersdorf", "zehlendorf",
]
CATEGORY_PAGES = [
    "/weihnachtsmarkt/",
    "/weihnachtsmarkt/suche/",
    "/weihnachtsmarkt/top-10/",
    "/weihnachtsmarkt/eintritt-frei/",
    "/weihnachtsmarkt/international/",
    "/weihnachtsmarkt/zwischen-den-jahren/",
    "/weihnachtsmarkt/design-weihnachtsmarkt/",
    "/en/christmas-markets/",
    "/en/events/christmas/",
    "/en/christmas-markets/top-10/",
    "/en/christmas-markets/free-admission/",
    "/en/christmas-markets/international/",
    "/en/christmas-markets/between-the-years/",
    "/en/christmas-markets/design-christmas-markets/",
]
DETAIL_RE = re.compile(
    r'href="((?:https://www\.berlin\.de)?/(?:weihnachtsmarkt|en/christmas-markets)/(\d+)[^"#?\s]*)"',
    re.I,
)


def slugify_name(url: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", url.strip("/").split("/")[-1])[:80]


def fetch(url: str, dest: Path, min_delay=0.7, max_delay=1.1, retries=6) -> bool:
    if dest.exists() and dest.stat().st_size > 2000:
        return True
    for attempt in range(retries):
        time.sleep(min_delay + random.random() * (max_delay - min_delay))
        req = urllib.request.Request(url, headers={
            "User-Agent": UA,
            "Accept": "text/html,application/xhtml+xml",
            "Accept-Language": "de,en;q=0.8",
        })
        try:
            with urllib.request.urlopen(req, timeout=40) as resp:
                data = resp.read()
                dest.write_bytes(data)
                print(f"  OK {resp.status} {len(data):6d} {url}", flush=True)
                return True
        except urllib.error.HTTPError as e:
            print(f"  HTTP {e.code} {url} (try {attempt+1})", flush=True)
            if e.code == 404:
                return False
            if e.code == 410:
                return False
            if e.code in (429, 503, 502, 500):
                time.sleep(5 * (attempt + 1) + random.random() * 3)
                continue
            if attempt == retries - 1:
                return False
        except Exception as e:
            print(f"  ERR {type(e).__name__}: {e} {url} (try {attempt+1})", flush=True)
            time.sleep(3 * (attempt + 1))
    return False


def collect_urls_from_html(html: str) -> dict[str, dict]:
    found = {}
    for href, mid in DETAIL_RE.findall(html):
        if href.startswith("/"):
            full = BASE + href.split("?")[0].split("#")[0]
        else:
            full = href.split("?")[0].split("#")[0]
        lang = "en" if "/en/" in full or full.endswith(".en.html") else "de"
        found.setdefault(mid, {})[lang] = full
    return found


def main():
    catalog: dict[str, dict] = {}

    listing_urls = [BASE + p for p in CATEGORY_PAGES]
    listing_urls += [f"{BASE}/weihnachtsmarkt/{d}/" for d in DISTRICTS]
    listing_urls += [f"{BASE}/en/christmas-markets/{d}/" for d in DISTRICTS]

    print(f"Fetching {len(listing_urls)} listing pages...", flush=True)
    for url in listing_urls:
        name = slugify_name(url) or "index"
        dest = LISTINGS / f"{name}.html"
        ok = fetch(url, dest, min_delay=0.5, max_delay=0.9)
        if ok and dest.exists():
            html = dest.read_text(errors="replace")
            got = collect_urls_from_html(html)
            for mid, langs in got.items():
                catalog.setdefault(mid, {}).update(langs)

    # Also harvest already-downloaded index pages
    for p in [
        ROOT / "de-index.html",
        ROOT / "en-index.html",
        ROOT / "en-events.html",
        ROOT / "de-suche.html",
    ]:
        if p.exists():
            got = collect_urls_from_html(p.read_text(errors="replace"))
            for mid, langs in got.items():
                catalog.setdefault(mid, {}).update(langs)

    Path("/tmp/berlin-markets/catalog-urls.json").write_text(
        json.dumps(catalog, ensure_ascii=False, indent=2)
    )
    print(f"Catalog: {len(catalog)} unique market IDs", flush=True)

    # Fetch German detail pages (and English if known, else try constructed later)
    missing_de = []
    for mid, langs in sorted(catalog.items(), key=lambda x: int(x[0])):
        de = langs.get("de")
        if not de:
            # construct from id if we only have English
            en = langs.get("en")
            if en:
                # try the German counterpart path later in parse; skip fetch if unknown
                missing_de.append(mid)
            continue
        dest = PAGES / f"{mid}.html"
        fetch(de, dest)

    print(f"Done DE fetches. IDs without DE URL: {missing_de}", flush=True)

    # English pages
    for mid, langs in sorted(catalog.items(), key=lambda x: int(x[0])):
        en = langs.get("en")
        if not en:
            continue
        dest = EN_PAGES / f"{mid}.html"
        fetch(en, dest, min_delay=0.55, max_delay=0.95)

    print("Crawl finished.", flush=True)


if __name__ == "__main__":
    main()
