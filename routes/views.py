import json
import math
import os
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen

from django.core.cache import cache
from django.http import HttpResponse, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET
from .planner import RouteError, build_plan, city_suggestions, location, origin_price

OSRM_BASE = os.getenv("OSRM_BASE_URL", "https://router.project-osrm.org").rstrip("/")
NO_ROUTE_CODES = ("NoRoute", "NoSegment")


def driving_route(result):
    if isinstance(result, dict) and result.get("code") in NO_ROUTE_CODES:
        raise RouteError("No driving route was found between the locations.")
    try:
        if result["code"] == "Ok":
            road = result["routes"][0]
            distance = road["distance"]
            geometry = road["geometry"]
            coords = geometry["coordinates"]
            if (isinstance(distance, (int, float)) and math.isfinite(distance) and distance >= 0
                    and geometry["type"] == "LineString" and len(coords) >= 2
                    and all(isinstance(point, list) and len(point) == 2
                            and -180 <= point[0] <= 180 and -90 <= point[1] <= 90
                            for point in coords)):
                return road
    except (KeyError, IndexError, TypeError, OverflowError):
        pass
    raise RouteError("Routing service returned an invalid route.", 502)


def get_route(start, finish):
    endpoints = ";".join(f"{point[0]:.6f},{point[1]:.6f}" for point in [start, finish])
    key = f"osrm:full:{endpoints}"
    cached = cache.get(key)
    if cached is not None:
        return cached
    url = (f"{OSRM_BASE}/route/v1/driving/{quote(endpoints, safe=',;.-')}"
           "?overview=full&geometries=geojson&annotations=distance")
    req = Request(url, headers={"User-Agent": "spotter-fuel-assessment/1.0 (educational demo)"})
    try:
        with urlopen(req, timeout=12) as response:
            result = json.load(response)
    except HTTPError as exc:
        with exc:
            if exc.code in (400, 404):
                try:
                    error = json.load(exc)
                except (OSError, HTTPException, ValueError):
                    error = None
                if isinstance(error, dict) and error.get("code") in NO_ROUTE_CODES:
                    raise RouteError("No driving route was found between the locations.") from exc
        raise RouteError("Routing service unavailable.", 502) from exc
    except (OSError, HTTPException, ValueError) as exc:
        raise RouteError("Routing service unavailable.", 502) from exc
    road = driving_route(result)
    cache.set(key, road, 3600)
    return road


@csrf_exempt  # Stateless public assessment endpoint; it uses no cookies or sessions.
def route_api(request):
    if request.method != "POST":
        return JsonResponse({"error": "Use POST with JSON start and finish locations."}, status=405)
    try:
        if len(request.body) > 4096:
            raise RouteError("Request is too large.", 413)
        body = json.loads(request.body)
        if not isinstance(body, dict):
            raise RouteError("Request must be a JSON object.", 400)
        start, finish = location(body.get("start")), location(body.get("finish"))
        if start == finish:
            raise RouteError("Start and finish must differ.", 400)
        price = body.get("start_price_per_gallon")
        if price is not None:
            try:
                price = float(price)
                if not (0 < price < 30):
                    raise ValueError
            except (TypeError, ValueError, OverflowError):
                raise RouteError("start_price_per_gallon must be between 0 and 30.", 400) from None
        price, price_source = origin_price(start, price)
        result = build_plan(get_route(start, finish), start, finish, price, price_source)
        return JsonResponse(result)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({"error": "Invalid JSON body."}, status=400)
    except RouteError as exc:
        return JsonResponse({"error": str(exc)}, status=exc.status)


def health(request):
    return JsonResponse({"status": "ok"})


@require_GET
def city_search(request):
    query = request.GET.get("q", "").strip()
    return JsonResponse({"cities": city_suggestions(query) if len(query) <= 100 else []})


def map_page(request):
    return HttpResponse((Path(__file__).parent / "map.html").read_text(encoding="utf-8"),
                        content_type="text/html")
