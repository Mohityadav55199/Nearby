# Script to find neighbour sectors for all noida sectors
# input: export.geojson (sector polygons from openstreetmap)
# output: output folder with one json per sector + all_sectors.json

import json
import os
import re
from shapely.geometry import shape
from shapely.ops import unary_union

input_file = "export.geojson"
output_folder = "output"

# sectors have roads between them so polygons dont touch exactly
# so we make each polygon a little bigger before checking
# 0.001 degree = around 100m
gap = 0.001


# fix names like "Sector 140 A" or "Sector 127, Noida"
def clean_name(name):
    m = re.fullmatch(r"Sector (\d+)\s*([A-Z]?)(, Noida)?", name.strip())
    if m == None:
        return None  # not a sector (like market, office etc)
    return "Sector " + m.group(1) + m.group(2)


# used for sorting sectors in number order
def sector_number(name):
    m = re.search(r"(\d+)([A-Z]?)", name)
    return (int(m.group(1)), m.group(2))


f = open(input_file, encoding="utf-8")
data = json.load(f)
f.close()

# some sectors come more than once in the file so first collect all polygons
polygons = {}
for feature in data["features"]:
    geom_type = feature["geometry"]["type"]
    if geom_type != "Polygon" and geom_type != "MultiPolygon":
        continue

    name = clean_name(feature["properties"].get("name", ""))
    if name == None:
        continue

    if name not in polygons:
        polygons[name] = []
    polygons[name].append(shape(feature["geometry"]))

# merge duplicate polygons into one
sectors = {}
for name in polygons:
    sectors[name] = unary_union(polygons[name])

print("total sectors:", len(sectors))


result = []
for name in sectors:
    polygon = sectors[name]
    bigger_polygon = polygon.buffer(gap)

    neighbours = []
    for other in sectors:
        if other == name:
            continue
        if bigger_polygon.intersects(sectors[other]):
            neighbours.append(other)

    # if no polygon touches it then take 3 closest sectors using centroid
    if len(neighbours) == 0:
        distances = []
        for other in sectors:
            if other != name:
                d = polygon.centroid.distance(sectors[other].centroid)
                distances.append((d, other))
        distances.sort()
        for d, other in distances[:3]:
            neighbours.append(other)

    neighbours.sort(key=sector_number)

    result.append({
        "sector_name": name,
        "centroid": {
            "lat": round(polygon.centroid.y, 6),
            "lng": round(polygon.centroid.x, 6)
        },
        "neighborhood_sectors": neighbours
    })

result.sort(key=lambda x: sector_number(x["sector_name"]))


# save files
if not os.path.exists(output_folder):
    os.makedirs(output_folder)

for item in result:
    file_name = item["sector_name"].replace(" ", "_") + ".json"
    with open(output_folder + "/" + file_name, "w", encoding="utf-8") as f:
        json.dump(item, f, indent=2)

with open(output_folder + "/all_sectors.json", "w", encoding="utf-8") as f:
    json.dump(result, f, indent=2)

print("done, files saved in", output_folder)
