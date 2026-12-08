#!/usr/bin/env python3
"""
One-off setup. main.py runs this automatically on first start if the
places table is missing; you can also run it by hand to refresh it.

Downloads GeoNames "cities1000" - a free, offline dataset of every
populated place worldwide with 1,000+ people - and loads it into a
'places' table in the same tracker.db used by the main script. This
gives us a "nearest town/village" lookup with no external API, no
key, and no rate limit, since it all runs locally afterwards.
"""

import csv
import io
import os
import sqlite3
import zipfile
import requests

GEONAMES_URL = "https://download.geonames.org/export/dump/cities1000.zip"
from config import DB_PATH, HEADERS


def download_places() -> bytes:
    print("Downloading GeoNames cities1000 dataset...")
    response = requests.get(GEONAMES_URL, headers=HEADERS, timeout=120)
    response.raise_for_status()
    print(f"Downloaded {len(response.content) / 1024 / 1024:.1f} MB")
    return response.content


def parse_places(zip_bytes: bytes):
    """
    Extracts and reads the tab-separated place data from inside the
    zip, without needing to save it to disk first. GeoNames' file
    has no header row - we pick out only the columns we need by
    position: name, latitude, longitude, country code, population.
    """
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        with zf.open("cities1000.txt") as f:
            text = io.TextIOWrapper(f, encoding="utf-8")
            reader = csv.reader(text, delimiter="\t")
            for row in reader:
                name = row[1]
                latitude = float(row[4])
                longitude = float(row[5])
                country_code = row[8]
                population = int(row[14]) if row[14] else 0
                yield (name, country_code, latitude, longitude, population)


def build_table(conn: sqlite3.Connection, places):
    conn.execute("DROP TABLE IF EXISTS places")
    conn.execute("""
        CREATE TABLE places (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT,
            country_code TEXT,
            latitude REAL,
            longitude REAL,
            population INTEGER
        )
    """)
    conn.executemany(
        "INSERT INTO places (name, country_code, latitude, longitude, population) "
        "VALUES (?, ?, ?, ?, ?)",
        places
    )
    # Indexes make the bounding-box search in location_lookup.py fast -
    # without these, every lookup would have to scan all ~130,000 rows.
    conn.execute("CREATE INDEX idx_places_lat ON places(latitude)")
    conn.execute("CREATE INDEX idx_places_lon ON places(longitude)")
    conn.commit()


def main():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    zip_bytes = download_places()
    places = list(parse_places(zip_bytes))
    print(f"Parsed {len(places)} populated places")

    conn = sqlite3.connect(DB_PATH)
    build_table(conn, places)
    conn.close()
    print("Done - 'places' table built in tracker.db")


if __name__ == "__main__":
    main()
