#!/usr/bin/env python3
"""Source patch: a 5-digit postal code is looked up only in the bot's country (structured Nominatim query).

Upstream geocodes a ZIP as the free-text query "<zip>, <default_country>". Nominatim does not read the ", DE" as a
country filter, so a number that is no German postal code lands abroad: "gwx 02173" (the Langenfeld phone area code,
21-12-2026) answered with the weather for Vilnius (LT-02173), "66127" would also match Druskininkai or Odesa.

Now the ZIP is sent as a structured query (postalcode + country). On a German bot (default_country DE) a code that
does not exist in Germany is tried in France next (SaarLorLux: 57000 Metz); Luxembourg codes have 4 digits and are not
ZIPs here. Nothing found -> (None, None), and gwx answers "not found" instead of falling through to a foreign place.
The cache key changes to "zip:<zip>:<cc>", so old wrong entries ("02173, DE" -> Vilnius) are no longer used.
Applies to gwx, prefix and solarforecast (all use geocode_zipcode / geocode_zipcode_sync).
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
    "async def geocode_zipcode(",
    '''def _zip_countries(default_country: Optional[str]) -> list:
    """(add-on) Countries a 5-digit postal code is looked up in, in order: the bot's own, then France on a German bot."""
    cc = (default_country or "US").strip() or "US"
    countries = [cc]
    if cc.upper() == "DE":
        countries.append("FR")
    return countries


async def geocode_zipcode(''',
)

patch(
    "modules/utils.py",
    '''        cache_query = f"{zipcode}, {default_country}"
        cached_lat, cached_lon = bot.db_manager.get_cached_geocoding(cache_query)
        if cached_lat is not None and cached_lon is not None:
            return cached_lat, cached_lon

        # Use rate-limited Nominatim to geocode the zipcode
        location = await rate_limited_nominatim_geocode(bot, cache_query, timeout=timeout)
        if location:
            # Cache the result for future use
            bot.db_manager.cache_geocoding(cache_query, location.latitude, location.longitude)
            return location.latitude, location.longitude
        else:
            return None, None''',
    '''        # (add-on) structured query restricted to the country, so "02173" does not become Vilnius
        zipcode = str(zipcode).strip()
        for cc in _zip_countries(default_country):
            cache_query = f"zip:{zipcode}:{cc.upper()}"
            cached_lat, cached_lon = bot.db_manager.get_cached_geocoding(cache_query)
            if cached_lat is not None and cached_lon is not None:
                return cached_lat, cached_lon
            location = await rate_limited_nominatim_geocode(
                bot, {"postalcode": zipcode, "country": cc}, timeout=timeout
            )
            if location:
                bot.db_manager.cache_geocoding(cache_query, location.latitude, location.longitude)
                return location.latitude, location.longitude
        return None, None''',
)

patch(
    "modules/utils.py",
    '''        cache_query = f"{zipcode}, {default_country}"
        cached_lat, cached_lon = bot.db_manager.get_cached_geocoding(cache_query)
        if cached_lat is not None and cached_lon is not None:
            return cached_lat, cached_lon

        # Use rate-limited Nominatim to geocode the zipcode
        location = rate_limited_nominatim_geocode_sync(bot, cache_query, timeout=timeout)
        if location:
            # Cache the result for future use
            bot.db_manager.cache_geocoding(cache_query, location.latitude, location.longitude)
            return location.latitude, location.longitude
        else:
            return None, None''',
    '''        # (add-on) structured query restricted to the country, so "02173" does not become Vilnius
        zipcode = str(zipcode).strip()
        for cc in _zip_countries(default_country):
            cache_query = f"zip:{zipcode}:{cc.upper()}"
            cached_lat, cached_lon = bot.db_manager.get_cached_geocoding(cache_query)
            if cached_lat is not None and cached_lon is not None:
                return cached_lat, cached_lon
            location = rate_limited_nominatim_geocode_sync(
                bot, {"postalcode": zipcode, "country": cc}, timeout=timeout
            )
            if location:
                bot.db_manager.cache_geocoding(cache_query, location.latitude, location.longitude)
                return location.latitude, location.longitude
        return None, None''',
)
