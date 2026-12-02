# Noida Sector Neighbours

Finds the neighbour sectors of every Noida sector from OpenStreetMap polygons, plus a search pipeline: for a query like "2 BHK flat near sector-150" it finds the sector and searches in it and the sectors around it.

## Files

- `export.geojson` - sector polygons (from OpenStreetMap)
- `find_neighbours.py` - builds the neighbour dataset (run this first)
- `output/all_sectors.json` - **the dataset**: every sector, its centroid and neighbours
- `output/Sector_<N>.json` - the same data, one file per sector
- `output/sector_polygons.geojson` - simplified sector polygons (≤5 m error), used by `nearby_search.py` for location lookups
- `output/review_pairs.csv` - pairs that still need a human check on a map, with Google Maps links
- `neighbour_overrides.json` - pairs verified by hand (confirm / add / remove); applied on every build
- `nearby_search.py` - search pipeline, importable by other services
- `infrastructure.py` - Task 2: scores 16 infrastructure categories for every sector (free data)
- `output/infrastructure_scores.csv` - all scores in one table (sector x category)
- `data/` - downloaded source data (not in git, created by infrastructure.py)
- `tests/test_neighbours.py` - tests

## Setup

Python 3.9+, shapely 2.

```
pip install -r requirements.txt
```

`GOOGLE_API_KEY` (Places API (New) enabled) is only needed for sectors that are not in the dataset.

## Build the dataset

```
python find_neighbours.py            # export.geojson + neighbour_overrides.json -> output/
```

It stops with an error (and saves nothing) if the input or overrides are bad or the result fails its checks (every sector has neighbours, neighbours exist and go both ways, centroids inside Noida).

### Output format

```json
{
  "sector_name": "Sector 150",
  "centroid": { "lat": 28.4273, "lng": 77.485419 },
  "neighborhood_sectors": ["Sector 148A", "Sector 149", "Sector 149A", "Sector 152"],
  "neighbours": [
    { "sector": "Sector 149", "relation": "adjacent", "gap_m": 0, "frontage_m": 1009, "confidence": "high" }
  ],
  "possible_neighbours": [],
  "neighbour_method": "polygon",
  "centroid_method": "centroid",
  "polygon_area_km2": 3.566,
  "plan_coverage": null,
  "warnings": []
}
```

| Field | Meaning |
|---|---|
| `neighborhood_sectors` | The final neighbour list (same as before; existing users need no change) |
| `neighbours` | Why each one is a neighbour: `relation`, `gap_m` (boundary distance), `frontage_m` (how long they face each other), `confidence` (`high` / `review` / `verified`) |
| `possible_neighbours` | Sectors across a wide road or open land (150-500 m, nothing in between). Not in the main list; useful for a wider search |
| `centroid` | Map-pin point. Always inside the sector. **Not used to decide neighbours** |
| `neighbour_method` | `polygon`, or `nearest_fallback` if a sector had nothing within 150 m (currently none) |
| `warnings` | Data-quality problems: partial polygon, multi-part polygon, overlapping sectors |

## How neighbours are found

Names are cleaned ("Sector 140 A" → "Sector 140A"), non-sectors skipped, duplicate polygons merged, and all geometry converted to metres. Then every pair of sectors within 500 m is measured:

- **gap** - shortest distance between the two boundaries
- **frontage** - how much of the boundaries face each other across that gap
- **blocked** - another sector lies on the line between them

| Relation | Rule | In `neighborhood_sectors` |
|---|---|---|
| `adjacent` | gap ≤ 150 m, frontage ≥ 50 m, nothing in between (or frontage ≥ 100 m even if a corner pokes in) | yes |
| `corner` | gap ≤ 150 m, frontage < 50 m, nothing in between (diagonal across a crossroads) | yes |
| `blocked` | gap ≤ 150 m, but another sector sits between them (e.g. 2-4 with Sector 3 between) | no |
| `across_wide_road` | gap 150-500 m, nothing in between, frontage ≥ 100 m (e.g. 16A-18, 136-137) | no, `possible_neighbours` |

`high` confidence = adjacent with gap ≤ 60 m and frontage ≥ 100 m. Everything else is `review` until checked.

### Accuracy comparison

Measured on pairs whose answer is physically clear: 397 pairs that face each other across a road ≤ 60 m along ≥ 100 m (must be neighbours), and 16,245 pairs > 500 m apart or with a sector in between (must not be).

| Method | Missed real neighbours | Wrong pairs | Recall | Precision |
|---|---|---|---|---|
| Centroid, 4 nearest | 55 | 25 | 86% | 93% |
| Centroid, 6 nearest | 18 | 114 | 95.5% | 77% |
| Centroid, Delaunay | 23 | 34 | 94% | 92% |
| Polygon, 100 m | 0 | 0 | 100% | 100% |
| Polygon, 150 m | 0 | 0 | 100% | 100% |
| **Mix (this code)** | 2* | 0 | 99.5% | 100% |

Centroids fail because sector sizes vary 57x (0.08-4.3 km²): they miss long shared borders (150-152, 37-38A) and pair sectors 1-2 km apart with others in between (7-56). \*The 2 "misses" (144-163, 77-79) are 4-way crossroads where a third sector's corner sits between them; they are in the review list.

The clear cases can't separate the polygon methods. The difference is in the ~200 ambiguous pairs: plain 100/150 m includes 25-34 pairs with a third sector between them (2-4, 8-12, 22-25A...) and misses sectors across wide roads. The mix rule handles both, and flags every ambiguous pair for review.

### Getting to 100%

No rule on OpenStreetMap polygons can be 100% right on its own (some polygons are incomplete, and "is a corner a neighbour?" is a choice, not geometry). The process that is:

1. Open `output/review_pairs.csv` (~210 pairs, hardest first, each with a Google Maps link).
2. For each pair, check the map and put it in `neighbour_overrides.json` under `confirm` (auto decision is right), `add` or `remove`.
3. Rerun `python find_neighbours.py`. Checked pairs become `verified` and drop off the review list. When the list is empty, every pair is either high-confidence or human-verified.

Overrides survive rebuilds, so improved polygons later won't undo manual checks.

## Using the pipeline

```python
from nearby_search import find_sector, get_nearby_sectors, get_nearby_levels, search_nearby, sector_at

find_sector("2bhk flat near sec-150 noida")   # "Sector 150"
get_nearby_sectors("Sector 150")              # direct neighbours
get_nearby_sectors("Sector 150", levels=2)    # neighbours + their neighbours
get_nearby_levels("Sector 150", levels=2)     # same, grouped by level: [[...], [...]]
sector_at(28.4273, 77.4854)                   # which sector a location is in: "Sector 150"

def my_search(sector_name):
    return db.query("SELECT * FROM listings WHERE sector = ?", sector_name)

search_nearby("flats in sector 150", my_search, min_results=10)
# {"sector": "Sector 150", "searched_sectors": [...], "results": [...]}
```

`search_nearby` searches the sector first, then the whole first level of neighbours, then the second level, until it has `min_results`.

### Google fallback

For a sector not in the data (13, 103, 109, 111, 114), Google Places gives its location and the 5 closest sectors are returned, by **distance to the sector boundary**, not centroid. Sector sizes range from 0.08 km² to 4.3 km², so the closest centroid is the wrong sector for 21% of locations.

Google's result is used only if the address has that exact sector (Sector 3 does not match Sector 30, 103 or 3A), says "Noida", and is inside Noida. Results are cached; network errors are not cached so the next call tries again.


## Task 2: infrastructure assessment

```
python find_neighbours.py     # step 1: neighbours
python infrastructure.py      # step 2: adds infrastructure_assessment to the same files
```

Run them in this order: `find_neighbours.py` rewrites `all_sectors.json`, so run `infrastructure.py` again after it. The first run downloads data into `data/`, which takes a few minutes. Later runs take about 30 seconds. Delete `data/` to download fresh data.

Every sector gets 16 categories:

```json
"infrastructure_assessment": {
  "mobility_transport": {
    "score": 3,
    "available_infrastructure": ["Nearest metro station: Noida Sector 148, 0.8 km from the sector", "..."],
    "gaps": ["Metro station is far: 2.5 km away on average", "..."],
    "evidence": {"metro_station_avg_km": 2.47, "bus_stop_per_km2": 0.0, "road_km_per_km2": 10.4},
    "confidence": "medium",
    "sources": ["openstreetmap"],
    "note": "Traffic congestion is not included ..."
  }
}
```

### Free data sources

| Source | Gives | Key needed |
|---|---|---|
| OpenStreetMap (Overpass API) | Hospitals, schools, metro, bus stops, police, banks, parks, roads, land use | No |
| ESA WorldCover 2021 (10 m satellite map) | % built up, trees, grass, cropland and water per sector | No |
| Ookla Open Data (latest quarter) | Mobile and home internet speed and latency | No |

### How a score is made

1. Each category has 1 to 5 measurements, for example the average distance from points across the sector to the nearest hospital, bus stops per km², % green cover or average mobile download speed.
2. Each measurement becomes 0 to 1 using a fixed "poor" and "good" value (see `categories` in `infrastructure.py`). The values are the same for every sector, so scores can be compared.
3. Score = 1 + 9 × the average, rounded, giving 1 to 10.
4. A measurement below 0.4 becomes a gap, with the real number in the text.

The average distance is measured from points spaced 150 m apart across the whole sector, so a big sector isn't judged only by its edge.

### Confidence

- **High:** telecom (real speed tests), environment and agriculture (satellite).
- **Medium:** OpenStreetMap facilities that are mapped fairly well (transport, health, education, sports, banks, tourism, housing, industry).
- **Low:** water, sanitation, electricity, safety and government. OpenStreetMap has few of these facilities, and supply quality (water hours, sewer connections, power cuts, crime) is not in any free per-sector data.

### Accuracy checks

- **Metro:** OpenStreetMap has 32 of the 33 open Noida metro stations (all 12 Blue Line, 20 of 21 Aqua Line; Sector 50 is missing). Planned and under-construction stations are skipped.
- **Satellite land cover:** ESA reports about 77% overall accuracy for WorldCover 2021 worldwide. It is averaged over a whole sector, so small pixel errors mostly cancel out.
- **Internet:** the median sector has about 830 speed tests. 6 sectors have fewer than 20 (marked medium confidence), and Sector 164 has none (score null, "no data").
- **Roads:** roads on a sector's border count too (30 m outside), because border roads run in the gap between sector shapes.
- **Industry:** scored on industrial land use only, because OpenStreetMap maps very few single factories.

A missing facility in OpenStreetMap can mean "not mapped" rather than "not there". For example, it shows no police station near Sector 150. Google Places (paid) fixes most of this.

### Paid or key-based data (not used yet)

| Data | Improves | Cost |
|---|---|---|
| Google Places API | Complete lists of hospitals, clinics, schools, banks, ATMs, police and government offices, with ratings | Paid per call, with a monthly free allowance; about 5-9k calls for all sectors |
| TomTom Traffic or Google Routes API | Traffic congestion for mobility | TomTom has a free daily allowance with a key; Google is paid |
| OpenAQ API | Air quality for environment | Free key, but only a few stations in Noida |
| NASA night lights (VIIRS) | How developed and lit an area is | Free, needs an Earthdata login |
| Noida Authority, UPPCL, UP Police | Water supply, sewer, power cuts, crime | Not available as an API; official data or an RTI request |

## Tests

```
python -m unittest -v
```

## Known data limitations

- Sectors 13, 103, 109, 111 and 114 are not in `export.geojson`; they use the Google fallback.
- Some OSM polygons cover only part of their sector (e.g. Sector 49: 8%, Sector 148: 26%, Sector 18: 47% of the master-plan area). Their centroids are shifted towards the mapped part and they may miss neighbours. These are flagged in `warnings`; fixing them needs better polygons in `export.geojson`.
- Sector 16B lies inside Sector 15A's polygon, and Sectors 63/64 overlap by 22% (also flagged).
- Sector 148 is not a direct neighbour of Sector 150 (about 1.5 km apart); it comes in `levels=2`.
