#!/usr/bin/env python3
"""
Turns a raw (lat, lon) position into a readable place name, e.g.
"Windsor", or a named home base if one is configured (HOME_BASES),
plus the region and country around it, e.g.
"Windsor, Berkshire, United Kingdom \U0001F1EC\U0001F1E7".
Run this file directly to sanity-check it against a few coordinates.
"""

import math
import sqlite3

from config import DB_PATH, HOME_BASES

# Named places (HOME_BASES env var). If a position is within
# radius_km of one of these, its name is reported instead of whatever
# nearby village the nearest-neighbour search would otherwise return -
# useful for bases or private sites with no town name of their own.


def haversine_km(lat1, lon1, lat2, lon2) -> float:
    """Great-circle distance between two points, in kilometres."""
    r = 6371.0  # Earth's radius in km
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = (math.sin(dphi / 2) ** 2
         + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2)
    return 2 * r * math.asin(math.sqrt(a))


def check_home_base(lat, lon):
    """Returns a home base name if the position is close enough to one, else None."""
    for base in HOME_BASES:
        distance = haversine_km(lat, lon, base["lat"], base["lon"])
        if distance <= base["radius_km"]:
            return base["name"]
    return None


def nearest_place(lat, lon):
    """
    Finds the nearest populated place to (lat, lon) using the
    'places' table built by step3a_setup_places.py.

    Starts with a small bounding box (cheap, uses the lat/lon
    indexes) and widens it in steps until it finds at least one
    candidate, then computes exact haversine distance only across
    that smaller set - avoids scanning all ~130,000 rows on every
    single lookup.
    """
    conn = sqlite3.connect(DB_PATH)
    rows = []

    for radius_km in (25, 100, 500, 2000):
        # Rough degrees-per-km conversion. Longitude degrees shrink
        # nearer the poles, so widen the longitude box using cos(lat).
        lat_delta = radius_km / 111.0
        lon_delta = radius_km / (111.0 * max(math.cos(math.radians(lat)), 0.1))

        rows = conn.execute("""
            SELECT name, latitude, longitude, country_code, admin1, admin2, country
            FROM places
            WHERE latitude BETWEEN ? AND ?
              AND longitude BETWEEN ? AND ?
        """, (lat - lat_delta, lat + lat_delta, lon - lon_delta, lon + lon_delta)).fetchall()

        if rows:
            break

    conn.close()

    if not rows:
        return None  # nothing found even at 2000km - very unlikely

    best = min(rows, key=lambda r: haversine_km(lat, lon, r[1], r[2]))
    name, _lat, _lon, country_code, admin1, admin2, country = best
    return {
        "name": name,
        "country_code": country_code or "",
        "admin1": admin1 or "",
        "admin2": admin2 or "",
        "country": country or "",
    }


# Countries where the second-level region (county) is the one people
# expect to see, e.g. "Dorset" rather than "England". Everywhere else
# the first level is used: US state, Canadian province, French region.
COUNTY_LEVEL_COUNTRIES = {"GB", "IE"}


def pick_region(place) -> str:
    if place["country_code"] in COUNTY_LEVEL_COUNTRIES and place["admin2"]:
        return place["admin2"]
    return place["admin1"] or place["admin2"]


def flag_emoji(country_code: str) -> str:
    """'GB' -> the UK flag emoji. Blank if the code isn't two letters."""
    code = (country_code or "").upper()
    if len(code) != 2 or not code.isalpha():
        return ""
    return "".join(chr(0x1F1E6 + ord(c) - ord("A")) for c in code)


def get_location_details(lat, lon) -> dict:
    """
    The main entry point: give it a position, get back a dict:
      name     - the town, or home base name ("St Leonards", "RAF Odiham")
      region   - county/state ("Dorset"), blank if unknown
      country  - "United Kingdom", blank if unknown
      flag     - flag emoji, blank if unknown
      full     - all of the above joined up:
                 "St Leonards, Dorset, United Kingdom <flag>"
    Home bases still use the nearest town's region and country.
    """
    unknown = {"name": "an unknown location", "region": "", "country": "",
               "flag": "", "full": "an unknown location"}
    if lat is None or lon is None:
        return unknown

    place = nearest_place(lat, lon)
    home_base = check_home_base(lat, lon)
    if not place:
        if home_base:
            return {**unknown, "name": home_base, "full": home_base}
        return unknown

    name = home_base or place["name"]
    region = pick_region(place)
    if region == name:
        region = ""  # avoid "London, London, United Kingdom"
    country = place["country"]
    flag = flag_emoji(place["country_code"])

    full = ", ".join(part for part in (name, region, country) if part)
    if flag:
        full = f"{full} {flag}"
    return {"name": name, "region": region, "country": country,
            "flag": flag, "full": full}


def get_location_name(lat, lon) -> str:
    """Just the town or home base name, e.g. "St Leonards"."""
    return get_location_details(lat, lon)["name"]


if __name__ == "__main__":
    # Quick manual test - run this file directly to sanity-check the
    # output against a few known coordinates before wiring it in.
    test_points = [
        ("Central London", 51.5074, -0.1278),
        ("Near Windsor", 51.4816, -0.6046),
        ("Scottish Borders", 55.753381, -3.071194),
    ] + [(f"Home base: {b['name']}", b["lat"], b["lon"]) for b in HOME_BASES]
    for label, lat, lon in test_points:
        print(f"{label}: {get_location_details(lat, lon)['full']}")
