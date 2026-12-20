"""Rebuild lookup files from the supplied CSV and offline GeoNames data."""
import argparse
import csv
import io
import json
import unicodedata
from collections import defaultdict
from pathlib import Path
from zipfile import ZipFile

import geonamescache

DATA = Path(__file__).resolve().parents[1] / "routes" / "data"
SOURCE = DATA / "fuel-prices-for-be-assessment.csv"
LOCALITIES = DATA / "geonames_station_localities.csv"
LOCALITY_FIELDS = ["city", "state", "geoname_id", "geoname_name", "lon", "lat"]
POPULATED_PLACES = {"PPL", "PPLA", "PPLA2", "PPLA3", "PPLA4", "PPLA5", "PPLC", "PPLX", "PPLL", "PPLS"}


def city_lookup(geo, states):
    cities = [city for city in geo.get_cities().values()
              if city["countrycode"] == "US" and city["admin1code"] in states]
    cities.sort(key=lambda city: city["population"], reverse=True)
    lookup = {}
    suggestions = {}
    # Prefer official names to aliases when both use the same string.
    for use_aliases in (False, True):
        for city in cities:
            names = city["alternatenames"] if use_aliases else [city["name"]]
            coord = [round(city["longitude"], 5), round(city["latitude"], 5)]
            for name in names:
                name = name.strip()
                state = city["admin1code"]
                key = f"{name.casefold()}|{state}"
                lookup.setdefault(key, coord)
                if not use_aliases:
                    suggestions.setdefault(key, [name, state])
    return lookup, suggestions


def normalized_name(name):
    return "".join(char for char in unicodedata.normalize("NFKD", name.casefold()) if char.isalnum())


def refresh_localities(archive_path, missing):
    keys = {(normalized_name(city), state) for city, state in missing}
    matches = defaultdict(dict)
    with ZipFile(archive_path) as archive, archive.open("US.txt") as records:
        for line in io.TextIOWrapper(records, encoding="utf-8"):
            fields = line.split("\t")
            feature_class, feature_code, state = fields[6], fields[7], fields[10]
            if feature_class != "P" or feature_code not in POPULATED_PLACES:
                continue
            geoname_id, name, ascii_name = fields[:3]
            for alias in (name, ascii_name):
                key = (normalized_name(alias), state)
                if key in keys:
                    matches[key][geoname_id] = (geoname_id, name, fields[5], fields[4])

    with LOCALITIES.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(LOCALITY_FIELDS)
        for city, state in sorted(missing):
            places = matches[(normalized_name(city), state)]
            if len(places) == 1:
                writer.writerow((city, state, *next(iter(places.values()))))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--geonames-us", type=Path, help="Refresh the locality snapshot from GeoNames US.zip")
    args = parser.parse_args()
    geo = geonamescache.GeonamesCache(min_city_population=500)
    states = set(geo.get_us_states())
    lookup, suggestions = city_lookup(geo, states)
    with SOURCE.open(newline="", encoding="utf-8-sig") as stream:
        rows = [row for row in csv.DictReader(stream)
                if row["State"].strip().upper() in states and row["Retail Price"].strip()]
    if args.geonames_us:
        missing = {(row["City"].strip(), row["State"].strip().upper()) for row in rows
                   if f"{row['City'].strip().casefold()}|{row['State'].strip().upper()}" not in lookup}
        refresh_localities(args.geonames_us, missing)

    localities = {}
    with LOCALITIES.open(newline="", encoding="utf-8") as stream:
        for row in csv.DictReader(stream):
            city, state = row["city"], row["state"]
            key = f"{city.casefold()}|{state}"
            localities[key] = [round(float(row["lon"]), 5), round(float(row["lat"]), 5)]
            suggestions.setdefault(key, [city, state])

    station_by_id = {}
    matched = recovered = 0
    for row in rows:
        city = row["City"].strip()
        state = row["State"].strip().upper()
        key = f"{city.casefold()}|{state}"
        coord = lookup.get(key) or localities.get(key)
        if coord is None:
            continue
        matched += 1
        recovered += key not in lookup
        try:
            price = float(row["Retail Price"])
        except ValueError:
            continue
        if not 0 < price < 30:
            continue
        station_id = row["OPIS Truckstop ID"].strip()
        station = {"id": station_id, "name": row["Truckstop Name"].strip(),
                   "address": row["Address"].strip(), "city": city, "state": state,
                   "price": price, "coord": coord}
        if station_id not in station_by_id or price < station_by_id[station_id]["price"]:
            station_by_id[station_id] = station

    lookup.update({key: coord for key, coord in localities.items() if key not in lookup})
    (DATA / "cities.json").write_text(json.dumps(lookup, separators=(",", ":")), encoding="utf-8")
    (DATA / "city_suggestions.json").write_text(
        json.dumps(list(suggestions.values()), separators=(",", ":"), ensure_ascii=False), encoding="utf-8"
    )
    (DATA / "stations.json").write_text(
        json.dumps(list(station_by_id.values()), separators=(",", ":")), encoding="utf-8"
    )
    print(f"US rows: {len(rows)}; matched rows: {matched} ({recovered} from locality snapshot); "
          f"unique priced stations: {len(station_by_id)}")


if __name__ == "__main__":
    main()
