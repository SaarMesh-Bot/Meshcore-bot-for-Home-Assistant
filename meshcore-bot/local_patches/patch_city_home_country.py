#!/usr/bin/env python3
"""Source patch: a bare place name prefers a place in the bot's country near the bot (gwx, sync geocoding).

Upstream geocodes a place name without country first worldwide and takes Nominatim's top hit, so that "Tokyo" is not
a hamlet. For ordinary German place names that top hit is often abroad: "gwx Kirchdorf" (21-12-2026) answered with
Spišské Podhradie, SK (German name Kirchdrauf), "Homburg" and "Neunkirchen" land in Alsace/Lorraine.

Now, on a non-US bot, if the worldwide hit is not a major place (Nominatim importance < 0.65; Rome 0.86, Vienna 0.83,
Metz 0.69, Kirchdrauf 0.50, Homburg/Alsace 0.56), the name is looked up again as a settlement in the bot's own
country, ranked towards the bot's position (viewbox around [Bot] bot_latitude/bot_longitude, not bounded). If that
finds something, it is used. "Rom", "Wien", "Paris", "Metz" stay where they were; "Homburg" is Homburg (Saar),
"Neunkirchen" Neunkirchen (Saar). If the worldwide hit is itself one of the home-country candidates it is kept (Langenfeld stays
Langenfeld (Rheinland), not a village near Mayen). A country given by the user ("Kirchdorf, AT") still wins, as before.
The viewbox is about +-65 km around the bot (a wider one let Neunkirchen/Westerwald win over Neunkirchen/Saar).

Upstream's "major cities" shortcut is a list of US towns ("Paris" -> Paris, TX; "Berlin" -> Berlin, NH ...); it is now
only used on a US bot (default_country US), in geocode_city and geocode_city_sync.
One extra Nominatim request (rate-limited) only for names whose worldwide hit is not a major place.
"""
import pathlib
import sys

ROOT = pathlib.Path.cwd()


def patch(path: str, old: str, new: str) -> None:
    p = ROOT / path
    text = p.read_text()
    count = text.count(old)
    if count != 1:
        sys.exit(
            f"PATCH FAILED - anchor text found {count} time(s) in {path} "
            f"(expected 1; upstream code likely changed):\n{old!r}"
        )
    p.write_text(text.replace(old, new))
    print(f"Patched {path}")


patch(
    "modules/utils.py",
    "def geocode_city_sync(bot: Any, city: str, default_state: Optional[str] = None,",
    '''def _home_country_place(bot: Any, city: str, global_location: Any, default_country: Optional[str], timeout: int = 10) -> Any:
    """(add-on) The place in the bot's own country, near the bot, unless the worldwide hit is a major place.

    Returns a geopy Location (with raw['address']) or None to keep upstream's worldwide result.
    """
    cc = (default_country or "").strip().lower()
    if not cc or cc == "us":
        return None
    try:
        importance = float((global_location.raw or {}).get("importance") or 0) if global_location else 0.0
    except Exception:
        importance = 0.0
    if importance >= 0.65:
        return None
    kwargs = dict(exactly_one=False, limit=5, country_codes=cc, featuretype="settlement", addressdetails=True,
                  timeout=timeout)
    try:
        blat = bot.config.getfloat('Bot', 'bot_latitude', fallback=None)
        blon = bot.config.getfloat('Bot', 'bot_longitude', fallback=None)
    except Exception:
        blat = blon = None
    if blat is not None and blon is not None and (blat or blon):
        kwargs["viewbox"] = [(blat - 0.6, blon - 0.9), (blat + 0.6, blon + 0.9)]
        kwargs["bounded"] = False
    try:
        if hasattr(bot, 'nominatim_rate_limiter'):
            bot.nominatim_rate_limiter.wait_and_request_sync()
        candidates = get_nominatim_geocoder(timeout=timeout).geocode(city, **kwargs) or []
    except Exception as e:
        bot.logger.debug(f"Home-country geocoding failed for {city}: {e}")
        return None
    if not candidates:
        return None
    if global_location is not None:
        # the worldwide hit is itself one of the home-country places (Langenfeld -> Langenfeld (Rheinland)): keep it
        for c in candidates:
            if abs(c.latitude - global_location.latitude) < 0.03 and abs(c.longitude - global_location.longitude) < 0.05:
                return None
    return candidates[0]


def geocode_city_sync(bot: Any, city: str, default_state: Optional[str] = None,''',
)

patch(
    "modules/utils.py",
    """        if not state_abbr and not country_name:
            location = rate_limited_nominatim_geocode_sync(bot, city_clean, timeout=timeout)
            if location:""",
    """        if not state_abbr and not country_name:
            location = rate_limited_nominatim_geocode_sync(bot, city_clean, timeout=timeout)
            # (add-on) prefer the place in the bot's country near the bot unless the worldwide hit is a major place
            home = _home_country_place(bot, city_clean, location, default_country, timeout)
            if home is not None:
                return home.latitude, home.longitude, ((home.raw or {}).get('address') or {}) if include_address_info else None
            if location:""",
)

p = ROOT / "modules/utils.py"
text = p.read_text()
old = "        major_city_queries = get_major_city_queries(city_clean, state_abbr)\n"
new = ("        # (add-on) the major-city list is US towns (Paris -> Paris, TX); only on a US bot\n"
       "        major_city_queries = (get_major_city_queries(city_clean, state_abbr)\n"
       "                              if str(default_country or 'US').strip().upper() in ('US', 'USA') else [])\n")
if text.count(old) != 2:
    sys.exit(f"PATCH FAILED - major_city_queries anchor found {text.count(old)} time(s) in modules/utils.py (expected 2)")
p.write_text(text.replace(old, new))
print("Patched modules/utils.py (major cities US only)")
