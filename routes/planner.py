"""One road route, local station matching, and minimum-cost fueling on that route."""
import json
import math
import unicodedata
from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP
from functools import lru_cache
from pathlib import Path

DATA = Path(__file__).resolve().parent / "data"
METERS_PER_MILE = 1609.344
MPG = 10.0
RANGE_MILES = 500.0
TANK_GALLONS = RANGE_MILES / MPG
CORRIDOR_MILES = 8.0
GRID_DEGREES = .25


class RouteError(Exception):
    def __init__(self, message, status=422):
        super().__init__(message)
        self.status = status


@lru_cache(maxsize=1)
def cities():
    return json.loads((DATA / "cities.json").read_text(encoding="utf-8"))


def search_key(value):
    normalized = unicodedata.normalize("NFKD", value.casefold())
    words = "".join(char if char.isalnum() else " " for char in normalized if not unicodedata.combining(char))
    return " ".join(words.split())


@lru_cache(maxsize=1)
def city_suggestion_index():
    items = json.loads((DATA / "city_suggestions.json").read_text(encoding="utf-8"))
    return [(search_key(city), city, state) for city, state in items]


def city_suggestions(query, limit=10):
    name, comma, state = query.partition(",")
    name, state = search_key(name), state.strip().upper()
    exact, prefixes = [], []
    for key, city, code in city_suggestion_index():
        if comma and not code.startswith(state):
            continue
        if key == name or (not comma and f"{key} {code.lower()}" == name):
            exact.append({"city": city, "state": code})
            if len(exact) == limit:
                break
        elif len(prefixes) < limit and key.startswith(name):
            prefixes.append({"city": city, "state": code})
            if not name and len(prefixes) == limit:
                break
    return (exact + prefixes)[:limit]


@lru_cache(maxsize=1)
def stations():
    return json.loads((DATA / "stations.json").read_text(encoding="utf-8"))


def location(value):
    if not isinstance(value, dict):
        raise RouteError("A location must be {city, state} or {lat, lon}.", 400)
    if "lat" in value and "lon" in value:
        try:
            lat, lon = float(value["lat"]), float(value["lon"])
        except (ValueError, TypeError, OverflowError):
            raise RouteError("Coordinates must be numeric.", 400) from None
        if not (24 <= lat <= 72 and -170 <= lon <= -66) or not (math.isfinite(lat) and math.isfinite(lon)):
            raise RouteError("Coordinates must be within the USA.", 400)
        return [lon, lat]
    city, state = str(value.get("city", "")).strip(), str(value.get("state", "")).strip().upper()
    point = cities().get(f"{city.casefold()}|{state}")
    if not point:
        raise RouteError("Unknown US city/state. Supply a recognized city or coordinates.", 400)
    return point


def miles_between(a, b):
    lat1, lat2 = math.radians(a[1]), math.radians(b[1])
    dlat, dlon = lat2 - lat1, math.radians(b[0] - a[0])
    h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 3958.7613 * 2 * math.asin(min(1, math.sqrt(h)))


def grid_index(degrees):
    return math.floor(degrees / GRID_DEGREES)


@lru_cache(maxsize=1)
def station_grid():
    cheapest_by_center = {}
    for station in stations():
        key = tuple(station["coord"])
        if key not in cheapest_by_center or station["price"] < cheapest_by_center[key]["price"]:
            cheapest_by_center[key] = station
    grid = defaultdict(list)
    for (lon, lat), station in cheapest_by_center.items():
        grid[grid_index(lon), grid_index(lat)].append(station)
    return grid


def project(point, a, b):
    """Return the great-circle offset and fractional position on one segment."""
    xscale = 69.17 * math.cos(math.radians((a[1] + b[1] + point[1]) / 3))
    ax, ay = (point[0] - a[0]) * xscale, (point[1] - a[1]) * 69.0
    dx, dy = (b[0] - a[0]) * xscale, (b[1] - a[1]) * 69.0
    denom = dx * dx + dy * dy
    fraction = min(1.0, max(0.0, (ax * dx + ay * dy) / denom)) if denom else 0.0
    coord = [a[0] + fraction * (b[0] - a[0]), a[1] + fraction * (b[1] - a[1])]
    return miles_between(point, coord), fraction, coord


def candidates(route, distance_miles, segment_miles=None):
    if segment_miles is None:
        segment_miles = [miles_between(a, b) for a, b in zip(route, route[1:])]
    total = sum(segment_miles)
    if not total:
        raise RouteError("The locations snap to the same point on the road.")
    scale = distance_miles / total
    grid = station_grid()
    selected = {}
    traveled = 0.0
    # Expand each segment by the corridor width and only inspect nearby city centers.
    # 68 miles per degree adds margin to the spherical longitude/latitude bounds.
    lat_pad = CORRIDOR_MILES / 68
    for a, b, length in zip(route, route[1:], segment_miles):
        south, north = min(a[1], b[1]) - lat_pad, max(a[1], b[1]) + lat_pad
        max_latitude = min(89.9, max(abs(south), abs(north)))
        lon_pad = CORRIDOR_MILES / (68 * math.cos(math.radians(max_latitude)))
        west, east = min(a[0], b[0]) - lon_pad, max(a[0], b[0]) + lon_pad
        for x in range(grid_index(west), grid_index(east) + 1):
            for y in range(grid_index(south), grid_index(north) + 1):
                for station in grid.get((x, y), ()):
                    lon, lat = station["coord"]
                    if not (west <= lon <= east and south <= lat <= north):
                        continue
                    offset, fraction, coord = project(station["coord"], a, b)
                    old = selected.get(station["id"])
                    if offset <= CORRIDOR_MILES and (old is None or offset < old["offset_miles"]):
                        selected[station["id"]] = {
                            **station, "route_mile": (traveled + fraction * length) * scale,
                            "offset_miles": offset, "route_coord": coord,
                            "coordinate_source": "geonames_locality_center",
                        }
        traveled += length
    return sorted(selected.values(), key=lambda s: (s["route_mile"], s["price"]))


def optimize_fuel(stops, distance_miles, start_price):
    """Greedy optimum for a fixed line of stations, unlimited partial purchases."""
    points = [{"id": "origin", "price": start_price, "route_mile": 0.0}]
    points += [s for s in stops if .000001 < s["route_mile"] < distance_miles - .000001]
    points.append({"id": "destination", "route_mile": distance_miles, "price": -1.0})
    fuel = 0.0
    purchases = []
    previous = 0.0
    for i, stop in enumerate(points):
        mile = stop["route_mile"]
        fuel -= (mile - previous) / MPG
        if fuel < -1e-5:
            raise RouteError("No reachable priced fuel station within the 500-mile range.")
        fuel = max(0.0, fuel)
        previous = mile
        if stop["id"] == "destination":
            break
        target = min(TANK_GALLONS, (distance_miles - mile) / MPG)
        for j in range(i + 1, len(points)):
            other = points[j]
            leg_miles = other["route_mile"] - mile
            if leg_miles > RANGE_MILES + 1e-6:
                break
            if other["price"] < stop["price"]:
                target = min(TANK_GALLONS, leg_miles / MPG)
                break
        gallons = max(0.0, target - fuel)
        if gallons > 1e-6:
            fuel += gallons
            displayed_gallons = round(gallons, 4)
            cost = Decimal(str(displayed_gallons)) * Decimal(str(stop["price"]))
            purchases.append({**stop, "gallons": displayed_gallons,
                              "cost_usd": float(cost.quantize(Decimal(".01"), rounding=ROUND_HALF_UP)),
                              "price_per_gallon": stop["price"]})
    return purchases


def origin_price(start, override):
    if override is not None:
        return override, {"provided_by_request": True}
    nearest_miles, price, station_id = min(
        (miles_between(start, station["coord"]), station["price"], station["id"])
        for station in stations()
    )
    if nearest_miles > 50:
        raise RouteError("No listed price within 50 miles of the origin. Supply start_price_per_gallon.")
    return price, {"station_id": station_id, "distance_miles": round(nearest_miles, 2), "estimated": True}


def route_segments(road, geometry):
    legs = road.get("legs")
    if legs and isinstance(legs, list) and len(legs) == 1 and isinstance(legs[0], dict):
        annotation = legs[0].get("annotation")
        distances = annotation.get("distance") if isinstance(annotation, dict) else None
        if (isinstance(distances, list) and len(distances) == len(geometry) - 1
                and all(isinstance(value, (int, float)) and 0 <= value <= road["distance"]
                        for value in distances)
                and math.isclose(sum(distances), road["distance"], rel_tol=0.001, abs_tol=0.1)):
            return [value / METERS_PER_MILE for value in distances]
    return None


def build_plan(road, start, finish, start_price, price_source):
    geometry = road["geometry"]["coordinates"]
    miles = road["distance"] / METERS_PER_MILE
    if not miles:
        raise RouteError("The locations snap to the same point on the road.")
    along = candidates(geometry, miles, route_segments(road, geometry))
    purchases = optimize_fuel(along, miles, start_price)
    return {
        "distance_miles": round(miles, 2),
        "estimated_fuel_used_gallons": round(miles / MPG, 2),
        "total_fuel_cost_usd": round(sum(p["cost_usd"] for p in purchases), 2),
        "fuel_stops": [p for p in purchases if p["id"] != "origin"],
        "origin_purchase": next(({"gallons": p["gallons"], "price_per_gallon": p["price_per_gallon"], "cost_usd": p["cost_usd"]} for p in purchases if p["id"] == "origin"), None),
        "origin_price_source": price_source,
        "route_geojson": {"type": "Feature", "properties": {"distance_miles": round(miles, 2)}, "geometry": road["geometry"]},
        "start": start, "finish": finish,
        "notes": ["Fuel tank starts empty. The origin price comes from the request or the closest priced locality.",
                  "Station coordinates are approximate GeoNames city or locality centers. Route coordinates are projections onto the road within 8 straight-line miles.",
                  "Mileage, fuel and cost exclude detours. Confirm station access and prices before traveling.",
                  "The least-cost calculation is optimal for these matched stations on the fixed road route, assuming partial fills and 10 mpg."],
        "attribution": "Routing: OSRM demo / OpenStreetMap contributors; city locations: GeoNames.",
    }
