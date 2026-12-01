# Nearby search pipeline
# user query -> find sector in text -> get nearby sectors -> search in them
#
# nearby sectors come from output/all_sectors.json (made by find_neighbours.py)
# if sector is not in our data then we get its location from google places api
# and take the closest sectors to that location
#
# need GOOGLE_API_KEY in environment variables for the google part

import json
import math
import os
import re

import requests
import shapely
from shapely.geometry import shape
from shapely.strtree import STRtree

# path of json files (so it works even if we import from another folder)
current_folder = os.path.dirname(os.path.abspath(__file__))
data_file = os.path.join(current_folder, "output", "all_sectors.json")
polygons_file = os.path.join(current_folder, "output", "sector_polygons.geojson")

GOOGLE_API_KEY = os.environ.get("GOOGLE_API_KEY")
GOOGLE_URL = "https://places.googleapis.com/v1/places:searchText"

noida_box = (77.20, 28.30, 77.65, 28.75)  # min lng, min lat, max lng, max lat

# same flat projection as find_neighbours.py (lat/lng -> metres)
lat0 = 28.525
lng0 = 77.395
kx = 111320 * math.cos(math.radians(lat0))
ky = 110574

# load data
with open(data_file, encoding="utf-8") as f:
    data = json.load(f)

neighbours_data = {}  # "Sector 150" : ["Sector 149", ...]
centroids = {}        # "Sector 150" : (lat, lng)
for item in data:
    name = item["sector_name"]
    neighbours_data[name] = item["neighborhood_sectors"]
    centroids[name] = (item["centroid"]["lat"], item["centroid"]["lng"])

# load polygons, used to find which sector a location is in and the closest sectors.
# closest by boundary is much better than closest by centroid because sector
# sizes are very different (closest centroid is wrong for 21% of locations)
polygon_names = []
polygons = []
polygon_tree = None
if os.path.exists(polygons_file):
    with open(polygons_file, encoding="utf-8") as f:
        for feature in json.load(f)["features"]:
            polygon = shape(feature["geometry"])
            polygon_names.append(feature["properties"]["sector_name"])
            polygons.append(shapely.transform(polygon, lambda c: (c - [lng0, lat0]) * [kx, ky]))
    polygon_tree = STRtree(polygons)
else:
    print("sector_polygons.geojson not found, using centroid distance (less accurate)")

# save google results here so we dont call api again for same sector
google_cache = {}


# get sector name from user query
# "flat in sector-93 a" -> "Sector 93A", "sec 18 market" -> "Sector 18", "sector150" -> "Sector 150"
def find_sector(query):
    if not query:
        return None
    m = re.search(r"\bsec(?:tor|t)?\.?[\s\-]*(\d{1,3})(?:[\s\-]*([a-z]))?(?![a-z0-9])", query, re.IGNORECASE)
    if m == None:
        return None

    number = str(int(m.group(1)))
    letter = (m.group(2) or "").upper()

    # check with letter first then without letter ("sector 18 b block" -> Sector 18)
    if "Sector " + number + letter in neighbours_data:
        return "Sector " + number + letter
    if "Sector " + number in neighbours_data:
        return "Sector " + number

    # not in our data, but google may still find it
    return "Sector " + number + letter


# distance in km between 2 points (lat, lng)
def distance_km(p1, p2):
    lat1, lng1, lat2, lng2 = map(math.radians, (p1[0], p1[1], p2[0], p2[1]))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lng2 - lng1) / 2) ** 2
    return 2 * 6371 * math.asin(math.sqrt(h))


def to_point(lat, lng):
    return shapely.Point((lng - lng0) * kx, (lat - lat0) * ky)


# which sector is this location in, None if not inside any sector
def sector_at(lat, lng):
    if polygon_tree == None:
        return None
    found = polygon_tree.query(to_point(lat, lng), predicate="within")
    if len(found) == 0:
        return None
    # if 2 polygons overlap (like 16B inside 15A) take the smaller one
    best = min(found, key=lambda i: polygons[i].area)
    return polygon_names[best]


# closest sectors to a location
def nearest_sectors(lat, lng, count, skip=None):
    distances = []
    if polygon_tree != None:
        point = to_point(lat, lng)
        for i in range(len(polygons)):
            distances.append((point.distance(polygons[i]), polygon_names[i]))
    else:
        for name in centroids:
            distances.append((distance_km((lat, lng), centroids[name]), name))
    distances.sort()

    result = []
    for d, name in distances:
        if name != skip:
            result.append(name)
        if len(result) == count:
            break
    return result


# check google address is for this exact sector
# "Sector 3" should not match "Sector 30", "Sector 103" or "Sector 3A"
def address_has_sector(address, sector):
    m = re.search(r"(\d+)([A-Z]?)$", sector)
    number = m.group(1)
    letter = m.group(2)
    if letter:
        pattern = r"\bsector[\s\-]*" + number + r"\s*" + letter + r"(?![a-z0-9])"
    else:
        pattern = r"\bsector[\s\-]*" + number + r"(?![0-9])(?!\s*[a-z]\b)"
    return re.search(pattern, address, re.IGNORECASE) != None and "noida" in address.lower()


# get lat lng of sector from google places api
def get_location_from_google(sector):
    if sector in google_cache:
        return google_cache[sector]

    if GOOGLE_API_KEY == None:
        print("GOOGLE_API_KEY not set, cant search", sector)
        return None

    headers = {
        "X-Goog-Api-Key": GOOGLE_API_KEY,
        "X-Goog-FieldMask": "places.formattedAddress,places.location"
    }
    body = {"textQuery": sector + ", Noida, Uttar Pradesh"}
    try:
        response = requests.post(GOOGLE_URL, headers=headers, json=body, timeout=10)
        response.raise_for_status()
        places = response.json().get("places", [])
    except Exception as e:
        # network or api problem, dont save in cache so we try again next time
        print("google search failed for", sector, ":", e)
        return None

    location = None
    for place in places:
        if not address_has_sector(place.get("formattedAddress", ""), sector):
            continue
        lat = place["location"]["latitude"]
        lng = place["location"]["longitude"]
        # location must be inside noida
        if noida_box[1] <= lat <= noida_box[3] and noida_box[0] <= lng <= noida_box[2]:
            location = (lat, lng)
            break

    google_cache[sector] = location
    return location


# for sectors not in our data, find 5 closest sectors using google location
def get_nearby_from_google(sector):
    location = get_location_from_google(sector)
    if location == None:
        return []
    return nearest_sectors(location[0], location[1], 5, skip=sector)


# get nearby sectors, level by level
# levels = 1 means only direct neighbours
# levels = 2 means neighbours + their neighbours
# returns a list of levels: [[level 1 sectors], [level 2 sectors], ...]
def get_nearby_levels(sector, levels=1):
    if levels < 1:
        raise ValueError("levels should be 1 or more")
    if sector not in neighbours_data:
        sector = find_sector(sector) or sector  # allow "sector-150" also

    if sector in neighbours_data:
        current = list(neighbours_data[sector])
    else:
        current = get_nearby_from_google(sector)

    result = [current]
    visited = [sector] + current
    for i in range(levels - 1):
        next_level = []
        for s in current:
            for n in neighbours_data.get(s, []):
                if n not in visited:
                    visited.append(n)
                    next_level.append(n)
        if len(next_level) == 0:
            break
        result.append(next_level)
        current = next_level
    return result


# same as above but one flat list
def get_nearby_sectors(sector, levels=1):
    result = []
    for level in get_nearby_levels(sector, levels):
        result = result + level
    return result


# main pipeline
# search_function is our own function which takes sector name and returns list of results
# first search in the sector, if results are less then search the next level of nearby sectors
def search_nearby(query, search_function, min_results=5, max_levels=2):
    sector = find_sector(query)
    if sector == None:
        return {"sector": None, "searched_sectors": [], "results": []}

    searched = [sector]
    results = list(search_function(sector))

    if len(results) < min_results and max_levels >= 1:
        for level in get_nearby_levels(sector, max_levels):
            # search full level so results are not only from the first neighbour
            for s in level:
                searched.append(s)
                results = results + list(search_function(s))
            if len(results) >= min_results:
                break

    return {"sector": sector, "searched_sectors": searched, "results": results}


# testing
if __name__ == "__main__":
    # dummy data for testing, replace with real database search
    test_data = {
        "Sector 150": ["Flat A in 150"],
        "Sector 149": ["Flat B in 149"],
        "Sector 152": ["Flat C in 152", "Flat D in 152"],
    }

    def test_search(sector_name):
        return test_data.get(sector_name, [])

    query = "2 BHK flat near sector-150 noida"
    print("query:", query)
    print("sector:", find_sector(query))
    print("nearby:", get_nearby_sectors("Sector 150"))
    print("search result:", search_nearby(query, test_search, min_results=4))
    print("location 28.4273, 77.4854 is in:", sector_at(28.4273, 77.4854))

    # sector 103 is not in our data so this uses google
    print("nearby sector 103:", get_nearby_sectors("Sector 103"))
