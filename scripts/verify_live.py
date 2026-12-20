"""Exercise the two demo API requests against live OSRM and audit the results."""
import csv
import math
import os
from decimal import Decimal, ROUND_HALF_UP
from itertools import pairwise
from pathlib import Path
from time import perf_counter
from unittest.mock import patch
from urllib.request import urlopen

import django

CSV_PATH = Path(__file__).resolve().parents[1] / "routes" / "data" / "fuel-prices-for-be-assessment.csv"
MPG = 10
TANK_GALLONS = 50


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def on_route(point, geometry):
    lon, lat = point
    for (x1, y1), (x2, y2) in pairwise(geometry):
        if not (min(x1, x2) - 1e-8 <= lon <= max(x1, x2) + 1e-8
                and min(y1, y2) - 1e-8 <= lat <= max(y1, y2) + 1e-8):
            continue
        length = math.hypot(x2 - x1, y2 - y1)
        if length == 0 or abs((lon - x1) * (y2 - y1) - (lat - y1) * (x2 - x1)) / length < 1e-8:
            return True
    return False


def audit(plan, listed_stops):
    geometry = plan["route_geojson"]["geometry"]
    miles = plan["distance_miles"]
    stops = plan["fuel_stops"]
    require(geometry["type"] == "LineString" and len(geometry["coordinates"]) >= 2,
            "Missing road geometry")
    require(plan["route_geojson"]["properties"]["distance_miles"] == miles, "Map distance differs")
    require(plan["origin_price_source"] == {"provided_by_request": True}, "Origin price source differs")
    for stop in stops:
        station = (stop["id"], stop["name"], stop["city"], stop["state"], stop["price_per_gallon"])
        require(station in listed_stops, f"Stop {stop['id']} does not match a CSV row")
        require(stop["coordinate_source"] == "geonames_locality_center", "Unlabeled station coordinates")
        require(0 <= stop["offset_miles"] <= 8 and on_route(stop["route_coord"], geometry["coordinates"]),
                f"Invalid road projection for {stop['id']}")

    purchases = [{"route_mile": 0, **plan["origin_purchase"]}, *stops]
    receipt = Decimal(0)
    fuel = previous = max_leg = 0.0
    # Each purchase is rounded to 0.0001 gallons and trip miles to 0.01 miles.
    tolerance = len(purchases) * 0.00005 + 0.0005 + 1e-8
    for index, purchase in enumerate(purchases):
        leg = purchase["route_mile"] - previous
        fuel -= leg / MPG
        require(leg >= 0 and fuel >= -tolerance, "Station out of order or out of range")
        gallons = purchase["gallons"]
        fuel += gallons
        require(gallons > 0 and fuel <= TANK_GALLONS + tolerance, "Invalid fuel purchase or tank overflow")
        expected = Decimal(str(gallons)) * Decimal(str(purchase["price_per_gallon"]))
        cost = Decimal(str(purchase["cost_usd"]))
        require(cost == expected.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP),
                f"Purchase {index + 1} has inconsistent cents")
        receipt += cost
        max_leg = max(max_leg, leg)
        previous = purchase["route_mile"]
    final_leg = miles - previous
    require(final_leg >= 0 and abs(fuel - final_leg / MPG) <= tolerance, "Destination fuel differs")
    max_leg = max(max_leg, final_leg)
    require(max_leg <= TANK_GALLONS * MPG + 0.005001, "A leg exceeds 500 miles")
    require(abs(plan["estimated_fuel_used_gallons"] - miles / MPG) <= 0.0055, "Fuel estimate differs")
    require(receipt == Decimal(str(plan["total_fuel_cost_usd"])), "Total differs from receipt")
    return max_leg


def main():
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "fuelroute.settings")
    django.setup()
    from django.core.cache import cache
    from django.test import Client

    with CSV_PATH.open(newline="", encoding="utf-8-sig") as stream:
        listed_stops = {(row["OPIS Truckstop ID"].strip(), row["Truckstop Name"].strip(),
                         row["City"].strip(), row["State"].strip(), float(row["Retail Price"]))
                        for row in csv.DictReader(stream) if row["Retail Price"].strip()}

    def send_to_osrm(request, **kwargs):
        response = urlopen(request, **kwargs)
        if response.geturl() != request.full_url:
            response.close()
            raise RuntimeError("OSRM redirected the routing request")
        return response

    client = Client()
    for city, state in [("Las Vegas", "NV"), ("New York", "NY")]:
        cache.clear()
        request = {"start": {"city": "Los Angeles", "state": "CA"},
                   "finish": {"city": city, "state": state}, "start_price_per_gallon": 4.25}
        with patch("routes.views.urlopen", side_effect=send_to_osrm) as outbound:
            timings = []
            plans = []
            for call_count in (1, 0):
                outbound.reset_mock()
                started = perf_counter()
                result = client.post("/api/route/", request, content_type="application/json")
                timings.append(perf_counter() - started)
                require(result.status_code == 200, f"{city} returned {result.status_code}: {result.content[:400]}")
                require(outbound.call_count == call_count, f"{city} made {outbound.call_count} calls, expected {call_count}")
                plans.append(result.json())
        plan, cached = plans
        require(plan == cached, f"{city} cached result differs")
        if state == "NV":
            require(plan["distance_miles"] < 500, "Expected a short trip")
        else:
            require(len(plan["fuel_stops"]) >= 2, "Expected multiple stops")
        max_leg = audit(plan, listed_stops)
        print(f"Los Angeles to {city} | {plan['distance_miles']:.2f} mi | {len(plan['fuel_stops'])} stops | "
              f"{plan['estimated_fuel_used_gallons']:.2f} gal | ${plan['total_fuel_cost_usd']:.2f} | "
              f"longest leg {max_leg:.2f} mi | uncached {timings[0]:.3f}s (1 call) | cached {timings[1]:.3f}s (0 calls)",
              flush=True)


if __name__ == "__main__":
    main()
