#!/usr/bin/env python3
"""
The full pipeline:

  poll aircraft -> detect confirmed takeoff/landing -> look up nearest
  place -> generate media card image -> compose post text -> queue
  with a delay -> post to X (or just log what WOULD be posted, if
  POST_TO_X is off or no X credentials are set)

All settings come from environment variables - see config.py and the
README.
"""

import os
import sys
import time
import sqlite3
import requests
from datetime import datetime, timezone, timedelta

import config
from config import (DB_PATH, MEDIA_DIR, HEADERS, POLL_INTERVAL_SECONDS,
                    POST_DELAY_SECONDS, POST_TO_X, X_ACCOUNT_NAME, WATCHLIST)
from location_lookup import get_location_details
from media_card import generate_media_card
from x_poster import post_to_x, x_credentials_present
import setup_places

CONFIRM_THRESHOLD = 2
MISSED_POLLS_TO_CONFIRM = 2
# If an aircraft is confirmed airborne but hasn't actually been SEEN
# in the feed for longer than this, don't blindly trust that old
# state on its next sighting - see the staleness check in
# process_aircraft.
STALE_AFTER_SECONDS = 2 * 60 * 60
# Below this altitude, a reappearance after a long silence looks like
# a fresh takeoff rather than the same flight continuing through an
# ordinary coverage gap (e.g. a long cruise leg over open water,
# which can easily be silent for hours at high altitude and is NOT
# a missed landing+takeoff - only low + stale together count).
LOW_ALTITUDE_REAPPEARANCE_FT = 3000

# adsb.fi allows 1 request per second. The gap is timed from when the
# previous reply arrived, not from when that request was sent: a request
# that is slow to connect reaches adsb.fi late, so timing from the send
# can let the next one land less than a second behind it (HTTP 429).
MIN_REQUEST_INTERVAL_SECONDS = 1.5
_last_request_finished = None


def _rate_limited_get(url: str):
    global _last_request_finished
    if _last_request_finished is not None:
        elapsed = time.monotonic() - _last_request_finished
        if elapsed < MIN_REQUEST_INTERVAL_SECONDS:
            time.sleep(MIN_REQUEST_INTERVAL_SECONDS - elapsed)
    try:
        return requests.get(url, headers=HEADERS, timeout=10)
    finally:
        # Also runs if the request fails or times out
        _last_request_finished = time.monotonic()


def lookup_aircraft(registration: str):
    url = f"https://opendata.adsb.fi/api/v2/registration/{registration}"
    response = _rate_limited_get(url)
    if response.status_code == 429:
        print(f"[{registration}] got 429 despite spacing - waiting 5s and retrying once")
        time.sleep(5)
        response = _rate_limited_get(url)
    response.raise_for_status()
    data = response.json()
    aircraft_list = data.get("ac", [])
    return aircraft_list[0] if aircraft_list else None


def is_on_ground(aircraft: dict) -> bool:
    return aircraft.get("alt_baro") == "ground"


def get_position(aircraft: dict):
    lat = aircraft.get("lat")
    lon = aircraft.get("lon")
    if lat is None or lon is None:
        last_position = aircraft.get("lastPosition", {})
        lat = last_position.get("lat", lat)
        lon = last_position.get("lon", lon)
    return lat, lon


def get_connection():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def ensure_schema(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS aircraft_state (
            registration TEXT PRIMARY KEY,
            hex TEXT,
            confirmed_on_ground INTEGER,
            candidate_on_ground INTEGER,
            candidate_count INTEGER DEFAULT 0,
            altitude TEXT,
            groundspeed REAL,
            heading REAL,
            lat REAL,
            lon REAL,
            last_updated TEXT
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            registration TEXT,
            event_type TEXT,
            event_time TEXT,
            altitude TEXT,
            groundspeed REAL,
            heading REAL,
            lat REAL,
            lon REAL
        )
    """)
    for column, coltype in [
        ("location", "TEXT"),
        ("aircraft_type", "TEXT"),
        ("media_path", "TEXT"),
        ("tweet_text", "TEXT"),
        ("post_after", "TEXT"),
        ("status", "TEXT DEFAULT 'pending'"),
        ("confirmed_via", "TEXT"),
    ]:
        try:
            conn.execute(f"ALTER TABLE events ADD COLUMN {column} {coltype}")
        except sqlite3.OperationalError:
            pass

    for column, coltype in [
        ("missed_polls_while_candidate", "INTEGER DEFAULT 0"),
        # These four freeze the aircraft's position/telemetry from the
        # moment a candidate transition is FIRST observed, and are left
        # untouched on every subsequent poll while that same candidate
        # is still pending - unlike the plain altitude/lat/lon columns
        # above, which get overwritten every poll regardless. Events
        # are built from these frozen values, not from whatever the
        # aircraft is doing by the time confirmation completes.
        ("candidate_altitude", "TEXT"),
        ("candidate_groundspeed", "REAL"),
        ("candidate_heading", "REAL"),
        ("candidate_lat", "REAL"),
        ("candidate_lon", "REAL"),
        ("candidate_aircraft_type", "TEXT"),
    ]:
        try:
            conn.execute(f"ALTER TABLE aircraft_state ADD COLUMN {column} {coltype}")
        except sqlite3.OperationalError:
            pass
    conn.commit()


class _SafeDict(dict):
    """Leaves unknown {placeholders} in a template as-is instead of crashing."""
    def __missing__(self, key):
        return "{" + key + "}"


def compose_tweet_text(event: dict) -> str:
    altitude = event.get("altitude")
    heading = event.get("heading")
    heading_txt = f"{heading:.0f}\u00b0" if heading is not None else ""
    values = _SafeDict(
        reg=event["registration"],
        location=event["location"],
        location_full=event.get("location_full") or event["location"],
        region=event.get("region") or "",
        country=event.get("country") or "",
        flag=event.get("flag") or "",
        altitude=f"{altitude} ft" if altitude not in ("ground", "?", None, "None") else "low altitude",
        heading=heading_txt,
        heading_suffix=f", heading {heading_txt}" if heading_txt else "",
        type=event.get("aircraft_type") or "",
    )

    if event["event_type"] == "takeoff":
        return config.TWEET_TAKEOFF.format_map(values)
    if event["event_type"] == "landing":
        return config.TWEET_LANDING.format_map(values)
    return f"{values['reg']}: {event['event_type']} near {values['location']}."


def _format_delay(seconds: int) -> str:
    if seconds < 60:
        return f"{seconds}s"
    minutes, secs = divmod(seconds, 60)
    return f"{minutes} min" if secs == 0 else f"{minutes} min {secs}s"


def process_aircraft(conn, registration: str):
    aircraft = lookup_aircraft(registration)

    if aircraft is None:
        handle_not_visible(conn, registration)
        return

    current_on_ground = is_on_ground(aircraft)
    altitude = aircraft.get("alt_baro", "?")
    groundspeed = aircraft.get("gs")
    heading = aircraft.get("track")
    lat, lon = get_position(aircraft)
    hex_code = aircraft.get("hex", "?")
    aircraft_type = aircraft.get("t") or None
    now = datetime.now(timezone.utc).isoformat()

    row = conn.execute(
        "SELECT * FROM aircraft_state WHERE registration = ?", (registration,)
    ).fetchone()

    if row is None:
        conn.execute("""
            INSERT INTO aircraft_state
                (registration, hex, confirmed_on_ground, candidate_on_ground,
                 candidate_count, missed_polls_while_candidate, altitude, groundspeed,
                 heading, lat, lon, last_updated)
            VALUES (?, ?, ?, NULL, 0, 0, ?, ?, ?, ?, ?, ?)
        """, (registration, hex_code, int(current_on_ground),
              str(altitude), groundspeed, heading, lat, lon, now))
        conn.commit()
        print(f"[{registration}] first sighting - baseline recorded "
              f"({'on ground' if current_on_ground else 'airborne'})")
        return

    confirmed_on_ground = row["confirmed_on_ground"]

    if int(current_on_ground) == confirmed_on_ground:
        if not current_on_ground:
            # Still/again airborne as far as our stored state knows.
            # But if it's been a long time since we actually SAW this
            # aircraft, and it's reappearing at low altitude, that's
            # not "still flying the same flight" - it's almost
            # certainly landed and taken off again while completely
            # out of coverage, without ever showing an on-ground
            # reading for our candidate system to catch. We have no
            # location for the landing we missed, so we don't invent
            # one - we just note it honestly and treat this
            # reappearance as a fresh takeoff.
            gap_seconds = 0
            try:
                last_seen = datetime.fromisoformat(row["last_updated"])
                gap_seconds = (datetime.now(timezone.utc) - last_seen).total_seconds()
            except (TypeError, ValueError):
                pass

            altitude_numeric = None
            try:
                altitude_numeric = float(altitude)
            except (TypeError, ValueError):
                pass

            if (gap_seconds > STALE_AFTER_SECONDS and altitude_numeric is not None
                    and altitude_numeric < LOW_ALTITUDE_REAPPEARANCE_FT):
                print(f"[{registration}] reappeared airborne at {altitude}ft after "
                      f"{gap_seconds / 3600:.1f}h of silence (was confirmed airborne) - "
                      f"a landing and takeoff were likely missed during the gap; "
                      f"treating this as a new takeoff")

                conn.execute("""
                    UPDATE aircraft_state
                    SET candidate_on_ground = NULL, candidate_count = 0,
                        missed_polls_while_candidate = 0,
                        candidate_altitude = NULL, candidate_groundspeed = NULL, candidate_heading = NULL,
                        candidate_lat = NULL, candidate_lon = NULL, candidate_aircraft_type = NULL,
                        altitude = ?, groundspeed = ?, heading = ?, lat = ?, lon = ?,
                        last_updated = ?
                    WHERE registration = ?
                """, (str(altitude), groundspeed, heading, lat, lon, now, registration))
                conn.commit()

                queue_event(conn, registration, "takeoff", now, altitude, groundspeed,
                            heading, lat, lon, aircraft_type,
                            confirmed_via="reappeared after long gap")
                return

        conn.execute("""
            UPDATE aircraft_state
            SET candidate_on_ground = NULL, candidate_count = 0,
                missed_polls_while_candidate = 0,
                altitude = ?, groundspeed = ?, heading = ?, lat = ?, lon = ?,
                last_updated = ?
            WHERE registration = ?
        """, (str(altitude), groundspeed, heading, lat, lon, now, registration))
        conn.commit()
        status = "on ground" if current_on_ground else "airborne"
        print(f"[{registration}] steady - {status}, alt={altitude} gs={groundspeed} hdg={heading}")
        return

    is_new_candidate = row["candidate_on_ground"] != int(current_on_ground)

    if is_new_candidate:
        new_count = 1
    else:
        new_count = row["candidate_count"] + 1

    if new_count >= CONFIRM_THRESHOLD:
        event_type = "landing" if current_on_ground else "takeoff"

        # Use the FIRST-observed snapshot for the event, not this
        # confirming poll's fresh reading. If this candidate has been
        # building up over more than one poll, that snapshot is already
        # frozen in row[...] from when it was first set. If this is a
        # brand-new candidate that happens to confirm immediately
        # (only possible if CONFIRM_THRESHOLD == 1), this poll IS the
        # first sighting, so use it directly.
        if is_new_candidate:
            event_altitude, event_groundspeed, event_heading = altitude, groundspeed, heading
            event_lat, event_lon, event_aircraft_type = lat, lon, aircraft_type
        else:
            # Prefer the frozen first-sighting values, but fall back to
            # this confirming poll's live data for any field the
            # snapshot is missing - adsb.fi sometimes sends a partial
            # update (e.g. altitude/heading present but no position fix
            # yet), and a gap like that shouldn't propagate all the way
            # through to an "unknown location" tweet or a crashed card
            # when a perfectly good fallback value is sitting right here.
            event_altitude = row["candidate_altitude"] if row["candidate_altitude"] not in (None, "?") else altitude
            event_groundspeed = row["candidate_groundspeed"] if row["candidate_groundspeed"] is not None else groundspeed
            event_heading = row["candidate_heading"] if row["candidate_heading"] is not None else heading
            event_lat = row["candidate_lat"] if row["candidate_lat"] is not None else lat
            event_lon = row["candidate_lon"] if row["candidate_lon"] is not None else lon
            event_aircraft_type = row["candidate_aircraft_type"] or aircraft_type

        conn.execute("""
            UPDATE aircraft_state
            SET confirmed_on_ground = ?, candidate_on_ground = NULL, candidate_count = 0,
                missed_polls_while_candidate = 0,
                candidate_altitude = NULL, candidate_groundspeed = NULL, candidate_heading = NULL,
                candidate_lat = NULL, candidate_lon = NULL, candidate_aircraft_type = NULL,
                altitude = ?, groundspeed = ?, heading = ?, lat = ?, lon = ?,
                last_updated = ?
            WHERE registration = ?
        """, (int(current_on_ground), str(altitude), groundspeed, heading, lat, lon, now, registration))
        conn.commit()

        queue_event(conn, registration, event_type, now, event_altitude, event_groundspeed,
                    event_heading, event_lat, event_lon, event_aircraft_type,
                    confirmed_via="matched reading")
    else:
        if is_new_candidate:
            # First sighting of this candidate - freeze the snapshot.
            conn.execute("""
                UPDATE aircraft_state
                SET candidate_on_ground = ?, candidate_count = ?, missed_polls_while_candidate = 0,
                    candidate_altitude = ?, candidate_groundspeed = ?, candidate_heading = ?,
                    candidate_lat = ?, candidate_lon = ?, candidate_aircraft_type = ?,
                    altitude = ?, groundspeed = ?, heading = ?, lat = ?, lon = ?,
                    last_updated = ?
                WHERE registration = ?
            """, (int(current_on_ground), new_count, str(altitude), groundspeed, heading,
                  lat, lon, aircraft_type,
                  str(altitude), groundspeed, heading, lat, lon, now, registration))
        else:
            # Still building toward confirmation (only reachable if
            # CONFIRM_THRESHOLD > 2) - leave the frozen snapshot alone,
            # just bump the counter and refresh the general "last known"
            # telemetry used for other purposes.
            conn.execute("""
                UPDATE aircraft_state
                SET candidate_count = ?, missed_polls_while_candidate = 0,
                    altitude = ?, groundspeed = ?, heading = ?, lat = ?, lon = ?,
                    last_updated = ?
                WHERE registration = ?
            """, (new_count, str(altitude), groundspeed, heading, lat, lon, now, registration))
        conn.commit()
        print(f"[{registration}] possible state change seen ({new_count}/{CONFIRM_THRESHOLD} polls) "
              f"- not yet confirmed")


def handle_not_visible(conn, registration: str):
    row = conn.execute(
        "SELECT * FROM aircraft_state WHERE registration = ?", (registration,)
    ).fetchone()

    if row is None or row["candidate_on_ground"] is None:
        # print(f"[{registration}] not currently visible in the feed")
        return

    missed = row["missed_polls_while_candidate"] + 1

    if missed >= MISSED_POLLS_TO_CONFIRM:
        event_type = "landing" if row["candidate_on_ground"] else "takeoff"
        now = datetime.now(timezone.utc).isoformat()

        conn.execute("""
            UPDATE aircraft_state
            SET confirmed_on_ground = ?, candidate_on_ground = NULL, candidate_count = 0,
                missed_polls_while_candidate = 0,
                candidate_altitude = NULL, candidate_groundspeed = NULL, candidate_heading = NULL,
                candidate_lat = NULL, candidate_lon = NULL, candidate_aircraft_type = NULL,
                last_updated = ?
            WHERE registration = ?
        """, (row["candidate_on_ground"], now, registration))
        conn.commit()

        print(f"[{registration}] went out of coverage after a pending {event_type} candidate "
              f"- confirming via disappearance rather than a second matching reading")

        queue_event(conn, registration, event_type, now, row["candidate_altitude"],
                    row["candidate_groundspeed"], row["candidate_heading"],
                    row["candidate_lat"], row["candidate_lon"],
                    aircraft_type=row["candidate_aircraft_type"], confirmed_via="disappearance")
    else:
        conn.execute("""
            UPDATE aircraft_state
            SET missed_polls_while_candidate = ?
            WHERE registration = ?
        """, (missed, registration))
        conn.commit()
        print(f"[{registration}] not visible while a state change was pending "
              f"({missed}/{MISSED_POLLS_TO_CONFIRM} missed polls before confirming by disappearance)")


def queue_event(conn, registration, event_type, event_time, altitude,
                 groundspeed, heading, lat, lon, aircraft_type, confirmed_via):
    place = get_location_details(lat, lon)
    location = place["name"]
    post_after = (datetime.now(timezone.utc) + timedelta(seconds=POST_DELAY_SECONDS)).isoformat()

    cursor = conn.execute("""
        INSERT INTO events
            (registration, event_type, event_time, altitude, groundspeed, heading,
             lat, lon, location, aircraft_type, post_after, status, confirmed_via)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?)
    """, (registration, event_type, event_time, str(altitude), groundspeed, heading,
          lat, lon, location, aircraft_type, post_after, confirmed_via))
    event_id = cursor.lastrowid
    conn.commit()

    event_dict = {
        "registration": registration,
        "event_type": event_type,
        "event_time": event_time,
        "lat": lat,
        "lon": lon,
        "altitude": altitude,
        "groundspeed": groundspeed,
        "heading": heading,
        "location": location,
        "location_full": place["full"],
        "region": place["region"],
        "country": place["country"],
        "flag": place["flag"],
        "aircraft_type": aircraft_type,
    }

    media_path = None
    if config.MEDIA_CARD:
        os.makedirs(MEDIA_DIR, exist_ok=True)
        media_path = os.path.join(MEDIA_DIR, f"event_{event_id}.jpg")
        try:
            generate_media_card(event_dict, media_path)
        except Exception as exc:
            print(f"[{registration}] media card generation failed: {exc}")
            media_path = None

    tweet_text = compose_tweet_text(event_dict)

    conn.execute(
        "UPDATE events SET media_path = ?, tweet_text = ? WHERE id = ?",
        (media_path, tweet_text, event_id)
    )
    conn.commit()

    print(f"[EVENT] {registration} {event_type.upper()} at {location} "
          f"(confirmed via {confirmed_via}) - queued as id={event_id}, "
          f"due in {_format_delay(POST_DELAY_SECONDS)}")


def process_due_events(conn):
    now = datetime.now(timezone.utc).isoformat()
    rows = conn.execute(
        "SELECT * FROM events WHERE status = 'pending' AND post_after <= ?", (now,)
    ).fetchall()

    for row in rows:
        state_row = conn.execute(
            "SELECT confirmed_on_ground FROM aircraft_state WHERE registration = ?",
            (row["registration"],)
        ).fetchone()
        expected_on_ground = 1 if row["event_type"] == "landing" else 0

        if state_row and state_row["confirmed_on_ground"] != expected_on_ground:
            conn.execute("UPDATE events SET status = 'superseded' WHERE id = ?", (row["id"],))
            conn.commit()
            print(f"[{row['registration']}] event id={row['id']} superseded by a later "
                  f"state change - not posting")
            continue

        if POST_TO_X:
            if not x_credentials_present():
                print(f"[{row['registration']}] POST_TO_X is on but X credentials are "
                      f"missing - logging only for id={row['id']}")
                conn.execute("UPDATE events SET status = 'dry_run' WHERE id = ?", (row["id"],))
                conn.commit()
                print(f"[LOG ONLY] {row['tweet_text']}")
                continue
            try:
                post_to_x(row["tweet_text"], row["media_path"])
                conn.execute("UPDATE events SET status = 'posted' WHERE id = ?", (row["id"],))
                conn.commit()
                print(f"[POSTED to {X_ACCOUNT_NAME or 'X'}] {row['tweet_text']}")
            except Exception as exc:
                conn.execute("UPDATE events SET status = 'failed' WHERE id = ?", (row["id"],))
                conn.commit()
                print(f"[{row['registration']}] posting to X failed for id={row['id']}: {exc}",
                      file=sys.stderr)
        else:
            conn.execute("UPDATE events SET status = 'dry_run' WHERE id = ?", (row["id"],))
            conn.commit()
            target = f" - would post to {X_ACCOUNT_NAME}" if X_ACCOUNT_NAME else ""
            print(f"[LOG ONLY{target}] {row['tweet_text']} (image: {row['media_path']})")


def places_table_current() -> bool:
    """True if the places table exists and has the region/country columns."""
    if not os.path.exists(DB_PATH):
        return False
    conn = sqlite3.connect(DB_PATH)
    try:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(places)")}
        return {"admin1", "admin2", "country"} <= columns
    finally:
        conn.close()


def main():
    config.validate_for_tracker()
    os.makedirs(config.DATA_DIR, exist_ok=True)
    os.makedirs(MEDIA_DIR, exist_ok=True)

    if not places_table_current():
        print("Place-name table missing or out of date - building it now (one-off, about 1 minute)...")
        setup_places.main()

    conn = get_connection()
    ensure_schema(conn)

    if POST_TO_X and x_credentials_present():
        mode = f"LIVE POSTING to {X_ACCOUNT_NAME or 'X'}"
    elif POST_TO_X:
        mode = "LOG ONLY - POST_TO_X is on but X credentials are missing"
    else:
        mode = "LOG ONLY - events are written to the log, nothing is posted"
    print(f"Watching {len(WATCHLIST)} aircraft, polling every {POLL_INTERVAL_SECONDS}s, "
          f"post delay {_format_delay(POST_DELAY_SECONDS)}. Mode: {mode}")

    while True:
        for registration in WATCHLIST:
            try:
                process_aircraft(conn, registration)
            except Exception as exc:
                print(f"[{registration}] error during check: {exc}", file=sys.stderr)

        try:
            process_due_events(conn)
        except Exception as exc:
            print(f"error processing due events: {exc}", file=sys.stderr)

        time.sleep(POLL_INTERVAL_SECONDS)


if __name__ == "__main__":
    main()
