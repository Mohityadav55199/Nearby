# Noida Sector Neighbours

This project finds the neighbour sectors for every sector in Noida using the sector polygons and centroids. It also has a small search pipeline: when a user types something like "2 BHK flat near sector-150", it finds the sector and searches in it and the sectors around it.

## Files

- `export.geojson` - sector polygons (from OpenStreetMap)
- `find_neighbours.py` - makes the neighbour data, run this first
- `output/` - one json file per sector + `all_sectors.json`
- `nearby_search.py` - the search pipeline, other features can import this

## Setup

```
pip install shapely requests
```

Google API key is only needed for sectors which are not in our data:

```
set GOOGLE_API_KEY=your_key
```

(Places API (New) should be enabled for the key in Google Cloud.)

## How to run

```
python find_neighbours.py
```

This makes the `output` folder. Example `output/Sector_150.json`:

```json
{
  "sector_name": "Sector 150",
  "centroid": { "lat": 28.4273, "lng": 77.485419 },
  "neighborhood_sectors": ["Sector 148A", "Sector 149", "Sector 149A", "Sector 152"]
}
```

To test the pipeline:

```
python nearby_search.py
```

## How neighbours are found

- First the names are cleaned, so "Sector 140 A" and "Sector 140A" are treated as the same sector. Duplicate polygons are merged and non sector entries are skipped.
- There are roads between sectors so the polygons don't touch exactly. So each polygon is made around 100m bigger (`gap = 0.001`) and any sector it overlaps is a neighbour.
- If a sector doesn't touch any other sector, the 3 closest sectors by centroid are used. (Right now every sector has polygon neighbours so this is not used.)

If you want sectors across bigger roads to also count, increase `gap` in `find_neighbours.py` and run it again.

## Using the pipeline

```python
from nearby_search import find_sector, get_nearby_sectors, search_nearby

find_sector("2bhk flat near sector-150 noida")   # "Sector 150"
get_nearby_sectors("Sector 150")                 # direct neighbours
get_nearby_sectors("Sector 150", levels=2)       # neighbours + their neighbours
```

`search_nearby` takes the query and your own search function. The search function gets a sector name and returns a list of results (for example from the database). It searches the main sector first, and if there are less than `min_results` results it also searches the nearby sectors.

```python
def my_search(sector_name):
    return db.query("SELECT * FROM listings WHERE sector = ?", sector_name)

result = search_nearby("flats in sector 150", my_search, min_results=10)
```

It returns the sector, the list of sectors it searched, and the results.

## Google fallback

If the sector is not in our data, the code gets its location from Google Places API and returns the 5 closest sectors by centroid distance. It checks that Google's address has the sector number and "Noida", so wrong places are not used. Results are saved in a cache so the same sector isn't searched again.

If `GOOGLE_API_KEY` is not set it just prints a message and returns an empty list.

## Notes

- Sectors 13, 103, 109, 111 and 114 are not in `export.geojson`, so they use the Google fallback.
- Sector 148 is not a direct neighbour of Sector 150 because it is about 1.5 km away. It comes in `levels=2`.
- Results depend on how accurate the OpenStreetMap polygons are.
