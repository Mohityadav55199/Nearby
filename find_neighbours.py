# Script to find neighbour sectors for all noida sectors
#
# input:
#   export.geojson            - sector polygons from openstreetmap
#   neighbour_overrides.json  - pairs we checked by hand on the map (optional)
# output (in output folder):
#   all_sectors.json          - all sectors with centroid and neighbours
#   Sector_X.json             - same data, one file per sector
#   sector_polygons.geojson   - small version of polygons, used by nearby_search.py
#   review_pairs.csv          - pairs which still need to be checked on map
#
# How it works (all distances are in metres):
#   gap      = shortest distance between the boundaries of 2 sectors
#   frontage = how long the 2 boundaries face each other
#   blocked  = some other sector is in between them
#
#   adjacent          gap <= 150, frontage >= 50, not blocked         -> neighbour
#   corner            gap <= 150, frontage < 50, not blocked          -> neighbour
#                     (diagonal sectors at a crossroad)
#   blocked           gap <= 150 but other sector is in between       -> not neighbour
#                     (but if frontage >= 100 they still face each other, so neighbour)
#   across_wide_road  gap 150-500, not blocked, frontage >= 100       -> only "possible" neighbour
#
# We dont use centroid to find neighbours. Sector sizes are very different
# (0.08 km2 to 4.3 km2) so the closest centroid is often not the closest sector.
# Centroid is only used as a point to show the sector on a map.

import csv
import json
import math
import os
import re

import shapely
from shapely.geometry import MultiPolygon, Polygon, shape
from shapely.strtree import STRtree

folder = os.path.dirname(os.path.abspath(__file__))
input_file = os.path.join(folder, "export.geojson")
overrides_file = os.path.join(folder, "neighbour_overrides.json")
output_folder = os.path.join(folder, "output")

road_gap = 150            # max road width between 2 neighbour sectors
min_frontage = 50         # less than this = they only meet at a corner
wide_gap = 500            # also look for sectors across a wide road upto this distance
wide_min_frontage = 100   # ... they must face each other at least this much
clear_gap = 60            # "high" confidence = normal road ...
clear_frontage = 100      # ... and long frontage
facing_extra = 15         # boundary within (gap + 15 m) of the other sector is facing it
fallback_count = 3        # if a sector has no neighbour, take this many closest sectors
min_coverage = 0.6        # warn if polygon is less than 60% of the master plan area

noida_box = (77.25, 28.35, 77.60, 28.70)  # min lng, min lat, max lng, max lat

# convert lat/lng to metres
# simple flat projection around noida centre, error is less than 0.2% inside noida
lat0 = 28.525
lng0 = 77.395
kx = 111320 * math.cos(math.radians(lat0))  # metres per degree longitude
ky = 110574                                 # metres per degree latitude


def to_metres(geom):
    return shapely.transform(geom, lambda c: (c - [lng0, lat0]) * [kx, ky])


def to_degrees(geom):
    return shapely.transform(geom, lambda c: c / [kx, ky] + [lng0, lat0])


def to_lat_lng(x, y):
    return round(lat0 + y / ky, 6), round(lng0 + x / kx, 6)


# fix names like "Sector 140 A", "sector-140a" or "Sector 127, Noida"
def clean_name(name):
    if not name:
        return None
    m = re.fullmatch(r"\s*sector[\s-]*(\d{1,3})\s*([a-z]?)\s*(,\s*noida)?\s*", name, re.IGNORECASE)
    if m == None:
        return None  # not a sector (like market, office etc)
    return "Sector " + str(int(m.group(1))) + m.group(2).upper()


# used for sorting sectors in number order (9, 10, 10A, 11)
def sector_number(name):
    m = re.search(r"(\d+)([A-Z]?)$", name)
    return (int(m.group(1)), m.group(2))


# same pair always gets the same key, smaller sector first
def pair_key(a, b):
    if sector_number(a) <= sector_number(b):
        return (a, b)
    return (b, a)


def load_sectors(file_path=input_file):
    if not os.path.exists(file_path):
        raise SystemExit("input file not found: " + file_path)
    with open(file_path, encoding="utf-8") as f:
        data = json.load(f)

    polygons = {}   # some sectors come more than once, so collect all polygons first
    plan_area = {}  # area from master plan, some features have it
    for feature in data.get("features", []):
        geometry = feature.get("geometry") or {}
        properties = feature.get("properties") or {}

        if geometry.get("type") not in ("Polygon", "MultiPolygon"):
            continue
        name = clean_name(properties.get("name"))
        if name == None:
            continue

        try:
            polygon = shape(geometry)
        except Exception as e:
            print("skipping", name, "bad geometry:", e)
            continue
        if not polygon.is_valid:
            # fix broken polygons, make_valid can also give lines so keep only polygons
            parts = shapely.get_parts(shapely.make_valid(polygon))
            parts = [p for p in parts if isinstance(p, (Polygon, MultiPolygon))]
            polygon = shapely.unary_union(parts)
        if polygon.is_empty:
            continue

        if name not in polygons:
            polygons[name] = []
        polygons[name].append(to_metres(polygon))
        if properties.get("area_override_km2"):
            plan_area[name] = float(properties["area_override_km2"])

    if len(polygons) == 0:
        raise SystemExit("no sector polygons found in " + file_path)

    # merge duplicate polygons into one
    sectors = {}
    for name in polygons:
        sectors[name] = shapely.unary_union(polygons[name])
    return sectors, plan_area


def load_overrides(file_path=overrides_file):
    overrides = {"confirm": {}, "add": {}, "remove": {}}
    if not os.path.exists(file_path):
        return overrides
    with open(file_path, encoding="utf-8") as f:
        data = json.load(f)

    for section in overrides:
        for item in data.get(section, []):
            # item can be ["Sector 2", "Sector 4"] or {"pair": [...], "note": "..."}
            if isinstance(item, dict):
                pair = item.get("pair")
                note = item.get("note", "")
            else:
                pair = item
                note = ""
            if not isinstance(pair, list) or len(pair) != 2:
                raise SystemExit("bad entry in " + section + ": " + str(item))
            a = clean_name(pair[0])
            b = clean_name(pair[1])
            if a == None or b == None or a == b:
                raise SystemExit("bad sector names in " + section + ": " + str(pair))
            overrides[section][pair_key(a, b)] = note

    # same pair cant be in 2 sections
    seen = {}
    for section in overrides:
        for pair in overrides[section]:
            if pair in seen:
                raise SystemExit(str(pair) + " is in both " + seen[pair] + " and " + section)
            seen[pair] = section
    return overrides


# how much of the boundaries face each other across the gap
def facing_length(a, b, gap):
    if gap <= road_gap:
        extra = facing_extra
    else:
        # across a wide road the edges are not parallel, so allow more
        extra = max(facing_extra, gap * 0.25)
    d = gap + extra
    return min(a.boundary.intersection(b.buffer(d)).length,
               b.boundary.intersection(a.buffer(d)).length)


# check if some other sector is on the line between a and b
# returns (name of that sector or None, middle point of the line)
def blocking_sector(a, b, sectors, names, tree):
    line = shapely.shortest_line(sectors[a], sectors[b])
    middle = line.interpolate(0.5, normalized=True)
    if line.length < 1:
        return None, middle  # they touch, nothing can be in between
    strip = line.buffer(5, cap_style="flat")  # 10 m wide strip along the line
    for k in tree.query(strip, predicate="intersects"):
        other = names[k]
        if other != a and other != b and sectors[other].intersection(strip).area > 20:
            return other, middle
    return None, middle


def find_pairs(sectors):
    names = sorted(sectors, key=sector_number)
    tree = STRtree([sectors[n] for n in names])
    pairs = {}

    # only check sectors which are within 500 m of each other
    left, right = tree.query([sectors[n] for n in names], predicate="dwithin", distance=wide_gap)
    for i, j in zip(left, right):
        if i >= j:
            continue
        a = names[i]
        b = names[j]
        gap = sectors[a].distance(sectors[b])
        frontage = facing_length(sectors[a], sectors[b], gap)
        blocked_by, middle = blocking_sector(a, b, sectors, names, tree)

        if gap <= road_gap:
            if blocked_by != None and frontage < clear_frontage:
                relation = "blocked"
            elif frontage >= min_frontage:
                relation = "adjacent"
            else:
                relation = "corner"
        elif blocked_by == None and frontage >= wide_min_frontage:
            relation = "across_wide_road"
        else:
            continue  # too far or something in between

        if relation == "adjacent" and blocked_by == None and gap <= clear_gap and frontage >= clear_frontage:
            confidence = "high"
        else:
            confidence = "review"

        pairs[(a, b)] = {
            "relation": relation,
            "neighbour": relation in ("adjacent", "corner"),
            "gap_m": round(gap),
            "frontage_m": round(frontage),
            "blocked_by": blocked_by,
            "confidence": confidence,
            "note": "",
            "middle": middle,
        }
    return pairs


def apply_overrides(pairs, overrides, sectors):
    for section in overrides:
        for a, b in overrides[section]:
            if a not in sectors or b not in sectors:
                raise SystemExit(a + " - " + b + " in overrides: sector is not in our data")

    # auto decision was right
    for (a, b), note in overrides["confirm"].items():
        if (a, b) not in pairs:
            raise SystemExit("cant confirm " + a + " - " + b + ", it is not a candidate pair (use add)")
        pairs[(a, b)]["confidence"] = "verified"
        pairs[(a, b)]["note"] = note

    # they are not neighbours
    for (a, b), note in overrides["remove"].items():
        if (a, b) not in pairs:
            print("override remove", a, "-", b, ": was not a candidate anyway")
            continue
        pairs[(a, b)]["neighbour"] = False
        pairs[(a, b)]["confidence"] = "verified"
        pairs[(a, b)]["note"] = note

    # they are neighbours
    for (a, b), note in overrides["add"].items():
        if (a, b) not in pairs:
            gap = sectors[a].distance(sectors[b])
            line = shapely.shortest_line(sectors[a], sectors[b])
            pairs[(a, b)] = {
                "relation": "manual",
                "gap_m": round(gap),
                "frontage_m": round(facing_length(sectors[a], sectors[b], gap)),
                "blocked_by": None,
                "middle": line.interpolate(0.5, normalized=True),
            }
        pairs[(a, b)]["neighbour"] = True
        pairs[(a, b)]["confidence"] = "verified"
        pairs[(a, b)]["note"] = note


# what we save for each neighbour
def neighbour_info(pair, other):
    info = {
        "sector": other,
        "relation": pair["relation"],
        "gap_m": pair["gap_m"],
        "frontage_m": pair["frontage_m"],
        "confidence": pair["confidence"],
    }
    if pair["blocked_by"]:
        info["blocked_by"] = pair["blocked_by"]
    if pair["note"]:
        info["note"] = pair["note"]
    return info


def make_records(sectors, plan_area, pairs):
    names = sorted(sectors, key=sector_number)
    neighbours = {n: [] for n in names}
    possible = {n: [] for n in names}
    for (a, b), pair in pairs.items():
        if pair["neighbour"]:
            neighbours[a].append(neighbour_info(pair, b))
            neighbours[b].append(neighbour_info(pair, a))
        elif pair["relation"] == "across_wide_road":
            possible[a].append(neighbour_info(pair, b))
            possible[b].append(neighbour_info(pair, a))

    # find polygons which overlap a lot (mistakes in the map data)
    overlaps = {n: [] for n in names}
    tree = STRtree([sectors[n] for n in names])
    left, right = tree.query([sectors[n] for n in names], predicate="intersects")
    for i, j in zip(left, right):
        if i >= j:
            continue
        a = names[i]
        b = names[j]
        ratio = sectors[a].intersection(sectors[b]).area / min(sectors[a].area, sectors[b].area)
        if ratio > 0.1:
            overlaps[a].append("overlaps " + b + " (" + str(round(ratio * 100)) + "% of smaller polygon)")
            overlaps[b].append("overlaps " + a + " (" + str(round(ratio * 100)) + "% of smaller polygon)")

    records = []
    for name in names:
        polygon = sectors[name]
        warnings = []

        # centroid can be outside the sector for U shape or 2 part sectors (like sector 6)
        # then use a point which is surely inside
        point = polygon.centroid
        centroid_method = "centroid"
        if not polygon.contains(point):
            point = polygon.point_on_surface()
            centroid_method = "point_on_surface"
            warnings.append("geometric centroid falls outside the sector; used an interior point")

        nbrs = neighbours[name]
        method = "polygon"
        if len(nbrs) == 0:
            # no neighbour found, take closest sectors by boundary distance
            method = "nearest_fallback"
            distances = []
            for other in names:
                if other != name:
                    distances.append((polygon.distance(sectors[other]), other))
            distances.sort()
            for d, other in distances[:fallback_count]:
                nbrs.append({"sector": other, "relation": "nearest_fallback", "gap_m": round(d),
                             "frontage_m": 0, "confidence": "review"})
            warnings.append("no neighbour within " + str(road_gap) + " m; used " +
                            str(fallback_count) + " nearest sectors")

        area = polygon.area / 1000000
        coverage = None
        if name in plan_area:
            coverage = area / plan_area[name]
            if coverage < min_coverage:
                warnings.append("partial polygon: covers " + str(round(coverage * 100)) +
                                "% of master-plan area (" + str(plan_area[name]) +
                                " km2); centroid and neighbours may be off")
        if isinstance(polygon, MultiPolygon):
            warnings.append("multi-part polygon (" + str(len(polygon.geoms)) + " parts)")
        warnings = warnings + overlaps[name]

        nbrs.sort(key=lambda x: sector_number(x["sector"]))
        possible[name].sort(key=lambda x: sector_number(x["sector"]))
        lat, lng = to_lat_lng(point.x, point.y)
        records.append({
            "sector_name": name,
            "centroid": {"lat": lat, "lng": lng},
            "neighborhood_sectors": [x["sector"] for x in nbrs],
            "neighbours": nbrs,
            "possible_neighbours": possible[name],
            "neighbour_method": method,
            "centroid_method": centroid_method,
            "polygon_area_km2": round(area, 3),
            "plan_coverage": None if coverage == None else round(coverage, 2),
            "warnings": warnings,
        })
    return records


# check the result before saving, stop if anything is wrong
def check_records(records):
    problems = []
    by_name = {}
    for r in records:
        if r["sector_name"] in by_name:
            problems.append("duplicate sector " + r["sector_name"])
        by_name[r["sector_name"]] = r

    for name, r in by_name.items():
        lat = r["centroid"]["lat"]
        lng = r["centroid"]["lng"]
        if not (noida_box[1] <= lat <= noida_box[3] and noida_box[0] <= lng <= noida_box[2]):
            problems.append(name + ": centroid is outside noida")
        if len(r["neighborhood_sectors"]) == 0:
            problems.append(name + ": no neighbours")
        for n in r["neighborhood_sectors"]:
            if n == name:
                problems.append(name + ": is its own neighbour")
            elif n not in by_name:
                problems.append(name + ": unknown neighbour " + n)
            elif (r["neighbour_method"] == "polygon" and by_name[n]["neighbour_method"] == "polygon"
                  and name not in by_name[n]["neighborhood_sectors"]):
                problems.append(name + " -> " + n + " is not both ways")

    if problems:
        raise SystemExit("problems found, nothing saved:\n  " + "\n  ".join(problems))


def save_json(file_path, data, indent=2):
    with open(file_path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(data, f, indent=indent, ensure_ascii=False)
        f.write("\n")


def save_files(records, pairs, sectors):
    if not os.path.exists(output_folder):
        os.makedirs(output_folder)

    save_json(os.path.join(output_folder, "all_sectors.json"), records)

    # one file per sector
    file_names = []
    for r in records:
        file_name = r["sector_name"].replace(" ", "_") + ".json"
        file_names.append(file_name)
        save_json(os.path.join(output_folder, file_name), r)
    # delete files of sectors which are not in the data anymore
    for file_name in os.listdir(output_folder):
        if re.fullmatch(r"Sector_\d+[A-Z]?\.json", file_name) and file_name not in file_names:
            print("removing old file", file_name)
            os.remove(os.path.join(output_folder, file_name))

    # small polygons (5 m simplified) for nearby_search.py
    features = []
    for name in sorted(sectors, key=sector_number):
        small = shapely.simplify(sectors[name], 5, preserve_topology=True)
        small = shapely.set_precision(to_degrees(small), 0.000001)
        features.append({"type": "Feature", "properties": {"sector_name": name},
                         "geometry": json.loads(shapely.to_geojson(small))})
    save_json(os.path.join(output_folder, "sector_polygons.geojson"),
              {"type": "FeatureCollection", "features": features}, indent=None)

    # pairs which still need to be checked on map, hardest first
    order = {"blocked": 0, "corner": 1, "across_wide_road": 2, "adjacent": 3, "manual": 4}
    review = [(a, b, p) for (a, b), p in pairs.items() if p["confidence"] == "review"]
    review.sort(key=lambda x: (order[x[2]["relation"]], sector_number(x[0]), sector_number(x[1])))
    with open(os.path.join(output_folder, "review_pairs.csv"), "w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(["sector_a", "sector_b", "relation", "auto_decision", "gap_m", "frontage_m",
                         "blocked_by", "map_link", "your_verdict (confirm/add/remove)"])
        for a, b, p in review:
            lat, lng = to_lat_lng(p["middle"].x, p["middle"].y)
            link = "https://www.google.com/maps/@" + f"{lat:.6f},{lng:.6f}" + ",17z"
            writer.writerow([a, b, p["relation"], "neighbour" if p["neighbour"] else "not neighbour",
                             p["gap_m"], p["frontage_m"], p["blocked_by"] or "", link, ""])
    return len(review)


def build(sectors, plan_area, overrides):
    pairs = find_pairs(sectors)
    apply_overrides(pairs, overrides, sectors)
    records = make_records(sectors, plan_area, pairs)
    check_records(records)
    return records, pairs


if __name__ == "__main__":
    sectors, plan_area = load_sectors()
    print("total sectors:", len(sectors))
    overrides = load_overrides()
    records, pairs = build(sectors, plan_area, overrides)
    to_review = save_files(records, pairs, sectors)

    count = {}
    for p in pairs.values():
        count[p["relation"]] = count.get(p["relation"], 0) + 1
    print("neighbour pairs:", sum(1 for p in pairs.values() if p["neighbour"]))
    print("relations:", count)
    print("high confidence:", sum(1 for p in pairs.values() if p["confidence"] == "high"),
          "| verified:", sum(1 for p in pairs.values() if p["confidence"] == "verified"),
          "| need review:", to_review, "(see output/review_pairs.csv)")
    print("sectors with data warnings:", [r["sector_name"] for r in records if r["warnings"]])
    print("done, files saved in", output_folder)
