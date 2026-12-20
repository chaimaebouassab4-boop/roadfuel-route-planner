from io import BytesIO
from unittest.mock import patch
from urllib.error import HTTPError

from django.core.cache import cache
from django.test import SimpleTestCase

from .planner import RouteError, candidates, location, optimize_fuel, station_grid


class FuelOptimizationTests(SimpleTestCase):
    def test_no_stop_trip_buys_only_fuel_used_at_origin(self):
        purchases = optimize_fuel([], 400, 4.0)
        self.assertEqual(len(purchases), 1)
        self.assertEqual(purchases[0]["gallons"], 40)
        self.assertEqual(purchases[0]["cost_usd"], 160)

    def test_buys_just_enough_until_next_cheaper_station(self):
        stops = [{"id": "a", "route_mile": 200, "price": 3.0},
                 {"id": "b", "route_mile": 400, "price": 2.0}]
        purchases = optimize_fuel(stops, 800, 4.0)
        self.assertEqual([(p["id"], p["gallons"]) for p in purchases],
                         [("origin", 20), ("a", 20), ("b", 40)])
        self.assertEqual(sum(p["cost_usd"] for p in purchases), 220)

    def test_fails_when_gap_exceeds_range(self):
        with self.assertRaises(RouteError):
            optimize_fuel([{"id": "a", "route_mile": 550, "price": 3.0}], 700, 4.0)

    def test_exact_range_is_reachable(self):
        station = {"id": "a", "route_mile": 500, "price": 3.0}
        purchases = optimize_fuel([station], 1000, 4.0)
        self.assertEqual([purchase["gallons"] for purchase in purchases], [50, 50])

    def test_receipt_rounds_to_cents_from_displayed_gallons(self):
        self.assertEqual(optimize_fuel([], 125, 3.17)[0]["cost_usd"], 39.63)


class MatchingTests(SimpleTestCase):
    def test_corridor_at_high_latitude_and_provider_mileage(self):
        city = [-149.775, 60.5]
        stations = [{"id": "expensive", "coord": city, "price": 4},
                    {"id": "cheap", "coord": city, "price": 3}]
        station_grid.cache_clear()
        self.addCleanup(station_grid.cache_clear)
        with patch("routes.planner.stations", return_value=stations):
            matches = candidates([[-150, 60], [-150, 61], [-150, 62]], 150, [100, 50])
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["id"], "cheap")
        self.assertLess(matches[0]["offset_miles"], 8)
        self.assertEqual(matches[0]["route_coord"], [-150, 60.5])
        self.assertEqual(matches[0]["route_mile"], 50)


class APITests(SimpleTestCase):
    trip = {
        "start": {"city": "Los Angeles", "state": "CA"},
        "finish": {"city": "Las Vegas", "state": "NV"},
    }

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def test_known_city_and_unknown_city(self):
        self.assertEqual(len(location({"city": "Los Angeles", "state": "CA"})), 2)
        with self.assertRaises(RouteError):
            location({"city": "Atlantis", "state": "CA"})

    def test_api_uses_one_http_call_for_a_cache_miss_and_zero_for_a_hit(self):
        fake = (b'{"code":"Ok","routes":[{"distance":643737.6,"geometry":{"type":"LineString",'
                b'"coordinates":[[-118.24368,34.05223],[-115,35]]}}]}')
        body = {**self.trip, "start_price_per_gallon": 4.0}
        with patch("routes.views.urlopen", return_value=BytesIO(fake)) as routing:
            response = self.client.post("/api/route/", body, content_type="application/json")
            warm = self.client.post("/api/route/", body, content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["estimated_fuel_used_gallons"], 40)
        self.assertEqual(response.json()["route_geojson"]["geometry"]["type"], "LineString")
        self.assertEqual(response.json(), warm.json())
        routing.assert_called_once()
        self.assertIn("overview=full", routing.call_args.args[0].full_url)

    def test_missing_origin_price_rejected_before_routing(self):
        with patch("routes.views.urlopen") as routing:
            response = self.client.post("/api/route/", self.trip, content_type="application/json")
        self.assertEqual(response.status_code, 422)
        self.assertIn("start_price_per_gallon", response.json()["error"])
        routing.assert_not_called()

    def test_osrm_no_route_response_returns_422(self):
        error = HTTPError("https://example.com", 400, "Bad Request", {},
                          BytesIO(b'{"code":"NoRoute"}'))
        with patch("routes.views.urlopen", side_effect=error):
            response = self.client.post("/api/route/", {**self.trip, "start_price_per_gallon": 4.0},
                                        content_type="application/json")
        self.assertEqual(response.status_code, 422)

    def test_malformed_routing_response_returns_502_and_can_retry(self):
        body = {**self.trip, "start_price_per_gallon": 4.0}
        with patch("routes.views.urlopen", side_effect=[BytesIO(b'[]'), BytesIO(b'[]')]) as routing:
            for _ in range(2):
                response = self.client.post("/api/route/", body, content_type="application/json")
                self.assertEqual(response.status_code, 502)
        self.assertEqual(routing.call_count, 2)

    def test_bad_input_returns_400(self):
        response = self.client.post("/api/route/", data="{bad", content_type="application/json")
        self.assertEqual(response.status_code, 400)


class CitySearchTests(SimpleTestCase):
    def test_default_choices_are_valid_route_locations(self):
        response = self.client.get("/api/cities/")
        self.assertEqual(response.status_code, 200)
        choices = response.json()["cities"]
        self.assertEqual(len(choices), 10)
        for choice in choices:
            self.assertEqual(len(location(choice)), 2)

    def test_city_search_disambiguates_by_state(self):
        choices = self.client.get("/api/cities/", {"q": "Springfield"}).json()["cities"]
        states = {place["state"] for place in choices if place["city"] == "Springfield"}
        self.assertTrue({"IL", "MO", "MA"} <= states)
        response = self.client.get("/api/cities/", {"q": "springfield, il"})
        self.assertEqual(response.json()["cities"], [{"city": "Springfield", "state": "IL"}])

    def test_partial_city_search_and_unknown_city(self):
        response = self.client.get("/api/cities/", {"q": "Las Veg"})
        self.assertEqual(response.json()["cities"][0], {"city": "Las Vegas", "state": "NV"})
        self.assertEqual(self.client.get("/api/cities/", {"q": "zzzzzz"}).json()["cities"], [])
