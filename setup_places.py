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

GEONAMES_BASE = "https://download.geonames.org/export/dump/"
GEONAMES_URL = GEONAMES_BASE + "cities1000.zip"
# Lookup files that turn GeoNames' codes into readable names:
# "GB.ENG" -> "England", "GB.ENG.D7" -> "Dorset", "GB" -> "United Kingdom".
ADMIN1_URL = GEONAMES_BASE + "admin1CodesASCII.txt"
ADMIN2_URL = GEONAMES_BASE + "admin2Codes.txt"
COUNTRY_URL = GEONAMES_BASE + "countryInfo.txt"
from config import DB_PATH, HEADERS


def download_places() -> bytes:
    print("Downloading GeoNames cities1000 dataset...")
    response = requests.get(GEONAMES_URL, headers=HEADERS, timeout=120)
    response.raise_for_status()
    print(f"Downloaded {len(response.content) / 1024 / 1024:.1f} MB")
    return response.content


def download_text(url: str) -> str:
    response = requests.get(url, headers=HEADERS, timeout=120)
    response.raise_for_status()
    return response.content.decode("utf-8")


def load_code_names(text: str) -> dict:
    """Reads a GeoNames 'code<TAB>name<TAB>...' file into {code: name}."""
    names = {}
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) >= 2:
            names[parts[0]] = parts[1]
    return names


def load_country_names(text: str) -> dict:
    """countryInfo.txt: ISO code in column 0, country name in column 4."""
    names = {}
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) >= 5:
            names[parts[0]] = parts[4]
    return names


def download_lookups():
    print("Downloading GeoNames region and country names...")
    admin1 = load_code_names(download_text(ADMIN1_URL))
    admin2 = load_code_names(download_text(ADMIN2_URL))
    countries = load_country_names(download_text(COUNTRY_URL))
    return admin1, admin2, countries


def parse_places(zip_bytes: bytes, admin1=None, admin2=None, countries=None):
    """
    Extracts and reads the tab-separated place data from inside the
    zip, without needing to save it to disk first. GeoNames' file
    has no header row - we pick out only the columns we need by
    position: name, latitude, longitude, country code, region codes
    and population. Region and country codes are turned into names
    using the lookup files, e.g. "Dorset", "England", "United Kingdom".
    """
    admin1, admin2, countries = admin1 or {}, admin2 or {}, countries or {}
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        with zf.open("cities1000.txt") as f:
            text = io.TextIOWrapper(f, encoding="utf-8")
            reader = csv.reader(text, delimiter="\t")
            for row in reader:
                name = row[1]
                latitude = float(row[4])
                longitude = float(row[5])
                country_code = row[8]
                admin1_code = row[10]
                admin2_code = row[11]
                population = int(row[14]) if row[14] else 0
                admin1_name = admin1.get(f"{country_code}.{admin1_code}", "")
                admin2_name = (admin2.get(f"{country_code}.{admin1_code}.{admin2_code}", "")
                               if admin2_code else "")
                country_name = countries.get(country_code, "")
                yield (name, country_code, latitude, longitude, population,
                       admin1_name, admin2_name, country_name)


def build_table(conn: sqlite3.Connection, places):
    conn.execute("DROP TABLE IF EXISTS places")
    conn.execute("""
        CREATE TABLE places (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT,
            country_code TEXT,
            latitude REAL,
            longitude REAL,
            population INTEGER,
            admin1 TEXT,
            admin2 TEXT,
            country TEXT
        )
    """)
    conn.executemany(
        "INSERT INTO places (name, country_code, latitude, longitude, population, "
        "admin1, admin2, country) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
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
    admin1, admin2, countries = download_lookups()
    places = list(parse_places(zip_bytes, admin1, admin2, countries))
    print(f"Parsed {len(places)} populated places")

    conn = sqlite3.connect(DB_PATH)
    build_table(conn, places)
    conn.close()
    print("Done - 'places' table built in tracker.db")


if __name__ == "__main__":
    main()
