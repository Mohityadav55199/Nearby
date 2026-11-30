# Nearby search pipeline
# user query -> find sector in text -> get nearby sectors -> search in them
#
# nearby sectors come from output/all_sectors.json (made by find_neighbours.py)
# if sector is not in our data then we get its location from google places api
# and take the closest sectors using centroid distance
#
# need GOOGLE_API_KEY in environment variables for the google part

import json
import math
import os
import re
import requests

# path of json file (so it works even if we import from another folder)
current_folder = os.path.dirname(os.path.abspath(__file__))
data_file = os.path.join(current_folder, "output", "all_sectors.json")

GOOGLE_API_KEY = os.environ.get("GOOGLE_API_KEY")

# load data
f = open(data_file, encoding="utf-8")
data = json.load(f)
f.close()

neighbours_data = {}  # "Sector 150" : ["Sector 149", ...]
centroids = {}        # "Sector 150" : (lat, lng)
for item in data:
    name = item["sector_name"]
    neighbours_data[name] = item["neighborhood_sectors"]
    centroids[name] = (item["centroid"]["lat"], item["centroid"]["lng"])

# save google results here so we dont call api again for same sector
google_cache = {}


# get sector name from user query
# eg "flat in sector-93 a" gives "Sector 93A", "sec 18 market" gives "Sector 18"
def find_sector(query):
    m = re.search(r"\bsec(?:tor)?[\s\-]*(\d+)\s*([a-z])?\b", query, re.IGNORECASE)
    if m == None:
        return None

    number = m.group(1)
    letter = m.group(2)
    if letter == None:
        letter = ""
    letter = letter.upper()

    # check with letter first then without letter
    if "Sector " + number + letter in neighbours_data:
        return "Sector " + number + letter
    if "Sector " + number in neighbours_data:
        return "Sector " + number

    # not in our data, but google may still find it
    return "Sector " + number + letter


# distance in km between 2 points (lat, lng)
# simple formula, ok for small distances like inside noida
def distance_km(p1, p2):
    x = (p2[1] - p1[1]) * 111 * math.cos(math.radians(p1[0]))
    y = (p2[0] - p1[0]) * 111
    return math.sqrt(x * x + y * y)


# get lat lng of sector from google places api
def get_location_from_google(sector):
    if sector in google_cache:
        return google_cache[sector]

    if GOOGLE_API_KEY == None:
        print("GOOGLE_API_KEY not set, cant search", sector)
        return None

    url = "https://places.googleapis.com/v1/places:searchText"
    headers = {
        "X-Goog-Api-Key": GOOGLE_API_KEY,
        "X-Goog-FieldMask": "places.formattedAddress,places.location"
    }
    body = {"textQuery": sector + ", Noida, Uttar Pradesh"}

    response = requests.post(url, headers=headers, json=body, timeout=10)
    places = response.json().get("places", [])

    location = None
    if len(places) > 0:
        place = places[0]
        address = place.get("formattedAddress", "")
        number = re.search(r"\d+", sector).group()
        # check google gave the correct sector and not some random place
        if number in address and "Noida" in address:
            location = (place["location"]["latitude"], place["location"]["longitude"])

    google_cache[sector] = location
    return location


# for sectors not in our data, find 5 closest sectors using google location
def get_nearby_from_google(sector):
    location = get_location_from_google(sector)
    if location == None:
        return []

    distances = []
    for name in centroids:
        distances.append((distance_km(location, centroids[name]), name))
    distances.sort()

    nearby = []
    for d, name in distances[:5]:
        nearby.append(name)
    return nearby


# get nearby sectors
# levels = 1 means only direct neighbours
# levels = 2 means neighbours + their neighbours
def get_nearby_sectors(sector, levels=1):
    if sector in neighbours_data:
        first = neighbours_data[sector]
    else:
        first = get_nearby_from_google(sector)

    result = list(first)
    visited = [sector] + list(first)
    current = list(first)

    for i in range(levels - 1):
        next_list = []
        for s in current:
            for n in neighbours_data.get(s, []):
                if n not in visited:
                    visited.append(n)
                    next_list.append(n)
        result = result + next_list
        current = next_list

    return result


# main pipeline
# search_function is our own function which takes sector name and returns list of results
# first search in the sector, if results are less then search in nearby sectors also
def search_nearby(query, search_function, min_results=5, max_levels=2):
    sector = find_sector(query)
    if sector == None:
        return {"sector": None, "searched_sectors": [], "results": []}

    searched = [sector]
    results = list(search_function(sector))

    level = 1
    while len(results) < min_results and level <= max_levels:
        for s in get_nearby_sectors(sector, level):
            if s not in searched:
                searched.append(s)
                results = results + list(search_function(s))
        level = level + 1

    return {"sector": sector, "searched_sectors": searched, "results": results}


# testing
if __name__ == "__main__":
    # dummy data for testing, replace with real database search
    test_data = {
        "Sector 150": ["Flat A in 150"],
        "Sector 149": ["Flat B in 149"],
        "Sector 152": ["Flat C in 152", "Flat D in 152"],
        "Sector 151": ["Flat E in 151"]
    }

    def test_search(sector_name):
        return test_data.get(sector_name, [])

    query = "2 BHK flat near sector-150 noida"
    print("query:", query)
    print("sector:", find_sector(query))
    print("nearby:", get_nearby_sectors("Sector 150"))
    print("search result:", search_nearby(query, test_search, min_results=4))

    # sector 103 is not in our data so this uses google
    print("nearby sector 103:", get_nearby_sectors("Sector 103"))
