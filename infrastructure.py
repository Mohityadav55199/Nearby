# Task 2: infrastructure assessment of every sector (free data only)
#
# run after find_neighbours.py:
#   python find_neighbours.py
#   python infrastructure.py
#
# It adds "infrastructure_assessment" (16 categories) to every sector in
# output/all_sectors.json and output/Sector_X.json, and writes a summary table
# output/infrastructure_scores.csv
#
# Free data sources (no api key needed):
#   OpenStreetMap (Overpass API)       - hospitals, schools, metro, bus stops, banks, parks, roads, land use ...
#   ESA WorldCover 2021 (satellite)    - built up / trees / grass / cropland / water, 10 m pixels
#   Ookla Open Data (latest quarter)   - mobile and home internet speed tests, ~600 m squares
# Downloads are saved in the data folder so the next run is fast.
# Delete the data folder to download fresh data.
#
# How a score is made (same for every sector, so scores can be compared):
#   1. every category has 2-4 measurements, for example
#        "average distance from any point in the sector to the nearest hospital"
#        "bus stops per km2"   "% of area with trees or grass"   "average mobile download speed"
#   2. each measurement becomes 0..1 using a fixed "poor" and "good" value
#        (0 at poor or worse, 1 at good or better, in between it is a straight line)
#   3. category score = 1 + 9 x average of its measurements, rounded -> 1..10
#   4. a measurement below 0.4 becomes a "gap"
#
# Limits: OpenStreetMap does not have every facility, so a missing hospital in the
# data can mean "not mapped" and not "not there". Each category has a confidence
# value. Water supply, sewage, power cuts and crime have no free per-sector data.

import csv
import json
import math
import os
import time

import duckdb
import numpy as np
import rasterio
import requests
import shapely
from rasterio.features import geometry_mask
from rasterio.windows import from_bounds
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import polygonize
from shapely.strtree import STRtree

import find_neighbours as fn

folder = os.path.dirname(os.path.abspath(__file__))
data_folder = os.path.join(folder, "data")
output_folder = os.path.join(folder, "output")

# area we download (a bit bigger than noida so nearby facilities outside sectors count too)
min_lat, min_lng, max_lat, max_lng = 28.36, 77.26, 28.68, 77.55

# main overpass server and public mirrors (tried in order if one is busy)
overpass_urls = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
]
worldcover_url = ("https://esa-worldcover.s3.eu-central-1.amazonaws.com/v200/2021/map/"
                  "ESA_WorldCover_10m_2021_v200_N27E075_Map.tif")
ookla_url = "https://ookla-open-data.s3.amazonaws.com/parquet/performance/type={kind}/year={year}/quarter={q}/{year}-{month}-01_performance_{kind}_tiles.parquet"

sample_step = 150   # metres between sample points inside a sector (for average distance)
nearby = 500        # metres around a sector counted for "per km2" measurements


# ---------------------------------------------------------------------------
# 1. download data (only if not already in data folder)
# ---------------------------------------------------------------------------

def overpass(query, file_name, area=None):
    path = os.path.join(data_folder, file_name)
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    print("downloading", file_name, "from OpenStreetMap ...")
    if area == None:
        area = (min_lat, min_lng, max_lat, max_lng)
    box = "(" + ",".join(str(round(x, 4)) for x in area) + ")"
    data = None
    for attempt in range(2):
        for url in overpass_urls:
            try:
                response = requests.post(url, data={"data": query.replace("BOX", box)},
                                         headers={"User-Agent": "sector-infrastructure-research"}, timeout=300)
                response.raise_for_status()
                data = response.json()
                break
            except Exception as e:
                print("  failed on", url, ":", e)
        if data != None:
            break
        print("  all servers busy, trying again in 60 s")
        time.sleep(60)
    if data == None:
        raise SystemExit("could not download " + file_name + " from overpass, try again later")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f)
    return data


# places (points): hospitals, schools, bus stops ...
places_query = """
[out:json][timeout:300];
(
  nwr["amenity"]BOX;
  nwr["healthcare"]BOX;
  nwr["highway"="bus_stop"]BOX;
  nwr["public_transport"="station"]BOX;
  nwr["railway"~"^(station|halt)$"]BOX;
  nwr["power"~"^(substation|plant)$"]BOX;
  nwr["man_made"~"^(water_tower|water_works|wastewater_plant|reservoir_covered|mast|telecom|works)$"]BOX;
  nwr["telecom"]BOX;
  nwr["leisure"~"^(park|garden|sports_centre|stadium|pitch|swimming_pool|fitness_centre|track|playground)$"]BOX;
  nwr["tourism"]BOX;
  nwr["office"~"^(government|administrative)$"]BOX;
  nwr["shop"="mall"]BOX;
  nwr["building"="industrial"]BOX;
);
out center tags;
"""

# shapes: land use, parks, water (one small download)
areas_query = """
[out:json][timeout:300];
(
  wr["landuse"~"^(residential|commercial|retail|industrial|farmland|farmyard|orchard|reservoir|basin)$"]BOX;
  wr["leisure"~"^(park|garden)$"]BOX;
  wr["natural"~"^(water|wetland)$"]BOX;
);
out geom;
"""

# roads are big, so they are downloaded in 4 parts (public servers time out on one big request)
roads_query = """
[out:json][timeout:300];
way["highway"~"^(motorway|trunk|primary|secondary|tertiary|residential|unclassified|living_street|motorway_link|trunk_link|primary_link|secondary_link|tertiary_link)$"]BOX;
out tags geom;
"""


def download_shapes():
    elements = overpass(areas_query, "osm_areas.json")["elements"]
    mid_lat = (min_lat + max_lat) / 2
    mid_lng = (min_lng + max_lng) / 2
    parts = [(min_lat, min_lng, mid_lat, mid_lng), (min_lat, mid_lng, mid_lat, max_lng),
             (mid_lat, min_lng, max_lat, mid_lng), (mid_lat, mid_lng, max_lat, max_lng)]
    seen = set()
    for i, part in enumerate(parts):
        for e in overpass(roads_query, "osm_roads_" + str(i + 1) + ".json", part)["elements"]:
            if e["id"] not in seen:  # a road crossing 2 parts comes twice
                seen.add(e["id"])
                elements.append(e)
    return {"elements": elements}


def download_worldcover():
    path = os.path.join(data_folder, "worldcover_noida.tif")
    if not os.path.exists(path):
        print("downloading ESA WorldCover (noida part only) ...")
        with rasterio.Env(GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR"):
            with rasterio.open("/vsicurl/" + worldcover_url) as src:
                window = from_bounds(min_lng, min_lat, max_lng, max_lat, src.transform)
                pixels = src.read(1, window=window)
                transform = src.window_transform(window)
        with rasterio.open(path, "w", driver="GTiff", height=pixels.shape[0], width=pixels.shape[1],
                           count=1, dtype=pixels.dtype, crs="EPSG:4326", transform=transform,
                           compress="deflate") as out:
            out.write(pixels, 1)
    with rasterio.open(path) as src:
        return src.read(1), src.transform


# quadkey = id of a map square, used to read only the noida part of the ookla file
def quadkey(lat, lng, zoom):
    n = 2 ** zoom
    x = int((lng + 180) / 360 * n)
    s = math.sin(math.radians(lat))
    y = int((0.5 - math.log((1 + s) / (1 - s)) / (4 * math.pi)) * n)
    key = ""
    for i in range(zoom, 0, -1):
        digit = 0
        if x & (1 << (i - 1)):
            digit += 1
        if y & (1 << (i - 1)):
            digit += 2
        key += str(digit)
    return key


def latest_ookla_quarter():
    # newest quarter which is published (checks back from today)
    year = time.localtime().tm_year
    for y in range(year, year - 3, -1):
        for q in (4, 3, 2, 1):
            url = ookla_url.format(kind="mobile", year=y, q=q, month=f"{(q - 1) * 3 + 1:02d}")
            try:
                if requests.head(url, timeout=20).status_code == 200:
                    return y, q
            except Exception:
                pass
    raise SystemExit("could not find ookla data")


def download_ookla():
    path = os.path.join(data_folder, "ookla_noida.csv")
    if not os.path.exists(path):
        year, q = latest_ookla_quarter()
        print("downloading Ookla internet speeds", year, "Q" + str(q), "(noida part only) ...")
        prefixes = set()
        for lat in (min_lat, max_lat):
            for lng in (min_lng, max_lng):
                prefixes.add(quadkey(lat, lng, 10))
        where = " OR ".join(f"(quadkey >= '{p}' AND quadkey < '{p}4')" for p in sorted(prefixes))
        con = duckdb.connect()
        con.execute("INSTALL httpfs; LOAD httpfs;")
        parts = []
        for kind in ("mobile", "fixed"):
            url = ookla_url.format(kind=kind, year=year, q=q, month=f"{(q - 1) * 3 + 1:02d}")
            parts.append(f"""SELECT '{kind}' AS kind, {year} AS year, {q} AS quarter, tile_x, tile_y,
                avg_d_kbps, avg_u_kbps, avg_lat_ms, tests FROM read_parquet('{url}')
                WHERE ({where}) AND tile_x BETWEEN {min_lng} AND {max_lng}
                AND tile_y BETWEEN {min_lat} AND {max_lat}""")
        con.execute("COPY (" + " UNION ALL ".join(parts) + f") TO '{path.replace(os.sep, '/')}' (HEADER)")
    tiles = []
    with open(path, encoding="utf-8") as f:
        for row in csv.DictReader(f):
            tiles.append(row)
    return tiles


# ---------------------------------------------------------------------------
# 2. what kind of facility is an OSM place
# ---------------------------------------------------------------------------

labels = {
    "metro_station": "metro station",
    "bus_stop": "bus stop",
    "fuel": "fuel station",
    "ev_charging": "EV charging point",
    "parking": "parking",
    "hospital": "hospital",
    "clinic": "clinic / doctor",
    "pharmacy": "pharmacy",
    "school": "school",
    "college": "college / university",
    "library": "library",
    "toilet": "public toilet",
    "waste": "waste / recycling point",
    "sewage_plant": "sewage treatment plant",
    "water_facility": "water tank / water works",
    "drinking_water": "drinking water point",
    "police": "police station",
    "fire_station": "fire station",
    "substation": "power substation",
    "telecom_mast": "telecom tower",
    "park": "park / garden",
    "sports": "sports facility",
    "playground": "playground",
    "culture": "cinema / theatre / community centre",
    "worship": "place of worship",
    "tourism": "tourist place / museum",
    "hotel": "hotel",
    "mall": "shopping mall",
    "government": "government office / court",
    "post_office": "post office",
    "bank": "bank",
    "atm": "ATM",
    "factory": "factory / works",
}


def facility_types(tags):
    amenity = tags.get("amenity", "")
    healthcare = tags.get("healthcare", "")
    leisure = tags.get("leisure", "")
    man_made = tags.get("man_made", "")
    tourism = tags.get("tourism", "")
    text = (tags.get("name", "") + " " + tags.get("network", "") + " " + tags.get("operator", "")).lower()
    found = []

    is_station = tags.get("railway") in ("station", "halt") or tags.get("public_transport") == "station"
    if is_station and (tags.get("station") in ("subway", "light_rail") or "metro" in text
                       or "nmrc" in text or "dmrc" in text):
        found.append("metro_station")
    if tags.get("highway") == "bus_stop" or amenity == "bus_station":
        found.append("bus_stop")
    if amenity == "fuel":
        found.append("fuel")
    if amenity == "charging_station":
        found.append("ev_charging")
    if amenity == "parking":
        found.append("parking")

    if amenity == "hospital" or healthcare == "hospital":
        found.append("hospital")
    elif amenity in ("clinic", "doctors", "dentist") or healthcare in ("clinic", "doctor", "dentist", "centre", "laboratory"):
        found.append("clinic")
    if amenity == "pharmacy" or healthcare == "pharmacy":
        found.append("pharmacy")

    if amenity in ("school", "kindergarten"):
        found.append("school")
    if amenity in ("college", "university"):
        found.append("college")
    if amenity == "library":
        found.append("library")

    if amenity == "toilets":
        found.append("toilet")
    if amenity in ("waste_disposal", "recycling", "waste_transfer_station"):
        found.append("waste")
    if man_made == "wastewater_plant":
        found.append("sewage_plant")
    if man_made in ("water_tower", "water_works", "reservoir_covered"):
        found.append("water_facility")
    if amenity in ("drinking_water", "water_point"):
        found.append("drinking_water")

    if amenity == "police":
        found.append("police")
    if amenity == "fire_station":
        found.append("fire_station")
    if tags.get("power") in ("substation", "plant"):
        found.append("substation")
    if man_made in ("mast", "telecom") or "telecom" in tags:
        found.append("telecom_mast")

    if leisure in ("park", "garden"):
        found.append("park")
    if leisure in ("sports_centre", "stadium", "pitch", "swimming_pool", "fitness_centre", "track"):
        found.append("sports")
    if leisure == "playground":
        found.append("playground")

    if amenity in ("cinema", "theatre", "arts_centre", "community_centre"):
        found.append("culture")
    if amenity == "place_of_worship":
        found.append("worship")
    if tourism in ("attraction", "museum", "gallery", "theme_park", "zoo", "viewpoint"):
        found.append("tourism")
    if tourism in ("hotel", "guest_house", "hostel", "motel"):
        found.append("hotel")
    if tags.get("shop") == "mall":
        found.append("mall")

    if tags.get("office") in ("government", "administrative") or amenity in ("townhall", "courthouse"):
        found.append("government")
    if amenity == "post_office":
        found.append("post_office")
    if amenity == "bank":
        found.append("bank")
    if amenity == "atm" or tags.get("atm") == "yes":
        found.append("atm")
    if man_made == "works" or tags.get("building") == "industrial":
        found.append("factory")
    return found


# skip things that are only planned, being built or closed (like proposed metro stations)
def not_open_yet(tags):
    for key in tags:
        if key.startswith(("proposed", "construction", "disused", "abandoned", "demolished")):
            return True
    for key in ("railway", "amenity", "highway", "building", "leisure"):
        if tags.get(key) in ("proposed", "construction", "disused", "abandoned"):
            return True
    return False


def load_facilities(places, shapes):
    facilities = {key: [] for key in labels}   # key -> list of (geometry in metres, name)
    for e in places["elements"]:
        tags = e.get("tags", {})
        if "lat" in e:
            lat, lng = e["lat"], e["lon"]
        elif "center" in e:
            lat, lng = e["center"]["lat"], e["center"]["lon"]
        else:
            continue
        if not_open_yet(tags):
            continue
        point = fn.to_metres(Point(lng, lat))
        name = tags.get("name:en") or tags.get("name") or ""
        for key in facility_types(tags):
            facilities[key].append((point, name))

    # parks as shapes too, so a big park counts from its edge and not only its centre
    for geom, tags in shapes:
        if tags.get("leisure") in ("park", "garden") and geom.geom_type in ("Polygon", "MultiPolygon"):
            facilities["park"].append((geom, tags.get("name", "")))
    return facilities


# ---------------------------------------------------------------------------
# 3. shapes from overpass (ways and relations with geometry)
# ---------------------------------------------------------------------------

def to_line(coords):
    return fn.to_metres(LineString([(c["lon"], c["lat"]) for c in coords]))


def load_shapes(data):
    shapes = []   # (geometry in metres, tags)
    for e in data["elements"]:
        tags = e.get("tags", {})
        try:
            if e["type"] == "way" and len(e.get("geometry", [])) >= 2:
                coords = [(c["lon"], c["lat"]) for c in e["geometry"]]
                closed = coords[0] == coords[-1] and len(coords) >= 4
                if closed and ("landuse" in tags or "leisure" in tags or "natural" in tags):
                    geom = fn.to_metres(Polygon(coords))
                else:
                    geom = fn.to_metres(LineString(coords))
            elif e["type"] == "relation":
                # multipolygon: join the outer ways into polygons
                lines = [to_line(m["geometry"]) for m in e.get("members", [])
                         if m.get("role") == "outer" and len(m.get("geometry", [])) >= 2]
                polygons = list(polygonize(shapely.unary_union(lines)))
                if not polygons:
                    continue
                geom = shapely.unary_union(polygons)
            else:
                continue
        except Exception:
            continue
        if not geom.is_valid:
            geom = shapely.make_valid(geom)
        shapes.append((geom, tags))
    return shapes


# ---------------------------------------------------------------------------
# 4. measurements for one sector
# ---------------------------------------------------------------------------

def sample_points(polygon):
    # points every 150 m inside the sector, to measure the average distance for people living there
    x0, y0, x1, y1 = polygon.bounds
    xs, ys = np.meshgrid(np.arange(x0 + sample_step / 2, x1, sample_step),
                         np.arange(y0 + sample_step / 2, y1, sample_step))
    points = shapely.points(xs.ravel(), ys.ravel())
    points = points[shapely.contains(polygon, points)]
    if len(points) == 0:
        points = np.array([polygon.point_on_surface()])
    return points


# facilities = {"hospital": [(shape, name), ...], ...}
# trees = {"hospital": STRtree of the shapes, ...}  (STRtree makes "find nearest" fast)
def make_trees(facilities):
    trees = {}
    for key in facilities:
        if len(facilities[key]) > 0:
            trees[key] = STRtree([shape for shape, name in facilities[key]])
    return trees


# average distance (km) from the sample points of a sector to the nearest facility
def average_distance_km(key, points, trees):
    if key not in trees:
        return None
    idx, dist = trees[key].query_nearest(points, return_distance=True, all_matches=False)
    return float(np.mean(dist)) / 1000


# facilities inside an area, list of (shape, name)
def facilities_inside(key, area, facilities, trees):
    if key not in trees:
        return []
    found = []
    for i in trees[key].query(area, predicate="intersects"):
        found.append(facilities[key][i])
    return found


# facilities per km2 in the sector + 500 m around it
def per_km2(key, polygon, facilities, trees):
    area = polygon.buffer(nearby)
    return len(facilities_inside(key, area, facilities, trees)) / (area.area / 1000000)


# nearest facility to the sector: (name, km from the sector edge)
def nearest(key, polygon, facilities, trees):
    if key not in trees:
        return None, None
    idx, dist = trees[key].query_nearest(polygon, return_distance=True, all_matches=False)
    return facilities[key][int(idx[0])][1], float(dist[0]) / 1000


def land_cover_shares(polygon_degrees, pixels, transform):
    # % of the sector area in each ESA WorldCover class
    x0, y0, x1, y1 = polygon_degrees.bounds
    window = from_bounds(x0, y0, x1, y1, transform).round_offsets().round_lengths()
    r0 = max(int(window.row_off), 0)
    c0 = max(int(window.col_off), 0)
    part = pixels[r0:r0 + int(window.height) + 1, c0:c0 + int(window.width) + 1]
    part_transform = rasterio.windows.transform(rasterio.windows.Window(c0, r0, part.shape[1], part.shape[0]), transform)
    outside = geometry_mask([polygon_degrees], out_shape=part.shape, transform=part_transform)
    values = part[~outside]
    if len(values) == 0:
        return {}
    classes = {"trees": 10, "shrub": 20, "grass": 30, "cropland": 40, "built_up": 50,
               "bare": 60, "water": 80, "wetland": 90}
    return {name: float(np.mean(values == code)) * 100 for name, code in classes.items()}


def osm_land_share(polygon, union):
    if union is None or union.is_empty:
        return 0.0
    return polygon.intersection(union).area / polygon.area * 100


def internet(polygon, tiles, kind):
    # tests-weighted average of ookla squares whose centre is in the sector (or within 300 m)
    area = polygon.buffer(300)
    down = 0
    latency = 0
    tests = 0
    for t in tiles[kind]:
        if area.contains(t["point"]):
            down += t["down"] * t["tests"]
            latency += t["latency"] * t["tests"]
            tests += t["tests"]
    if tests == 0:
        return None, None, 0
    return down / tests, latency / tests, tests


# ---------------------------------------------------------------------------
# 5. categories and how they are scored
# ---------------------------------------------------------------------------
# kind:   access  = average distance (km) to nearest facility, lower is better
#         density = facilities per km2 (sector + 500 m around), higher is better
#         percent = % of sector area, higher is better
#         value   = number (speed etc), higher is better
#         low     = number where lower is better (latency)

categories = {
    "mobility_transport": {
        "measures": [
            ("access", "metro_station", 0.8, 3.0, "Metro station is far: {v:.1f} km away on average"),
            ("density", "bus_stop", 4, 0.5, "Few bus stops: {v:.1f} per km2"),
            ("value", "road_km_per_km2", 25, 8, "Thin road network: {v:.1f} km of road per km2"),
            ("access", "major_road", 0.4, 1.5, "Main road is far: {v:.1f} km away on average"),
            ("access", "fuel", 1.0, 3.0, "Fuel station is far: {v:.1f} km away on average"),
        ],
        "show": ["metro_station", "bus_stop", "fuel", "ev_charging", "parking"],
        "sources": ["openstreetmap"],
        "confidence": "medium",
        "note": "Traffic congestion is not included (needs a traffic API such as TomTom or Google Routes).",
    },
    "healthcare": {
        "measures": [
            ("access", "hospital", 1.5, 5.0, "Hospital is far: {v:.1f} km away on average"),
            ("access", "clinic", 0.7, 3.0, "Clinic / doctor is far: {v:.1f} km away on average"),
            ("access", "pharmacy", 0.5, 2.5, "Pharmacy is far: {v:.1f} km away on average"),
        ],
        "show": ["hospital", "clinic", "pharmacy"],
        "sources": ["openstreetmap"],
        "confidence": "medium",
        "note": "OpenStreetMap misses some clinics and pharmacies; Google Places would be more complete.",
    },
    "education": {
        "measures": [
            ("access", "school", 0.7, 3.0, "School is far: {v:.1f} km away on average"),
            ("access", "college", 2.0, 8.0, "College / university is far: {v:.1f} km away on average"),
            ("access", "library", 2.0, 8.0, "Library is far: {v:.1f} km away on average"),
        ],
        "show": ["school", "college", "library"],
        "sources": ["openstreetmap"],
        "confidence": "medium",
        "note": "",
    },
    "sanitation_sewage": {
        "measures": [
            ("access", "toilet", 1.0, 4.0, "Public toilet is far: {v:.1f} km away on average"),
            ("access", "waste", 1.0, 4.0, "Waste / recycling point is far: {v:.1f} km away on average"),
            ("access", "sewage_plant", 4.0, 12.0, "Sewage treatment plant is far: {v:.1f} km away on average"),
        ],
        "show": ["toilet", "waste", "sewage_plant"],
        "sources": ["openstreetmap"],
        "confidence": "low",
        "note": "Sewer connections and drain quality are not in free data (needs Noida Authority data).",
    },
    "water_supply": {
        "measures": [
            ("access", "water_facility", 1.5, 5.0, "Water tank / water works is far: {v:.1f} km away on average"),
            ("access", "drinking_water", 1.0, 4.0, "Public drinking water point is far: {v:.1f} km away on average"),
        ],
        "show": ["water_facility", "drinking_water"],
        "sources": ["openstreetmap"],
        "confidence": "low",
        "note": "Supply hours and water quality are not in free data (needs Noida Authority Jal department data).",
    },
    "safety_police": {
        "measures": [
            ("access", "police", 1.5, 5.0, "Police station is far: {v:.1f} km away on average"),
            ("access", "fire_station", 2.5, 8.0, "Fire station is far: {v:.1f} km away on average"),
        ],
        "show": ["police", "fire_station"],
        "sources": ["openstreetmap"],
        "confidence": "low",
        "note": "Crime numbers are not published per sector (needs UP Police data).",
    },
    "electricity_power": {
        "measures": [
            ("access", "substation", 1.0, 4.0, "Power substation is far: {v:.1f} km away on average"),
            ("percent", "built_up", 60, 15, "Little built-up area served: {v:.0f}% built up"),
        ],
        "show": ["substation"],
        "sources": ["openstreetmap", "esa_worldcover"],
        "confidence": "low",
        "note": "Power cuts and supply hours are not in free data (needs UPPCL data).",
    },
    "telecom_digital": {
        "measures": [
            ("value", "mobile_mbps", 150, 30, "Slow mobile internet: {v:.0f} Mbps average download"),
            ("value", "fixed_mbps", 200, 30, "Slow home internet: {v:.0f} Mbps average download"),
            ("low", "mobile_latency_ms", 25, 80, "High mobile latency: {v:.0f} ms"),
        ],
        "show": ["telecom_mast"],
        "sources": ["ookla_open_data", "openstreetmap"],
        "confidence": "high",
        "note": "",
    },
    "housing_residential": {
        "measures": [
            ("percent", "built_up", 70, 20, "Mostly undeveloped land: {v:.0f}% built up"),
            ("percent", "residential_landuse", 60, 10, "Little residential area: {v:.0f}% of the sector"),
            ("access", "park", 0.3, 1.5, "Park is far from homes: {v:.1f} km away on average"),
        ],
        "show": [],
        "sources": ["esa_worldcover", "openstreetmap"],
        "confidence": "medium",
        "note": "Housing prices and occupancy are not in free data.",
    },
    "industry_manufacturing": {
        "measures": [
            # only land use is scored: OSM maps the industrial areas well but very few single factories
            ("percent", "industrial_landuse", 50, 0, "Little or no industrial area: {v:.0f}% of the sector"),
        ],
        "show": ["factory"],
        "sources": ["openstreetmap"],
        "confidence": "medium",
        "note": "A low score means the sector is not an industrial area, which is normal for residential sectors.",
    },
    "environment_ecology": {
        "measures": [
            ("percent", "green_cover", 35, 5, "Low green cover: {v:.0f}% trees, grass or shrubs"),
            ("percent", "park_area", 12, 1, "Little park area: {v:.0f}% of the sector"),
            ("access", "park", 0.3, 1.5, "Park is far: {v:.1f} km away on average"),
        ],
        "show": ["park"],
        "sources": ["esa_worldcover", "openstreetmap"],
        "confidence": "high",
        "note": "Air quality is not included (OpenAQ has a free key but only a few stations in Noida).",
    },
    "sports_recreation": {
        "measures": [
            ("access", "sports", 0.8, 3.0, "Sports facility is far: {v:.1f} km away on average"),
            ("access", "park", 0.3, 1.5, "Park is far: {v:.1f} km away on average"),
            ("access", "playground", 0.8, 3.0, "Playground is far: {v:.1f} km away on average"),
        ],
        "show": ["sports", "park", "playground"],
        "sources": ["openstreetmap"],
        "confidence": "medium",
        "note": "",
    },
    "tourism_culture": {
        "measures": [
            ("access", "culture", 1.5, 5.0, "Cinema / theatre / community centre is far: {v:.1f} km away on average"),
            ("access", "mall", 2.0, 6.0, "Shopping mall is far: {v:.1f} km away on average"),
            ("access", "tourism", 2.0, 6.0, "Tourist place / museum is far: {v:.1f} km away on average"),
            ("access", "hotel", 1.5, 5.0, "Hotel is far: {v:.1f} km away on average"),
        ],
        "show": ["tourism", "culture", "mall", "hotel", "worship"],
        "sources": ["openstreetmap"],
        "confidence": "medium",
        "note": "",
    },
    "agriculture_rural": {
        "measures": [
            ("percent", "cropland", 50, 0, "Little farmland: {v:.0f}% cropland"),
            ("percent", "farmland_landuse", 40, 0, "Little mapped farmland: {v:.0f}% of the sector"),
        ],
        "show": [],
        "sources": ["esa_worldcover", "openstreetmap"],
        "confidence": "high",
        "note": "A low score is normal for city sectors; it means little farming, not a problem.",
    },
    "government_admin": {
        "measures": [
            ("access", "government", 1.5, 6.0, "Government office is far: {v:.1f} km away on average"),
            ("access", "post_office", 1.0, 4.0, "Post office is far: {v:.1f} km away on average"),
        ],
        "show": ["government", "post_office"],
        "sources": ["openstreetmap"],
        "confidence": "low",
        "note": "Few government offices are mapped in OpenStreetMap.",
    },
    "financial_banking": {
        "measures": [
            ("access", "bank", 0.7, 3.0, "Bank is far: {v:.1f} km away on average"),
            ("access", "atm", 0.5, 2.5, "ATM is far: {v:.1f} km away on average"),
            ("density", "bank_atm", 3, 0.2, "Few banks / ATMs: {v:.1f} per km2"),
        ],
        "show": ["bank", "atm"],
        "sources": ["openstreetmap"],
        "confidence": "medium",
        "note": "OpenStreetMap misses many ATMs; Google Places would be more complete.",
    },
}


# measurement value -> 0..1 (good value gives 1, poor value gives 0)
def to_unit(kind, value, good, poor):
    if value == None:
        return None
    if kind in ("access", "low"):
        if value <= good:
            return 1.0
        if value >= poor:
            return 0.0
        return (poor - value) / (poor - good)
    if value >= good:
        return 1.0
    if value <= poor:
        return 0.0
    return (value - poor) / (good - poor)


# "3 x hospital: Fortis Hospital, Kailash Hospital" (max 5 names)
def describe_inside(key, items):
    names = sorted(set(name for shape, name in items if name))
    text = str(len(items)) + " x " + labels[key] + " in the sector"
    if names:
        text += ": " + ", ".join(names[:5])
        if len(names) > 5:
            text += " and " + str(len(names) - 5) + " more"
    return text


# "Nearest hospital: Fortis Hospital, 1.2 km from the sector"
def describe_nearest(key, name, km):
    if km < 0.05:
        where = "just at the sector edge"
    else:
        where = str(round(km, 1)) + " km from the sector"
    if name:
        return "Nearest " + labels[key] + ": " + name + ", " + where
    return "Nearest " + labels[key] + " (no name on map): " + where


# ---------------------------------------------------------------------------
# 6. main
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    if not os.path.exists(data_folder):
        os.makedirs(data_folder)

    records_file = os.path.join(output_folder, "all_sectors.json")
    if not os.path.exists(records_file):
        raise SystemExit("run find_neighbours.py first")
    with open(records_file, encoding="utf-8") as f:
        records = json.load(f)

    sectors, plan_area = fn.load_sectors()
    places = overpass(places_query, "osm_places.json")
    shapes = load_shapes(download_shapes())
    pixels, transform = download_worldcover()
    ookla = download_ookla()
    print("loaded", len(places["elements"]), "OSM places,", len(shapes), "OSM shapes,", len(ookla), "Ookla squares")

    facilities = load_facilities(places, shapes)
    facilities["bank_atm"] = facilities["bank"] + facilities["atm"]
    labels["bank_atm"] = "bank / ATM"

    # roads
    roads = [g for g, t in shapes if "highway" in t and g.geom_type == "LineString"]
    major = [(g, "") for g, t in shapes if t.get("highway") in ("motorway", "trunk", "primary", "secondary")]
    facilities["major_road"] = major
    labels["major_road"] = "main road"
    road_tree = STRtree(roads)
    trees = make_trees(facilities)

    # land use from OSM
    def union_of(test):
        parts = [g for g, t in shapes if g.geom_type in ("Polygon", "MultiPolygon") and test(t)]
        return shapely.unary_union(parts) if parts else None

    residential = union_of(lambda t: t.get("landuse") == "residential")
    industrial = union_of(lambda t: t.get("landuse") == "industrial")
    farmland = union_of(lambda t: t.get("landuse") in ("farmland", "farmyard", "orchard"))
    parks = union_of(lambda t: t.get("leisure") in ("park", "garden"))

    # internet squares
    tiles = {"mobile": [], "fixed": []}
    for row in ookla:
        tiles[row["kind"]].append({
            "point": fn.to_metres(Point(float(row["tile_x"]), float(row["tile_y"]))),
            "down": int(row["avg_d_kbps"]) / 1000,
            "latency": int(row["avg_lat_ms"]),
            "tests": int(row["tests"]),
        })
    ookla_period = ookla[0]["year"] + " Q" + ookla[0]["quarter"] if ookla else "none"

    score_rows = []
    for record in records:
        name = record["sector_name"]
        polygon = sectors[name]
        points = sample_points(polygon)
        area_km2 = polygon.area / 1000000

        cover = land_cover_shares(fn.to_degrees(polygon), pixels, transform)
        # roads inside the sector + the roads on its border (border roads run in the gap
        # between sectors, so we look 30 m outside the sector too)
        road_area = polygon.buffer(30)
        road_km = 0
        for i in road_tree.query(road_area):
            road_km += road_area.intersection(roads[i]).length / 1000
        mobile_mbps, mobile_latency, mobile_tests = internet(polygon, tiles, "mobile")
        fixed_mbps, fixed_latency, fixed_tests = internet(polygon, tiles, "fixed")

        # all raw measurements for this sector
        values = {
            "road_km_per_km2": road_km / (road_area.area / 1000000),
            "built_up": cover.get("built_up"),
            "green_cover": None if not cover else cover["trees"] + cover["grass"] + cover["shrub"],
            "cropland": cover.get("cropland"),
            "residential_landuse": osm_land_share(polygon, residential),
            "industrial_landuse": osm_land_share(polygon, industrial),
            "farmland_landuse": osm_land_share(polygon, farmland),
            "park_area": osm_land_share(polygon, parks),
            "mobile_mbps": mobile_mbps,
            "fixed_mbps": fixed_mbps,
            "mobile_latency_ms": mobile_latency,
        }

        assessment = {}
        row = {"sector_name": name}
        for category, setup in categories.items():
            evidence = {}
            units = []
            gaps = []
            for kind, key, good, poor, gap_text in setup["measures"]:
                if kind == "access":
                    value = average_distance_km(key, points, trees)
                    evidence[key + "_avg_km"] = None if value == None else round(value, 2)
                elif kind == "density":
                    value = per_km2(key, polygon, facilities, trees)
                    evidence[key + "_per_km2"] = round(value, 2)
                else:
                    value = values[key]
                    unit = {"percent": "_pct", "value": "", "low": ""}[kind]
                    evidence[key + unit] = None if value == None else round(value, 1)
                u = to_unit(kind, value, good, poor)
                if u == None:
                    continue
                units.append(u)
                if u < 0.4:
                    gaps.append(gap_text.format(v=value))

            # what is there: facilities inside the sector, else the nearest one
            available = []
            for key in setup["show"]:
                inside = facilities_inside(key, polygon, facilities, trees)
                if len(inside) > 0:
                    available.append(describe_inside(key, inside))
                    continue
                nearest_name, km = nearest(key, polygon, facilities, trees)
                if km != None and km <= 3:
                    available.append(describe_nearest(key, nearest_name, km))
                else:
                    gaps.append("No " + labels[key] + " found within 3 km of the sector")
            if category == "mobility_transport":
                available.append("Road network: " + str(round(values["road_km_per_km2"], 1)) + " km of road per km2")
            if category == "telecom_digital":
                if mobile_mbps != None:
                    available.append("Mobile internet: " + str(round(mobile_mbps)) + " Mbps average download (" +
                                     str(mobile_tests) + " speed tests, " + ookla_period + ")")
                if fixed_mbps != None:
                    available.append("Home internet: " + str(round(fixed_mbps)) + " Mbps average download (" +
                                     str(fixed_tests) + " speed tests, " + ookla_period + ")")
            if category in ("environment_ecology", "housing_residential", "agriculture_rural") and cover:
                available.append("Land cover: " + str(round(cover["built_up"])) + "% built up, " +
                                 str(round(cover["trees"] + cover["grass"] + cover["shrub"])) + "% green, " +
                                 str(round(cover["cropland"])) + "% cropland, " +
                                 str(round(cover["water"] + cover["wetland"])) + "% water")

            confidence = setup["confidence"]
            if units:
                score = round(1 + 9 * sum(units) / len(units))
            else:
                score = None
                confidence = "no data"
            if category == "telecom_digital" and mobile_tests + fixed_tests < 20 and units:
                confidence = "medium"  # few speed tests in this sector

            assessment[category] = {
                "score": score,
                "available_infrastructure": available,
                "gaps": gaps,
                "evidence": evidence,
                "confidence": confidence,
                "sources": setup["sources"],
            }
            if setup["note"]:
                assessment[category]["note"] = setup["note"]
            row[category] = score

        record["infrastructure_assessment"] = assessment
        score_rows.append(row)

    # save
    fn.save_json(records_file, records)
    for record in records:
        fn.save_json(os.path.join(output_folder, record["sector_name"].replace(" ", "_") + ".json"), record)
    with open(os.path.join(output_folder, "infrastructure_scores.csv"), "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=["sector_name"] + list(categories), lineterminator="\n")
        writer.writeheader()
        writer.writerows(score_rows)

    print("done:", len(records), "sectors scored in", len(categories), "categories")
    print("saved output/all_sectors.json, output/Sector_X.json and output/infrastructure_scores.csv")
