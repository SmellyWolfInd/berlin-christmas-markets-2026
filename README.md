# Berlin Christmas Markets 2026

Interactive map of Berlin Christmas and Advent markets for the 2026 season, in the same style as the [Berlin Crime Map](https://smellywolfind.github.io/berlin-crime-map/): Leaflet, Esri World Light/Dark Gray basemap, collapsible filter panel, light/dark theme.

**Live:** https://smellywolfind.github.io/berlin-christmas-markets-2026/

Open `index.html` locally (including via `file://`) or serve the folder. Data is embedded in `markets.js`, so no local web server is required.

## Filters and popups

- **Open on date** picker, plus chips for All Dates, Open Today, This Weekend, Open 24 Dec, Open After 26 Dec, and Dates TBA.
- Date logic honours daily ranges, Advent-weekend-only and single-day markets, and listed closed days (for example 24 Dec).
- Multi-select **feature** chips (AND/OR), text search, live “Showing X of Y” counter, reset.
- Each pin popup lists dates, times, costs, a short description, unique features, the Berlin.de (or ODIS) source page, and Google Maps directions.

## Sources

- [berlin.de Weihnachtsmärkte](https://www.berlin.de/weihnachtsmarkt/) (German directory, including district pages) and the English [Christmas Markets](https://www.berlin.de/en/christmas-markets/) pages.
- Official [ODIS Weihnachtsmarkt-Finder](https://weihnachtsmaerkte.odis-berlin.de/) (Berlin markets only; Brandenburg entries omitted).
- Coordinates: `data-marker-lat` / `data-marker-long` on Berlin.de pages, otherwise ODIS. All pins are checked to sit inside Berlin (lat 52.33–52.68, lon 13.08–13.77).

Rebuild the dataset with:

```bash
python3 scraper/crawl_berlin_de.py   # refreshes /tmp/berlin-markets pages
python3 scraper/build_markets.py     # writes markets.json and markets.js
```

Basemap tiles © Esri (Canvas World Light Gray Base / World Dark Gray Base). Leaflet 1.9.4 is vendored under `vendor/leaflet/`.
