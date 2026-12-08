#!/usr/bin/env python3
"""
Turns a raw (lat, lon) position into a readable place name, e.g.
"Windsor", or a named home base if one is configured (HOME_BASES).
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
            SELECT name, latitude, longitude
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
    name, place_lat, place_lon = best
    return name


def get_location_name(lat, lon) -> str:
    """
    The main entry point: give it a position, get back a readable
    place name. Checks known home bases first, then falls back to
    the nearest populated place.
    """
    if lat is None or lon is None:
        return "an unknown location"

    home_base = check_home_base(lat, lon)
    if home_base:
        return home_base

    place = nearest_place(lat, lon)
    return place if place else "an unknown location"


if __name__ == "__main__":
    # Quick manual test - run this file directly to sanity-check the
    # output against a few known coordinates before wiring it in.
    test_points = [
        ("Central London", 51.5074, -0.1278),
        ("Near Windsor", 51.4816, -0.6046),
        ("Scottish Borders", 55.753381, -3.071194),
    ] + [(f"Home base: {b['name']}", b["lat"], b["lon"]) for b in HOME_BASES]
    for label, lat, lon in test_points:
        print(f"{label}: {get_location_name(lat, lon)}")
