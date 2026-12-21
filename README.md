# RoadFuel

RoadFuel is a Django and Leaflet prototype that plans a driving route across the contiguous United States and estimates fuel purchases for a vehicle with a 500-mile range. Given an origin and destination, it returns road geometry, candidate fueling points along that route, an itemized purchase plan, and a total modeled fuel cost.

The price file used by this prototype contains synthetic demonstration values. Those numbers are model inputs for route planning. They are not live quotes, and the listed locations are not a verified inventory of real fuel stations.

## Problem

A long road trip can exceed a vehicle's tank range, so the planner has to choose where to buy fuel and how much to buy at each stop. RoadFuel treats that as a fixed-route optimization problem:

1. Obtain a driving route between two U.S. locations.
2. Place synthetic price points near that route using city or locality centers, because the source price file has no GPS coordinates.
3. Choose purchases that keep the vehicle within a 500-mile range while preferring cheaper reachable prices.

The result is a transparent planning estimate with explicit assumptions, suitable for inspecting the algorithm and the map, not for dispatch or pump-price decisions.

## Features

- JSON API that accepts city/state pairs or numeric coordinates and returns route GeoJSON, mileage, fuel use, origin purchase, en-route stops, and total modeled cost.
- Local city lookup and typeahead search from prebuilt GeoNames-derived files.
- Leaflet map at `/map/` with city search, example trips, route geometry, numbered stop markers, and a purchase table.
- One OSRM request for full route geometry and per-segment distances on a cache miss; a repeated request with the same endpoints is served from an in-process cache.
- Corridor matching that projects locality centers onto the driving line when they fall within 8 straight-line miles of the route.
- Greedy fueling that allows partial fills, respects a 50-gallon tank at 10 mpg, and returns HTTP 422 when a modeled gap exceeds 500 miles.
- Django unit tests covering optimization, matching, API error handling, caching, and city search.

## Technology stack

| Layer | Choice | Role |
|---|---|---|
| Application | Python, Django 6.1.4 | HTTP API, map page, local cache |
| Routing | OSRM driving API | Road geometry and distance |
| Map | Leaflet 1.9.4, USGS National Map tiles | Interactive route display |
| Place data | GeoNames via `geonamescache` and a locality snapshot | City and locality centers |
| Price data | Included CSV of synthetic prices | Demonstration fuel prices |
| Runtime data | `cities.json`, `city_suggestions.json`, `stations.json` | Local lookups with no database |

Django 6.1.4 requires Python 3.12 or later. The running application reads the prebuilt JSON files and does not need an API key or database migrations.

## Methodology

### Routing

City and state inputs are resolved from `routes/data/cities.json`. Coordinate inputs must be numeric and fall inside an approximate USA bounding box (`24 <= lat <= 72`, `-170 <= lon <= -66`). The API then requests one OSRM driving route with `overview=full`, `geometries=geojson`, and `annotations=distance`.

When the provider returns per-segment distances that align with the LineString and sum to the route total, those segment lengths are used for mileage along the road. Otherwise, geometry segment lengths are scaled so they add up to the provider's total distance. Successful routes are cached in Django's local-memory cache for one hour, keyed by the endpoint coordinates.

OSRM was chosen because it returns both a drawable road geometry and a driving distance from one request. City and station matching then stay local, which keeps the request path independent of a second geospatial service.

### Geospatial matching

The source price rows identify a truck-stop ID, name, address, city, state, and synthetic retail price. They do not include coordinates. The build step therefore attaches each matched row to a GeoNames city or locality center.

At request time, RoadFuel:

1. Keeps the lowest synthetic price among stations that share the same center.
2. Uses a 0.25-degree spatial grid to inspect centers near each route segment.
3. Projects each nearby center onto the segment with a local planar approximation, then measures the offset with a haversine distance.
4. Keeps a station when that offset is at most 8 miles, using the closest projection if the same station matches more than one segment.
5. Converts the projection into a route mile, scaled to the provider distance.

This is an approximation. A locality center can sit several miles from a highway, and a real roadside location can be missed if its city center falls outside the 8-mile corridor. The map draws the locality center as the stop marker and a dotted line to the projected point on the route.

### Fuel optimization

The vehicle model is fixed:

- 10 miles per gallon
- 500-mile range
- 50-gallon tank
- empty tank at the start

The origin price comes from `start_price_per_gallon` when supplied. Otherwise the planner uses the nearest priced locality within 50 miles; if several stations share that nearest distance, it uses the lowest listed price. Los Angeles has no priced locality within 50 miles in the current dataset, so a request from Los Angeles must include an origin price.

The optimizer walks the origin, matched stops in route order, and the destination. At each priced point it buys only the fuel still needed, using this rule:

- If a strictly cheaper location is reachable, buy enough to arrive there.
- Otherwise fill to the smaller of tank capacity and the fuel needed to finish.

The destination is treated as a free terminal point so the plan does not buy unused fuel for travel beyond the trip. Each purchase is rounded to four decimal gallons, costed at the listed price, and rounded half-up to cents. The reported total is the sum of those line items.

This greedy rule is the standard optimum for refueling on a fixed line with partial fills and a hard range limit. It is optimal for the matched points on the chosen route. It does not search alternate roads, detour mileage, or truck-specific restrictions.

### Why these choices

- **Local matching after one route fetch.** The expensive network step is the road geometry. Station search is a corridor query over a few thousand locality centers.
- **City centers instead of invented station GPS.** The price file has no coordinates, so the prototype labels every stop as `geonames_locality_center` and exposes the offset.
- **Synthetic prices, explicit assumptions.** The planner can still demonstrate range constraints, partial fills, and receipt arithmetic without claiming live market data.
- **In-process cache.** Repeated identical endpoint pairs avoid a second OSRM call during local use. The cache is per Django process and is not a shared production store.

## Architecture

```mermaid
flowchart LR
  Browser["Leaflet map<br/>/map/"] --> CitiesAPI["GET /api/cities/"]
  Browser --> RouteAPI["POST /api/route/"]
  Client["HTTP client"] --> RouteAPI
  CitiesAPI --> CityData["city_suggestions.json"]
  RouteAPI --> CityLookup["cities.json"]
  RouteAPI --> PriceLookup["Origin price from request<br/>or nearest listed locality"]
  RouteAPI --> Cache{"Route cache<br/>LocMemCache, 1 hour"}
  Cache -->|miss| OSRM["OSRM driving route"]
  Cache -->|hit| Planner["planner.py"]
  OSRM --> Planner
  Planner --> Stations["stations.json<br/>synthetic prices at locality centers"]
  Planner --> Match["8-mile corridor projection"]
  Match --> Fuel["Greedy 500-mile fueling"]
  Fuel --> Response["Route GeoJSON, stops, receipt"]
```

## Installation

From the project directory:

```bash
python -m venv .venv
```

Activate the environment:

```bash
# macOS / Linux
source .venv/bin/activate

# Windows PowerShell
.venv\Scripts\Activate.ps1
```

Install the application dependency and start the server:

```bash
pip install -r requirements.txt
python manage.py runserver
```

Open [http://127.0.0.1:8000/map/](http://127.0.0.1:8000/map/). The default map trip is Los Angeles to New York with a sample origin price of `$4.25` per gallon. Clear that field to use a nearby listed price when one exists within 50 miles.

Optional environment variables:

| Variable | Default | Purpose |
|---|---|---|
| `OSRM_BASE_URL` | `https://router.project-osrm.org` | OSRM instance used for driving routes |
| `DJANGO_SECRET_KEY` | local demo value | Django secret key |
| `DJANGO_ALLOWED_HOSTS` | `localhost,127.0.0.1,testserver` | Allowed hosts |
| `DJANGO_DEBUG` | off unless set to `1` | Debug mode |

## API example

```bash
curl -sS http://127.0.0.1:8000/api/route/ \
  -H "Content-Type: application/json" \
  -d "{\"start\":{\"city\":\"Los Angeles\",\"state\":\"CA\"},\"finish\":{\"city\":\"New York\",\"state\":\"NY\"},\"start_price_per_gallon\":4.25}"
```

`start` and `finish` also accept `{"lat": 34.0522, "lon": -118.2437}`. City and state are the more precise lookup, because coordinate input only checks the bounding box.

A successful response includes:

| Field | Meaning |
|---|---|
| `route_geojson` | Driving LineString from OSRM |
| `distance_miles` | Provider route distance, rounded to 2 decimals |
| `estimated_fuel_used_gallons` | Route miles divided by 10 mpg |
| `origin_purchase` | Gallons, listed price, and cost bought at the origin |
| `fuel_stops` | En-route purchases with station metadata and map coordinates |
| `total_fuel_cost_usd` | Sum of origin and en-route line-item costs |
| `origin_price_source` | Whether the origin price came from the request or a nearby listing |
| `notes` | Modeling assumptions returned with the plan |

Each fuel stop includes `coord` (locality center), `route_coord` (projection on the road), `route_mile`, `offset_miles`, and `coordinate_source`. Errors return an `error` field with a 4xx or 502 status. `GET /health/` returns `{"status": "ok"}`. A Postman collection with Los Angeles to Las Vegas and Los Angeles to New York requests is in `postman_collection.json`.

## Tests

```bash
python manage.py check
python manage.py test
```

`routes/tests.py` contains 15 Django `SimpleTestCase` tests:

**Fuel optimization**

- `test_no_stop_trip_buys_only_fuel_used_at_origin`
- `test_buys_just_enough_until_next_cheaper_station`
- `test_fails_when_gap_exceeds_range`
- `test_exact_range_is_reachable`
- `test_receipt_rounds_to_cents_from_displayed_gallons`

**Matching**

- `test_corridor_at_high_latitude_and_provider_mileage` checks that two stations sharing a center collapse to the cheaper listing, that the projection lands on the route, and that provider segment lengths are used for `route_mile`.

**API**

- `test_known_city_and_unknown_city`
- `test_api_uses_one_http_call_for_a_cache_miss_and_zero_for_a_hit`
- `test_missing_origin_price_rejected_before_routing`
- `test_osrm_no_route_response_returns_422`
- `test_malformed_routing_response_returns_502_and_can_retry`
- `test_bad_input_returns_400`

**City search**

- `test_default_choices_are_valid_route_locations`
- `test_city_search_disambiguates_by_state`
- `test_partial_city_search_and_unknown_city`

The API tests mock the OSRM HTTP call. `scripts/verify_live.py` is a separate live audit: it posts the two demo trips to the Django test client, checks that a cache miss makes one outbound routing request and an immediate repeat makes none, then audits geometry, station rows, projections, tank balance, and receipt totals. That script depends on the public OSRM service being reachable.

This repository does not currently include a GitHub Actions workflow. A useful portfolio addition is a CI job that installs `requirements.txt` and runs `python manage.py test`.

**Suggested media, not included here:** add a screenshot of `/map/` after a Los Angeles to New York plan, showing the route line, numbered locality markers, dotted offsets, and the purchase table. A short screen recording of the same flow, plus one `curl` request, would make the prototype easier to review. No screenshot or demo video is stored in this repository.

## Data provenance

| Source | What RoadFuel uses |
|---|---|
| `routes/data/fuel-prices-for-be-assessment.csv` | 8,151 rows with truck-stop ID, name, address, city, state, rack ID, and synthetic retail price. 7,531 rows are U.S. states; 620 rows use Canadian province codes and are excluded from the station build. |
| `geonamescache` with `min_city_population=500` | U.S. city lookup and the first pass of city/state matching |
| `routes/data/geonames_station_localities.csv` | 371 locality rows used when a priced city/state pair is missing from the primary city lookup |
| Built JSON | `cities.json`, `city_suggestions.json`, and `stations.json` with 6,567 unique priced station IDs |
| OSRM / OpenStreetMap | Driving geometry and distance |
| USGS The National Map | Basemap tiles on `/map/` |

Matching against the built city lookup covers 7,466 of 7,531 U.S. price rows. Of those matched rows, 530 use a city/state pair from the locality snapshot. The build keeps the lowest listed price when the same truck-stop ID appears more than once. Sixty-five U.S. rows remain unmatched.

To rebuild the JSON files from the included CSV and locality snapshot, install `geonamescache` and run:

```bash
pip install geonamescache==3.0.2
python scripts/build_data.py
```

`geonamescache` is required only for that rebuild; it is not listed in `requirements.txt`. To refresh the locality snapshot from a GeoNames `US.zip` archive:

```bash
python scripts/build_data.py --geonames-us /path/to/US.zip
```

The refresh step keeps a populated place only when the normalized primary or ASCII name matches exactly one GeoNames record in the supplied state.

GeoNames data is published under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). Road geometry is derived from OpenStreetMap via OSRM. The map attributes USGS and OpenStreetMap contributors.

## Limitations

- Prices are synthetic demonstration values. They have no timestamps, fuel-grade field, or claim to current pump prices.
- Station coordinates are city or locality centers, not surveyed pump locations. Offsets and missed corridor matches follow from that approximation.
- Mileage, range checks, and cost ignore detours from the driving line to a locality center.
- Routing uses the OSRM driving profile, with no truck height, weight, or hazmat restrictions.
- The public OSRM demo server can throttle or fail. Point `OSRM_BASE_URL` at another OSRM instance if needed.
- The route cache lives in local process memory and expires after one hour.
- City lookup includes Alaska, Hawaii, and the District of Columbia, while the priced station set covers the 48 contiguous states. Hawaii coordinates also fall outside the API bounding box.
- The API is unauthenticated and has no rate limiting.
- The optimizer is optimal only for the matched points on the single returned route.

## Next steps

- Add surveyed or geocoded coordinates for the synthetic price rows, then rematch with a true station-to-route distance.
- Record price timestamps and keep the UI language explicit that values are demonstration data unless a dated source is attached.
- Host a dedicated OSRM instance and replace the in-process cache with a shared cache if the app is deployed.
- Add GitHub Actions for `python manage.py test`, plus a screenshot and short demo recording of `/map/`.
- Add request rate limiting before any public deployment.
- Extend the cost model with detour mileage if stop access from the highway becomes part of the problem.
