from django.urls import path
from routes.views import city_search, health, map_page, route_api

urlpatterns = [
    path("api/route/", route_api),
    path("api/cities/", city_search),
    path("map/", map_page),
    path("health/", health),
]
