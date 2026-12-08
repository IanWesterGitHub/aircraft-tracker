#!/usr/bin/env python3
"""
Builds the image attached to each post: an OpenStreetMap map with a
heading-aware pin at the aircraft's position, plus the aircraft photo
(with photographer credit), registration, place, time and key stats.

Two layouts (CARD_LAYOUT env var):
  landscape (default) - 1200x675, full-bleed map with a floating panel
  portrait            - 1080x1350, map on top, details panel below

This does NOT touch X at all - it just writes a JPEG to disk. Run this
file directly to render sample cards for a quick visual check.
"""

import io
import math
import os
from datetime import datetime

import requests
from PIL import Image, ImageDraw, ImageFont, ImageOps

import config

HEADERS = config.HEADERS
TILE_SIZE = 256
MAP_ZOOM = 11

# Overlays (panels, text, pins) are drawn at SCALE x size and shrunk
# at the end, which gives smooth anti-aliased edges - Pillow's shapes
# are otherwise jagged.
SCALE = 2

# --- Colours ---------------------------------------------------------
PANEL = (17, 20, 24)
TEXT = (255, 255, 255)
TEXT_SOFT = (213, 219, 225)
TEXT_MUTED = (154, 163, 173)
# Pre-blended (panel + 7% white): drawing a see-through colour onto the
# overlay would replace the panel underneath rather than blend with it.
CHIP = (35, 38, 42, 255)
PANEL_ALPHA = 240
EVENT_COLOURS = {
    "takeoff": (20, 184, 166),   # teal
    "landing": (245, 158, 11),   # amber
}
EVENT_TEXT = (4, 32, 28)

# --- Fonts -----------------------------------------------------------
# Inter and Space Grotesk ship in ./fonts (SIL Open Font License).
# Falls back to DejaVu if they're missing.
_HERE = os.path.dirname(os.path.abspath(__file__))
_FONT_FILES = {
    "regular": [os.path.join(_HERE, "fonts", "Inter-Regular.ttf"),
                "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"],
    "semibold": [os.path.join(_HERE, "fonts", "Inter-SemiBold.ttf"),
                 "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"],
    "bold": [os.path.join(_HERE, "fonts", "Inter-Bold.ttf"),
             "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"],
    "display": [os.path.join(_HERE, "fonts", "SpaceGrotesk-Bold.ttf"),
                "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"],
}
_font_cache = {}


def font(style: str, size: float):
    """Returns a font at `size` (in 1x pixels), already scaled for drawing."""
    key = (style, size)
    if key not in _font_cache:
        px = int(round(size * SCALE))
        for path in _FONT_FILES[style]:
            if os.path.exists(path):
                _font_cache[key] = ImageFont.truetype(path, px)
                break
        else:
            _font_cache[key] = ImageFont.load_default(px)
    return _font_cache[key]


# ---------- Map tiles ------------------------------------------------

def latlon_to_pixel(lat, lon, zoom):
    """Converts lat/lon into a global pixel coordinate at a given zoom level."""
    lat_rad = math.radians(lat)
    n = 2 ** zoom
    x = (lon + 180.0) / 360.0 * n * TILE_SIZE
    y = (1.0 - math.log(math.tan(lat_rad) + 1 / math.cos(lat_rad)) / math.pi) / 2.0 * n * TILE_SIZE
    return x, y


def fetch_tile(x_tile, y_tile, zoom):
    """Downloads a single OSM tile, or returns a plain grey square if it fails."""
    url = f"https://tile.openstreetmap.org/{zoom}/{x_tile}/{y_tile}.png"
    try:
        response = requests.get(url, headers=HEADERS, timeout=10)
        response.raise_for_status()
        return Image.open(io.BytesIO(response.content)).convert("RGB")
    except Exception:
        return Image.new("RGB", (TILE_SIZE, TILE_SIZE), (60, 60, 60))


def build_basemap(lat, lon, width, height, anchor_x, anchor_y, zoom=MAP_ZOOM):
    """
    Builds a stitched map of width x height with (lat, lon) sitting at
    pixel (anchor_x, anchor_y) - not necessarily the centre, so the
    aircraft can sit in the open part of the map beside a panel.
    """
    px, py = latlon_to_pixel(lat, lon, zoom)
    left = px - anchor_x
    top = py - anchor_y

    first_tile_x = int(left // TILE_SIZE)
    first_tile_y = int(top // TILE_SIZE)
    tiles_across = int(width // TILE_SIZE) + 2
    tiles_down = int(height // TILE_SIZE) + 2

    canvas = Image.new("RGB", (tiles_across * TILE_SIZE, tiles_down * TILE_SIZE))
    for tx in range(tiles_across):
        for ty in range(tiles_down):
            tile = fetch_tile(first_tile_x + tx, first_tile_y + ty, zoom)
            canvas.paste(tile, (tx * TILE_SIZE, ty * TILE_SIZE))

    offset_x = int(left - first_tile_x * TILE_SIZE)
    offset_y = int(top - first_tile_y * TILE_SIZE)
    return canvas.crop((offset_x, offset_y, offset_x + width, offset_y + height))


# ---------- Aircraft photo -------------------------------------------

def fetch_aircraft_photo(registration):
    """
    Looks up a photo of this aircraft via planespotters.net's public
    photo API. Returns (image, photographer) or (None, None) if
    unavailable - no photo on file, API unreachable, unexpected
    response shape, or AIRCRAFT_PHOTOS switched off.

    planespotters.net's terms require the photographer to be credited
    in visible text next to the photo - both layouts do that.
    """
    if not config.AIRCRAFT_PHOTOS:
        return None, None

    url = f"https://api.planespotters.net/pub/photos/reg/{registration}"
    try:
        response = requests.get(url, headers=HEADERS, timeout=10)
        response.raise_for_status()
        photos = response.json().get("photos", [])
        if not photos:
            return None, None
        photo_url = photos[0].get("thumbnail_large", {}).get("src")
        if not photo_url:
            return None, None
        photographer = photos[0].get("photographer") or "unknown"
        photo_response = requests.get(photo_url, headers=HEADERS, timeout=10)
        photo_response.raise_for_status()
        image = Image.open(io.BytesIO(photo_response.content)).convert("RGB")
        return image, photographer
    except Exception as exc:
        print(f"Photo lookup failed for {registration}: {exc}")
        return None, None


# ---------- Drawing helpers (all coordinates in 1x pixels) -----------

class Overlay:
    """A transparent layer drawn at SCALE x, shrunk onto the card at the end."""

    def __init__(self, width, height):
        self.width, self.height = width, height
        self.image = Image.new("RGBA", (width * SCALE, height * SCALE), (0, 0, 0, 0))
        self.draw = ImageDraw.Draw(self.image)

    @staticmethod
    def _s(*values):
        return [int(round(v * SCALE)) for v in values]

    def rect(self, x, y, w, h, fill, radius=0):
        box = self._s(x, y, x + w, y + h)
        if radius:
            self.draw.rounded_rectangle(box, radius=radius * SCALE, fill=fill)
        else:
            self.draw.rectangle(box, fill=fill)

    def text(self, x, y, value, style, size, fill, anchor="la"):
        self.draw.text(self._s(x, y), value, font=font(style, size), fill=fill, anchor=anchor)

    def width_of(self, value, style, size):
        return self.draw.textlength(value, font=font(style, size)) / SCALE

    def fit(self, value, style, size, max_width):
        """Shortens text with an ellipsis until it fits max_width."""
        if self.width_of(value, style, size) <= max_width:
            return value
        while value and self.width_of(value + "…", style, size) > max_width:
            value = value[:-1]
        return value + "…"

    def pill(self, x, y, value, style, size, fill, text_fill, pad_x, pad_y):
        """Rounded label; returns its width."""
        w = self.width_of(value, style, size) + 2 * pad_x
        h = size * 1.2 + 2 * pad_y
        self.rect(x, y, w, h, fill, radius=h / 2)
        self.text(x + pad_x, y + h / 2, value, style, size, text_fill, anchor="lm")
        return w

    def photo(self, img, x, y, w, h, radius):
        fitted = ImageOps.fit(img, (w * SCALE, h * SCALE), Image.LANCZOS).convert("RGBA")
        mask = Image.new("L", fitted.size, 0)
        ImageDraw.Draw(mask).rounded_rectangle([0, 0, fitted.width - 1, fitted.height - 1],
                                               radius=radius * SCALE, fill=255)
        self.image.paste(fitted, (int(x * SCALE), int(y * SCALE)), mask)

    def heading_pin(self, cx, cy, heading, colour, size=1.0):
        """Dot with a halo and a small arrow pointing along `heading`."""
        r_halo, r_dot, ring = 30 * size, 12 * size, 4 * size
        self.draw.ellipse(self._s(cx - r_halo, cy - r_halo, cx + r_halo, cy + r_halo),
                          fill=colour + (56,))
        if heading is not None:
            a = math.radians(heading)

            def pt(dist, offset_deg):
                ang = a + math.radians(offset_deg)
                return (cx + dist * math.sin(ang), cy - dist * math.cos(ang))

            tip, left, right = pt(38 * size, 0), pt(19 * size, -34), pt(19 * size, 34)
            darker = tuple(int(c * 0.6) for c in colour)
            self.draw.polygon([tuple(self._s(*p)) for p in (tip, left, right)], fill=darker)
        self.draw.ellipse(self._s(cx - r_dot - ring, cy - r_dot - ring, cx + r_dot + ring, cy + r_dot + ring),
                          fill=(255, 255, 255))
        self.draw.ellipse(self._s(cx - r_dot, cy - r_dot, cx + r_dot, cy + r_dot), fill=colour)

    def flatten_onto(self, base: Image.Image):
        small = self.image.resize((self.width, self.height), Image.LANCZOS)
        return Image.alpha_composite(base.convert("RGBA"), small).convert("RGB")


def load_marker_icon(size_px: int):
    """Loads the MARKER_ICON image if one is configured, else None."""
    if not config.MARKER_ICON:
        return None
    try:
        img = Image.open(config.MARKER_ICON).convert("RGBA")
        return img.resize((size_px, size_px), Image.LANCZOS)
    except Exception as exc:
        print(f"Marker icon load failed ({config.MARKER_ICON}): {exc} - using built-in pin")
        return None


def draw_marker(base: Image.Image, overlay: Overlay, cx, cy, heading, colour, size=1.0) -> bool:
    """
    Puts the marker at (cx, cy). Uses MARKER_ICON (tip at bottom-centre)
    if configured, otherwise the heading pin. Returns True if the custom
    icon was used, so its credit can be shown.
    """
    icon = load_marker_icon(int(56 * size))
    if icon is None:
        overlay.heading_pin(cx, cy, heading, colour, size)
        return False
    base.paste(icon, (int(cx - icon.width / 2), int(cy - icon.height)), icon)
    return True


def map_or_placeholder(event, width, height, anchor_x, anchor_y):
    if event.get("lat") is None or event.get("lon") is None:
        img = Image.new("RGB", (width, height), (40, 44, 50))
        ImageDraw.Draw(img).text((anchor_x, anchor_y), "Position unavailable",
                                 font=font("regular", 22 / SCALE),
                                 fill=(160, 160, 160), anchor="mm")
        return img, False
    return build_basemap(event["lat"], event["lon"], width, height, anchor_x, anchor_y), True


def attribution(overlay: Overlay, right, bottom, size, used_icon):
    text = "© OpenStreetMap contributors"
    if used_icon and config.MARKER_ICON_CREDIT:
        text += f" | {config.MARKER_ICON_CREDIT}"
    pad_x, pad_y = size * 0.7, size * 0.35
    w = overlay.width_of(text, "regular", size) + 2 * pad_x
    h = size * 1.2 + 2 * pad_y
    overlay.rect(right - w, bottom - h, w, h, (255, 255, 255, 217))
    overlay.text(right - w + pad_x, bottom - h / 2, text, "regular", size, (51, 51, 51), anchor="lm")


# ---------- Text values ----------------------------------------------

def card_values(event: dict) -> dict:
    altitude = event.get("altitude")
    if altitude in ("ground", "?", None, "None"):
        alt = "Ground" if altitude == "ground" else "-"
    else:
        try:
            alt = f"{float(altitude):,.0f} ft"
        except (TypeError, ValueError):
            alt = str(altitude)

    when = event.get("event_time")
    try:
        dt = datetime.fromisoformat(when)
        when_txt = f"{dt:%a} {dt.day} {dt:%b} · {dt:%H:%M} UTC"
    except (TypeError, ValueError):
        when_txt = ""

    gs = event.get("groundspeed")
    hdg = event.get("heading")
    return {
        "event": event["event_type"].upper(),
        "colour": EVENT_COLOURS.get(event["event_type"], (59, 130, 246)),
        "when": when_txt,
        "reg": event["registration"],
        "place": f"near {event['location']}" if event.get("location") else "",
        "stats": [
            ("ALTITUDE", alt),
            ("SPEED", f"{gs:.0f} kt" if gs else "-"),
            ("HEADING", f"{hdg:.0f}°" if hdg is not None else "-"),
            ("TYPE", event.get("aircraft_type") or "-"),
        ],
    }


# ---------- Layout: landscape (default) ------------------------------

def render_landscape(event, photo, photographer):
    W, H = 1200, 675
    PANEL_X, PANEL_Y, PANEL_W = 28, 28, 360
    v = card_values(event)

    # Put the aircraft in the middle of the open map, right of the panel.
    anchor_x, anchor_y = (PANEL_X + PANEL_W + W) // 2, H // 2
    base, has_position = map_or_placeholder(event, W, H, anchor_x, anchor_y)
    ov = Overlay(W, H)

    used_icon = False
    if has_position:
        used_icon = draw_marker(base, ov, anchor_x, anchor_y, event.get("heading"), v["colour"])
        attribution(ov, W, H, 11, used_icon)

    x = PANEL_X + 16
    inner_w = PANEL_W - 32
    y = PANEL_Y + 16
    chip_w, chip_h, gap = (inner_w - 8) / 2, 58, 8

    # The panel hugs its content, so a card with no photo isn't half empty.
    photo_h = int(inner_w * 2 / 3)
    content_h = (photo_h + 34 if photo is not None else 0) + 38 + 50 + 40 + 2 * chip_h + gap
    ov.rect(PANEL_X, PANEL_Y, PANEL_W, content_h + 32, PANEL + (PANEL_ALPHA,), radius=20)

    if photo is not None:
        ov.photo(photo, x, y, inner_w, photo_h, radius=12)
        y += photo_h + 6
        credit_text(ov, x, y, photographer, 11, inner_w)
        y += 14 + 14

    pill_w = ov.pill(x, y, v["event"], "bold", 12, v["colour"], EVENT_TEXT, 10, 5)
    ov.text(x + pill_w + 10, y + 12.2, v["when"], "regular", 13, (195, 202, 209), anchor="lm")
    y += 24 + 14

    ov.text(x, y, ov.fit(v["reg"], "display", 44, inner_w), "display", 44, TEXT)
    y += 50
    ov.text(x, y, ov.fit(v["place"], "regular", 18, inner_w), "regular", 18, TEXT_SOFT)
    y += 24 + 16

    for i, (label, value) in enumerate(v["stats"]):
        cx = x + (i % 2) * (chip_w + gap)
        cy = y + (i // 2) * (chip_h + gap)
        ov.rect(cx, cy, chip_w, chip_h, CHIP, radius=10)
        ov.text(cx + 12, cy + 10, label, "semibold", 11, TEXT_MUTED)
        ov.text(cx + 12, cy + 27, ov.fit(value, "semibold", 20, chip_w - 24), "semibold", 20, TEXT)

    if config.X_ACCOUNT_NAME:
        name = config.X_ACCOUNT_NAME
        w = ov.width_of(name, "semibold", 14) + 28
        ov.pill(W - 28 - w, 28, name, "semibold", 14, PANEL + (217,), TEXT, 14, 8)

    return ov.flatten_onto(base)


# ---------- Layout: portrait -----------------------------------------

def render_portrait(event, photo, photographer):
    W, H, MAP_H = 1080, 1350, 820
    PAD_X = 48
    v = card_values(event)

    card = Image.new("RGB", (W, H), PANEL)
    mapimg, has_position = map_or_placeholder(event, W, MAP_H, W // 2, MAP_H // 2)
    card.paste(mapimg, (0, 0))
    ov = Overlay(W, H)

    used_icon = False
    if has_position:
        used_icon = draw_marker(card, ov, W // 2, MAP_H // 2, event.get("heading"), v["colour"], size=1.25)
        attribution(ov, W, MAP_H, 14, used_icon)

    pill_w = ov.pill(40, 40, v["event"], "bold", 18, v["colour"], EVENT_TEXT, 16, 8)
    if v["when"]:
        ov.pill(40 + pill_w + 12, 40, v["when"], "regular", 18, PANEL + (217,), TEXT, 16, 8)

    y = MAP_H + 44
    text_x = PAD_X
    if photo is not None:
        ov.photo(photo, PAD_X, y, 360, 240, radius=16)
        credit_text(ov, PAD_X, y + 248, photographer, 13, 360)
        text_x = PAD_X + 360 + 32
    text_w = W - PAD_X - text_x

    ov.text(text_x, y - 4, ov.fit(v["reg"], "display", 80, text_w), "display", 80, TEXT)
    ov.text(text_x, y + 96, ov.fit(v["place"], "semibold", 32, text_w), "semibold", 32, TEXT_SOFT)
    if event.get("aircraft_type"):
        ov.text(text_x, y + 146, event["aircraft_type"], "regular", 20, TEXT_MUTED)

    y += 268 + 28 if photo is not None else 190 + 28
    inner_w = W - 2 * PAD_X
    gap = 16
    chip_w, chip_h = (inner_w - 3 * gap) / 4, 94
    for i, (label, value) in enumerate(v["stats"]):
        cx = PAD_X + i * (chip_w + gap)
        ov.rect(cx, y, chip_w, chip_h, CHIP, radius=14)
        ov.text(cx + 20, y + 18, label, "semibold", 14, TEXT_MUTED)
        ov.text(cx + 20, y + 40, ov.fit(value, "display", 34, chip_w - 40), "display", 34, TEXT)
    y += chip_h + 28

    footer = " · ".join(p for p in (config.X_ACCOUNT_NAME, "Position data: adsb.fi") if p)
    ov.text(PAD_X, y, footer, "regular", 15, TEXT_MUTED)

    return ov.flatten_onto(card)


def credit_text(ov: Overlay, x, y, photographer, size, max_width):
    """'Photo © name / planespotters.net' - shortens only the name."""
    prefix, suffix = "Photo © ", " / planespotters.net"
    room = max_width - ov.width_of(prefix + suffix, "regular", size)
    name = ov.fit(photographer or "unknown", "regular", size, room)
    ov.text(x, y, prefix + name + suffix, "regular", size, TEXT_MUTED)


# ---------- Entry point ----------------------------------------------

def generate_media_card(event: dict, output_path: str) -> str:
    """
    event needs: registration, event_type ('takeoff'/'landing'), lat,
    lon, altitude, groundspeed, heading, location; optional
    aircraft_type and event_time (ISO 8601, UTC).
    """
    photo, photographer = fetch_aircraft_photo(event["registration"])
    if config.CARD_LAYOUT == "portrait":
        card = render_portrait(event, photo, photographer)
    else:
        card = render_landscape(event, photo, photographer)
    card.save(output_path, "JPEG", quality=90)
    return output_path


if __name__ == "__main__":
    sample = {
        "registration": "G-XXEE",
        "event_type": "takeoff",
        "event_time": "2026-12-08T14:32:00+00:00",
        "lat": 51.7536,
        "lon": -1.5836,
        "altitude": 2300,
        "groundspeed": 180.0,
        "heading": 271.4,
        "location": "Brize Norton",
        "aircraft_type": "A139",
    }
    out = os.path.join(config.DATA_DIR, f"test_card_{config.CARD_LAYOUT}.jpg")
    print(f"Saved test card to {generate_media_card(sample, out)}")
