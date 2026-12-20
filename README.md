# roadfuel-route-planner

A Django 6.1.4 API that returns a road route, economical fuel stops and an itemized fuel cost for two US locations. Each valid request that reaches routing uses **one OSRM call on a cache miss** and zero on a cache hit. City and truck-stop lookups run locally. The route cache lasts one hour per Django process.

## Run

Python 3.12+ is required.

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python manage.py runserver
```

On Windows, activate the environment with `.venv\Scripts\Activate.ps1`, or run `.venv\Scripts\python.exe` directly. Open `http://127.0.0.1:8000/map/` for the Leaflet map. Type in either city field to search the local city list, or open its dropdown for popular choices. The default trip uses a sample origin price of $4.25 per gallon. Clear the price field to use the dataset estimate where available. No database migrations or API key are required.

```bash
curl -sS http://127.0.0.1:8000/api/route/ \
  -H 'Content-Type: application/json' \
  -d '{"start":{"city":"Los Angeles","state":"CA"},"finish":{"city":"New York","state":"NY"},"start_price_per_gallon":4.25}'
```

The `start` and `finish` values also accept `{"lat":34.0522,"lon":-118.2437}`. Numeric coordinates pass an approximate US bounding-box check; use city/state to enforce a US lookup. An optional `start_price_per_gallon` overrides the estimated origin price. For example:

```json
{"start":{"city":"Chicago","state":"IL"},"finish":{"city":"Denver","state":"CO"},"start_price_per_gallon":3.25}
```

The response includes `route_geojson`, `distance_miles`, `estimated_fuel_used_gallons`, `origin_purchase`, `fuel_stops`, `total_fuel_cost_usd`, and the calculation assumptions. Each fuel stop has a CSV station ID and address, gallons, price per gallon, line cost and the following map fields.

| Field | Meaning |
|---|---|
| `coord` | Approximate GeoNames city or locality center in longitude, latitude order. The map shows this as an orange marker. |
| `route_coord` | Closest projected point on the driving line, in longitude, latitude order. The map draws a dotted line for the straight-line offset. |
| `route_mile` | Estimated driving mileage from the snapped origin to the projected point. |
| `offset_miles` | Straight-line distance between the locality center and its projection. |
| `coordinate_source` | `geonames_locality_center`. |

The map shows the start and finish at the routed line's endpoints. The response also preserves the resolved input coordinates in `start` and `finish`. Errors have an `error` field with a 4xx or 502 status. `/health/` returns a simple status.

## How the calculation works

1. Resolve endpoints and the origin price locally. Fetch full GeoJSON geometry and per-segment driving distances together from the [OSRM demonstration server](https://github.com/Project-OSRM/osrm-backend/wiki/Demo-server). If segment annotations are unavailable or do not align with the geometry, scale the lengths of the geometry segments to the provider's total distance.
2. Use a local spatial grid to find city and locality centers within 8 straight-line miles of the full route. Project each center onto the road. Keep the cheapest station at each shared center.
3. Start with an empty 50-gallon tank, which covers 500 miles at 10 mpg. Use the supplied origin price or the nearest listed locality's price within 50 miles. Choose the lowest listed price if multiple stations share the nearest position. At each stop buy enough to reach the first strictly cheaper reachable location, or fill to the smaller of tank capacity and the fuel needed to finish. Model the destination as free so the trip ends with an empty tank. Return 422 when the matched positions leave a gap beyond the 500-mile range.
4. Calculate each purchase from the displayed gallons at the quoted price and round it to cents. Sum the origin and en-route line items to get the total.

The CSV has 8,151 rows, including Canadian stations and repeated truck-stop IDs with different prices. The lookup matches **7,466 of 7,531 U.S. rows (99.1%)**, up from 6,936 (92.1%). The 530 additional rows use a [GeoNames US gazetteer](https://download.geonames.org/export/dump/) snapshot dated December 19, 2026. The supplement accepts normalized primary or ASCII place names that match exactly one populated place in the supplied state. It skips unmatched and ambiguous fallback names. The build produces 6,567 unique priced stations and keeps the lowest listed price for each repeated ID.

To rebuild from the included CSV and locality snapshot, install `geonamescache==3.0.2` and run `python scripts/build_data.py`. To refresh the locality snapshot, download the public GeoNames `US.zip` archive and pass `--geonames-us /path/to/US.zip`.

### Scope and accuracy

- The source file has no GPS coordinates, price timestamps, fuel type or stated duplicate-pricing rule. A station can be far from its locality center or require a detour from the projected point. A real station near the highway can also be missed when its locality center falls outside the corridor. Same-name places and shared locality centers can affect matching. Sixty-five priced U.S. rows remain unmatched.
- The 500-mile check and costs apply to the modeled road positions, with zero detour mileage and no truck-specific road restrictions. The greedy optimization minimizes unrounded purchase cost for this fixed route and its matched positions with partial fills.
- `origin_price_source` indicates when the estimated origin price uses a nearby station's listing. Los Angeles requires an explicit origin price because the closest priced listing's locality center is approximately 121 miles away. The API returns 422 for an origin with no price within 50 miles unless a price is supplied.
- The OSRM demo service may throttle requests or fail. Set `OSRM_BASE_URL` to a different OSRM instance if needed. The map page loads Leaflet and [USGS National Map tiles](https://basemap.nationalmap.gov/arcgis/rest/services/USGSTopo/MapServer).
- Road data © OpenStreetMap contributors. City and locality centers use GeoNames geographical data (CC BY 4.0). Price data comes from the exercise.

## Checks and demo

```bash
python manage.py check
python manage.py test
python -m scripts.verify_live
```

The live check calls the Django API using the public OSRM server. It verifies one outbound request per test trip on a cache miss and zero on an immediate repeat. It also checks the route geometry, station rows and projections, tank balance and receipt totals. The reported timings are Django request wall times, including the network on a miss.

December 20, 2026 sample run with a $4.25/gal origin price:

| Route from Los Angeles | Miles | Stops | Fuel | Total cost | Longest leg | Cache miss | Cache hit |
|---|---:|---:|---:|---:|---:|---:|---:|
| Las Vegas, NV | 270.01 | 2 | 27.00 gal | $112.27 | 238.69 mi | 0.887 s (1 call) | 0.007 s (0 calls) |
| New York, NY | 2,793.44 | 18 | 279.34 gal | $880.91 | 401.61 mi | 1.965 s (1 call) | 0.203 s (0 calls) |

**Loom outline (under five minutes):** 0:00 explain the request and assumptions; 0:35 run the short and long requests from `postman_collection.json`; 2:00 open `/map/` to show the route and fuel stops; 2:45 explain `routes/planner.py`, the one-call provider and cached route; 4:00 show the tests and describe approximate city-center matching. Include the GitHub repository URL and Loom link in your assessment reply.

For deployment set `DJANGO_SECRET_KEY`, `DJANGO_ALLOWED_HOSTS`, and `OSRM_BASE_URL`. The public endpoint has no auth; add request rate limiting before a public deployment.
