# Aircraft Tracker

[![Build and publish image](https://github.com/IanWesterGitHub/aircraft-tracker/actions/workflows/docker.yml/badge.svg?branch=main)](https://github.com/IanWesterGitHub/aircraft-tracker/actions/workflows/docker.yml)
[![License: MIT](https://img.shields.io/github/license/IanWesterGitHub/aircraft-tracker)](LICENSE)
[![Image on GHCR](https://img.shields.io/badge/image-ghcr.io-blue?logo=docker&logoColor=white)](https://github.com/IanWesterGitHub/aircraft-tracker/pkgs/container/aircraft-tracker)
[![Buy Me a Coffee](https://img.shields.io/badge/Buy%20Me%20a%20Coffee-FFDD00?logo=buymeacoffee&logoColor=black)](https://buymeacoffee.com/iangwebster)

Watches a list of aircraft anywhere in the world, detects confirmed takeoffs and
landings, and writes them to the log. Optionally, it also posts each event to X
with a map card and aircraft photo.

Runs as a single Python container. No API key is needed for the tracking itself.

## How it works

1. Polls [adsb.fi](https://adsb.fi) for each registration on your watchlist (rate-limited to 1 request/second).
2. Keeps each aircraft's confirmed state (airborne / on ground) in SQLite.
3. A state change must be seen on two consecutive polls to count, or the aircraft
   must drop out of coverage straight after the first sighting (confirmed by disappearance).
4. Events report the position from the **first** sighting of the change, not the confirming poll.
5. If an aircraft reappears low down after more than 2 hours of silence while still marked
   airborne, a missed landing is assumed and a fresh takeoff is reported.
6. The location is the nearest town or village from the offline GeoNames dataset, with its county
   or state and country, unless the position is inside one of your `HOME_BASES`.
7. A media card is drawn: an OpenStreetMap map with a pin pointing along the aircraft's heading,
   plus the aircraft photo from planespotters.net (with photographer credit), registration,
   place, time and key stats. Takeoffs are teal, landings amber. Landscape by default, or portrait.
8. After `POST_DELAY_SECONDS`, the event is posted to X, or just written to the log if
   posting is off. Events superseded by a later state change are dropped.

## Quick start (log only)

The image is published as `ghcr.io/ianwestergithub/aircraft-tracker` for amd64 (most NAS boxes
and PCs) and arm64 (Raspberry Pi 4/5).

1. Copy `compose.example.yaml` to `compose.yaml`, or paste it into a new stack in Dockhand or Portainer.
2. Set `WATCHLIST` and `CONTACT`. Leave `POST_TO_X` as `false`.
3. Deploy. On first start it downloads GeoNames and builds the place-name table (about a minute).

Events then appear in the container log, and the card images are saved in `data/media`.

Image tags: `latest` follows the main branch; version tags such as `1.0.0` are fixed releases.

Example log output:

```
Watching 2 aircraft, polling every 300s, post delay 10 min. Mode: LOG ONLY - events are written to the log, nothing is posted
[G-ABCD] first sighting - baseline recorded (on ground)
[G-ABCD] possible state change seen (1/2 polls) - not yet confirmed
[EVENT] G-ABCD TAKEOFF at Kidlington (confirmed via matched reading) - queued as id=1, due in 10 min
[LOG ONLY] G-ABCD has recently taken off at or near Kidlington and is currently at 1800 ft, heading 270°. (image: /app/data/media/event_1.jpg)
```

## Posting to X (optional)

1. Create an X developer app with **OAuth 1.0a, Read and Write** permissions. Set the app type to
   *Web App, Automated App or Bot*, and fill in the Callback URL and Website URL.
2. Generate the Access Token and Secret **after** setting the permissions. Tokens made before
   that stay read-only and give a 403 when posting.
3. Add the four `X_*` credentials, then run `python test_post.py` once inside the container
   (for example `docker exec -it aircraft-tracker python test_post.py`) to check they work.
   This makes one real post.
4. Set `POST_TO_X` to `true`.

The X API is pay-per-use. A plain post costs much less than one containing a link, so the
default post wording has no links in it. Check current rates in the X Developer Console.

## Building it yourself

```
docker build -t aircraft-tracker .
```

Or run it without Docker: Python 3.10+, `pip install -r requirements.txt`, set the variables, `python main.py`
(set `DATA_DIR` to a writable folder).

## Configuration

All settings are environment variables.

| Variable | Default | Notes |
|---|---|---|
| `WATCHLIST` | *required* | Comma-separated registrations, e.g. `G-ABCD, N12345` |
| `CONTACT` | *required* | Email or URL sent in the User-Agent. adsb.fi, OpenStreetMap and planespotters.net ask for one |
| `POLL_INTERVAL_SECONDS` | `300` | Time between polling rounds |
| `POST_DELAY_SECONDS` | `600` | Delay before posting, so posts don't give away a live position |
| `POST_TO_X` | `false` | `true` to post; otherwise events are only logged |
| `X_ACCOUNT_NAME` | blank | Shown on the card and in log lines, e.g. `@MyBot` |
| `X_API_KEY`, `X_API_SECRET`, `X_ACCESS_TOKEN`, `X_ACCESS_TOKEN_SECRET` | blank | Needed only for posting. Never commit these |
| `TWEET_TAKEOFF` | see below | Wording for takeoff posts |
| `TWEET_LANDING` | see below | Wording for landing posts |
| `MEDIA_CARD` | `true` | `false` skips the image (saves map and photo requests) |
| `CARD_LAYOUT` | `landscape` | `landscape` (1200×675, map with floating panel) or `portrait` (1080×1350, for mobile and Instagram) |
| `AIRCRAFT_PHOTOS` | `true` | `false` leaves the photo off the card |
| `HOME_BASES` | blank | Named places that override the town lookup: `Name:lat:lon:radius_km`, several separated by `;` |
| `MARKER_ICON` | blank | Path to a PNG pin icon (tip at bottom-centre). Blank uses the built-in heading pin |
| `MARKER_ICON_CREDIT` | blank | Credit shown on the map when your icon is used |
| `DATA_DIR` | `/app/data` | Where the database and images are kept |

### Post wording

Placeholders you can use in `TWEET_TAKEOFF` and `TWEET_LANDING`:

| Placeholder | Example |
|---|---|
| `{reg}` | `G-ABCD` |
| `{location}` | `Kidlington` |
| `{location_full}` | `Kidlington, Oxfordshire, United Kingdom 🇬🇧` |
| `{region}` | `Oxfordshire` (county in the UK and Ireland, state or province elsewhere; blank if unknown) |
| `{country}` | `United Kingdom` |
| `{flag}` | `🇬🇧` |
| `{altitude}` | `1800 ft` (or `low altitude` if unknown) |
| `{heading}` | `270°` (blank if unknown) |
| `{heading_suffix}` | `, heading 270°` (blank if unknown) |
| `{type}` | `A139` (blank if unknown) |

Defaults:

- Takeoff: `{reg} has recently taken off at or near {location_full} and is currently at {altitude}{heading_suffix}.`
- Landing: `{reg} has just landed at or near {location_full}`

## Files

| File | Purpose |
|---|---|
| `main.py` | The service: polling, detection, queueing, posting |
| `config.py` | Reads all settings from environment variables |
| `location_lookup.py` | Nearest-town lookup plus home-base override |
| `media_card.py` | Draws the post image (both layouts) |
| `fonts/` | Inter and Space Grotesk, used on the card (SIL Open Font License) |
| `setup_places.py` | Builds the GeoNames place table (run automatically on first start) |
| `x_poster.py` | Posts to X |
| `test_post.py` | One-off: posts a single test post to check X credentials |
| `Dockerfile`, `.github/workflows/docker.yml` | Image build, published to GHCR on each push to main |

## Data sources and terms

This project uses free services run by others. Please respect their terms:

- **adsb.fi**: aircraft positions. Open data is for personal, non-commercial use, with
  attribution. See the [adsb.fi open data terms](https://github.com/adsbfi/opendata).
  Consider [feeding adsb.fi](https://adsb.fi) if you have a receiver.
- **planespotters.net**: aircraft photos. Their [photo API terms](https://www.planespotters.net/photo/api)
  require the photographer to be credited next to the photo (done on the card) and set other
  conditions on how photos are used. Read them before posting, and set `AIRCRAFT_PHOTOS=false`
  if your use doesn't fit.
- **OpenStreetMap**: map tiles, used under the
  [tile usage policy](https://operations.osmfoundation.org/policies/tiles/). Keep the
  attribution on the card. This project fetches only a few tiles per event.
- **GeoNames**: place names, [CC BY 4.0](https://www.geonames.org/).
- **X**: posting, under the X Developer terms and its paid API.

## Responsible use

ADS-B data is public, but the people on board are not. Please don't use this to follow
private individuals, or to post positions in a way that could put anyone at risk. The
default 10-minute posting delay exists for that reason.

## Support this project

Aircraft Tracker is free to use. If you find it useful, you can buy me a coffee to help with development and hosting costs:

[![Buy Me a Coffee](https://img.shields.io/badge/Buy%20Me%20a%20Coffee-FFDD00?logo=buymeacoffee&logoColor=black)](https://buymeacoffee.com/iangwebster)

Donations support this software only. They don't pay for the data or photos, which come from the free services listed above.

## Credits

- Map data © OpenStreetMap contributors
- Place names © GeoNames
- Aircraft photos via planespotters.net, credited to each photographer
- Position data from adsb.fi
- Fonts: [Inter](https://github.com/rsms/inter) and [Space Grotesk](https://github.com/floriankarsten/space-grotesk), SIL Open Font License 1.1 (licences in `fonts/`)

## Licence

MIT. See [LICENSE](LICENSE). The bundled fonts keep their own licence (SIL OFL 1.1).
