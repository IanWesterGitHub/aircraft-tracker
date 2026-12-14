"""
All user settings, read from environment variables in one place.

Nothing personal is hard-coded here - every value that identifies a
particular user (watchlist, contact address, X account, home bases,
marker icon) comes from the environment. See the README for the full
list and defaults.
"""

import os
import sys


def _bool(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def _int(name: str, default: int) -> int:
    value = os.environ.get(name, "").strip()
    if not value:
        return default
    try:
        return int(value)
    except ValueError:
        sys.exit(f"Config error: {name} must be a whole number, got {value!r}")


def _str(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


# --- Storage ---------------------------------------------------------
DATA_DIR = _str("DATA_DIR", "/app/data")
DB_PATH = os.path.join(DATA_DIR, "tracker.db")
MEDIA_DIR = os.path.join(DATA_DIR, "media")

# --- Watchlist -------------------------------------------------------
# Comma-separated registrations, e.g. "G-ZABH, ZZ336, N12345"
WATCHLIST = [r.strip().upper() for r in _str("WATCHLIST").split(",") if r.strip()]

# --- Timing ----------------------------------------------------------
POLL_INTERVAL_SECONDS = _int("POLL_INTERVAL_SECONDS", 300)
# Delay between detecting an event and posting it. Defaults to 10 min
# so a post never gives away an aircraft's real-time position.
POST_DELAY_SECONDS = _int("POST_DELAY_SECONDS", 600)

# --- Contact (sent in the User-Agent) --------------------------------
# adsb.fi, OpenStreetMap and planespotters.net all ask for an
# identifying User-Agent with a contact email or URL; planespotters
# rejects requests without one.
CONTACT = _str("CONTACT")


def user_agent() -> str:
    contact = CONTACT
    if "@" in contact and not contact.startswith("mailto:"):
        contact = f"mailto:{contact}"
    return f"aircraft-tracker/1.0 (+{contact})"


HEADERS = {"User-Agent": user_agent()}

# --- Posting to X ----------------------------------------------------
POST_TO_X = _bool("POST_TO_X", False)
X_ACCOUNT_NAME = _str("X_ACCOUNT_NAME")
X_API_KEY = _str("X_API_KEY")
X_API_SECRET = _str("X_API_SECRET")
X_ACCESS_TOKEN = _str("X_ACCESS_TOKEN")
X_ACCESS_TOKEN_SECRET = _str("X_ACCESS_TOKEN_SECRET")

# Post wording. Placeholders: {reg} {location} {location_full} {region}
# {country} {flag} {altitude} {heading} {heading_suffix} {type}. See README for what each one produces.
TWEET_TAKEOFF = _str(
    "TWEET_TAKEOFF",
    "{reg} has recently taken off at or near {location_full} and is currently at {altitude}{heading_suffix}.",
)
TWEET_LANDING = _str("TWEET_LANDING", "{reg} has just landed at or near {location_full}")

# --- Media card ------------------------------------------------------
MEDIA_CARD = _bool("MEDIA_CARD", True)
# "landscape" (1200x675, default) or "portrait" (1080x1350)
CARD_LAYOUT = _str("CARD_LAYOUT", "landscape").lower()
if CARD_LAYOUT not in ("landscape", "portrait"):
    sys.exit(f"Config error: CARD_LAYOUT must be landscape or portrait, got {CARD_LAYOUT!r}")
AIRCRAFT_PHOTOS = _bool("AIRCRAFT_PHOTOS", True)
# Optional PNG pin icon (tip at bottom-centre). Blank = built-in marker.
MARKER_ICON = _str("MARKER_ICON")
# Credit shown on the map when MARKER_ICON is used, e.g. "Icon: I3oudness"
MARKER_ICON_CREDIT = _str("MARKER_ICON_CREDIT")

# --- Location naming -------------------------------------------------
# Optional named places that override the nearest-town lookup.
# Format: "Name:lat:lon:radius_km", several separated by ";"
# e.g. "RAF Odiham:51.2341:-0.9428:3;RAF Northolt:51.553:-0.418:3"
def _parse_home_bases(raw: str):
    bases = []
    for entry in raw.split(";"):
        entry = entry.strip()
        if not entry:
            continue
        try:
            name, lat, lon, radius = entry.rsplit(":", 3)
            bases.append({
                "name": name.strip(),
                "lat": float(lat),
                "lon": float(lon),
                "radius_km": float(radius),
            })
        except ValueError:
            sys.exit(f"Config error: HOME_BASES entry {entry!r} should be Name:lat:lon:radius_km")
    return bases


HOME_BASES = _parse_home_bases(_str("HOME_BASES"))


def validate_for_tracker():
    """Checks the settings the main service can't run without."""
    problems = []
    if not WATCHLIST:
        problems.append("WATCHLIST is empty - set it to a comma-separated list of registrations")
    if not CONTACT:
        problems.append("CONTACT is empty - set it to an email or URL (data providers require one)")
    if problems:
        for p in problems:
            print(f"Config error: {p}", file=sys.stderr)
        sys.exit(1)
