#!/usr/bin/env python3
"""Turn the add-on options (/data/options.json) into the bot's config.ini.

Usage: generate_config.py <options.json> <config.ini> [data_dir]

Every option has a default here, so a missing or partially filled options file
(for example right after an upgrade) still produces a valid config instead of
crashing the bot.
"""
import configparser
import json
import os
import sqlite3
import sys

# Commands whose section name is not simply name.title() + "_Command"
# (see BaseCommand._derive_config_section_name in the bot).
CAMEL_CASE = {"dadjoke": "DadJoke", "webviewer": "WebViewer"}


# The bot name always ends with this, so people (and other bots) can see at a
# glance that a message comes from a bot. Not optional: it is appended
# automatically to whatever name is configured.
BOT_SUFFIX = "|\U0001F916"  # |🤖


def advert_hours(value) -> int:
    """0 = off; otherwise at least 3 hours (like the repeater firmware), at most a week."""
    try:
        h = int(float(value))
    except (TypeError, ValueError):
        return 12
    return 0 if h <= 0 else max(3, min(168, h))


def bot_name(name: str) -> str:
    # Strip any robot emoji / pipe the user typed at the end (with or without
    # the variation selector), so "Bot", "Bot 🤖" and "Bot|🤖" all become
    # "Bot|🤖" and never "Bot🤖|🤖".
    name = (name or "").strip().rstrip(" |\U0001F916\ufe0f")
    return (name or "MeshCoreBot") + BOT_SUFFIX


# Commands that stay off unless listed in commands.enable (they need internet
# services or are rarely wanted).
DEFAULT_OFF = ("airplanes", "worldcup")
# Commands that only make sense in one country (their data source covers only that country). They start off on an
# installation whose weather.default_country is another country; the card can still switch them on.
COUNTRY_ONLY = {
    # The NL-only commands (KNMI, Buienradar, RDW, NS, P2000, NL-Alert, ...) are removed from the SaarMesh fork.
    "DE": ("odl", "pegel", "warnung"),
    # US-only sources of the upstream bot: PulsePoint incidents, mostly US leagues.
    "US": ("alert", "sports"),
}

# German keywords for upstream commands whose own keywords are English, on a bot set to German ([<Command>] aliases).
# The help lists then show these words (local_shared/help_filter.py GERMAN_DISPLAY).
GERMAN_ALIASES = {
    "dadjoke": "flachwitz", "joke": "witz", "magic8": "orakel", "roll": "zufall", "rain": "regenradar, schnee",
    "gwx": "weltwetter", "contact": "kontakt", "airplanes": "flugzeuge", "aurora": "polarlicht",
    "hfcond": "kurzwelle", "solar": "sonnenwetter", "solarforecast": "pv", "satpass": "satellit",
    "neighbors": "nachbarscan",
}


# Fixed answers of the old SaarMesh bot (keyword = reply, exact match; the "/" prefix is stripped before matching).
# Only on a German installation; a line in advanced -> keywords replaces one of them, "key=" with nothing removes it.
SAARMESH_KEYWORDS = {
    "info": '"ℹ️ SaarMesh-Bot · saarmesh.de · Telegram t.me/saarmesh · info@saarmesh.de"',
    "regions": '"Infos zu Regions im Saarland: saarmesh.de/regions/ - Standard ist saarlorlux"',
    "1-byte": '"Profis nutzen 2 oder sogar 3 Bytes"',
    "bier": '"Hol\' mir mal \'ne Flasche Bier, sonst streik\' ich hier und schreibe nicht weiter! 🍺"',
    "💙🖤": '"Hier regiert der FCS"',
}


def prefix_option(value) -> str:
    """The command prefix: "/" when the option is unset, none ("") when it is "-" or empty."""
    if value is None:
        return "/"
    v = str(value).strip()
    return "" if v in ("", "-") else v


def command_section(name: str) -> str:
    base = CAMEL_CASE.get(name.lower()) or name.strip().title()
    return f"{base}_Command"


def set_option(cfg: configparser.ConfigParser, section: str, key: str, value: str) -> None:
    if not cfg.has_section(section):
        cfg.add_section(section)
    cfg[section][key] = value


def bool_str(value) -> str:
    return "true" if value else "false"


def get(opts: dict, group: str, key: str, default):
    value = (opts.get(group) or {}).get(key)
    return default if value is None else value


def split_keyval(line: str, sep: str = "="):
    key, found, value = line.partition(sep)
    if not found or not key.strip():
        return None
    return key.strip(), value.strip()


_ha_config_cache: dict = {}


def ha_config() -> dict:
    """Home Assistant's general settings (Settings -> System -> General), once per start; {} outside Home Assistant."""
    if "data" in _ha_config_cache:
        return _ha_config_cache["data"]
    data: dict = {}
    token = os.environ.get("SUPERVISOR_TOKEN", "")
    if token:
        try:
            import urllib.request
            req = urllib.request.Request("http://supervisor/core/api/config", headers={"Authorization": f"Bearer {token}"})
            data = json.load(urllib.request.urlopen(req, timeout=5)) or {}
        except Exception as exc:  # never stop the start over this
            print(f"generate_config: Home Assistant's settings not read: {exc}", file=sys.stderr)
            data = {}
    _ha_config_cache["data"] = data
    return data


def ha_timezone() -> dict:
    """Home Assistant's time zone when the options leave the bot's time zone empty: {timezone}, or {}."""
    zone = str(ha_config().get("time_zone") or "").strip()
    return {"timezone": zone} if zone else {}


def ha_home() -> dict:
    """Home Assistant's own home location (Settings -> System -> General) when the options leave the bot's position
    empty: {bot_latitude, bot_longitude}, or {} outside Home Assistant or when it does not answer."""
    cfg = ha_config()
    if not cfg:
        return {}
    try:
        lat, lon = float(cfg.get("latitude")), float(cfg.get("longitude"))
        if lat == 0 and lon == 0:
            return {}
        return {"bot_latitude": f"{lat:.4f}", "bot_longitude": f"{lon:.4f}"}
    except Exception as exc:  # never stop the start over this
        print(f"generate_config: Home Assistant's location not read: {exc}", file=sys.stderr)
        return {}


def build(opts: dict, data_dir: str) -> configparser.ConfigParser:
    cfg = configparser.ConfigParser(interpolation=None)
    cfg.optionxform = str  # keep key case as written
    g = lambda group, key, default="": get(opts, group, key, default)  # noqa: E731

    cfg["Connection"] = {
        "connection_type": g("connection", "type", "tcp"),
        "serial_port": g("connection", "serial_port"),
        "ble_device_name": g("connection", "ble_device_name"),
        "hostname": g("connection", "tcp_host", "localhost"),
        "tcp_port": str(g("connection", "tcp_port", 5010)),
        "timeout": "30",
        "reconnect_max_retries": "0",
        "reconnect_delay_seconds": "5",
    }

    cfg["Bot"] = {
        "bot_name": bot_name(g("bot", "name", "MeshCoreBot")),
        "enabled": "true",
        "db_path": f"{data_dir}/meshcore_bot.db",
        # Delay between the parts of a multi-message reply. Higher = more
        # breathing room on the mesh, at the cost of slower long replies.
        "bot_tx_rate_limit_seconds": str(g("bot", "tx_delay_seconds", 3.0)),
        # Minimum time between two replies of the bot in total (upstream default 10 s, ours 4 s).
        "rate_limit_seconds": str(g("bot", "rate_limit_seconds", 4)),
        # device = radio firmware adds contacts and overwrites the oldest
        # non-favourite; bot = the bot adds them; false = fully manual.
        "auto_manage_contacts": str(g("contacts", "mode", "device")),
        # See local_patches/patch_contact_protection.py.
        # The bot's time zone: the option, else Home Assistant's own (Settings -> System -> General)
        **({"timezone": str(g("bot", "timezone", "")).strip()} if str(g("bot", "timezone", "")).strip() else ha_timezone()),
        # Where the bot is: airplanes, wx, rain, sun, distances in test and the map use it. Only when both are set.
        **({"bot_latitude": str(g("bot", "latitude")), "bot_longitude": str(g("bot", "longitude"))}
           if g("bot", "latitude") not in (None, "") and g("bot", "longitude") not in (None, "") else ha_home()),
        # Optional prefix before commands. SaarMesh fork: "/" unless the option says otherwise, so the /wetter, /pegel ...
        # people know from the old SaarMesh bot work; never required, so plain "test" keeps working too. An option
        # set to "-" turns the prefix off (legacy: a leading "!" is then stripped instead).
        **({"command_prefix": prefix_option(g("bot", "command_prefix", None)),
            "require_command_prefix": bool_str(g("bot", "require_command_prefix", False))}
           if prefix_option(g("bot", "command_prefix", None)) else {}),
        # Advert like a repeater: a flood advert every N hours (0 = off; at least 3, the repeater firmware's minimum),
        # so people far away keep the bot in their contacts and on the map. And one when the bot starts.
        "advert_interval_hours": str(advert_hours(g("bot", "advert_hours", 12))),
        "startup_advert": {"off": "false", "zero-hop": "zero-hop", "flood": "flood"}.get(
            str(g("bot", "startup_advert", "zero-hop") or "zero-hop"), "zero-hop"),
        # DM replies: one try over the stored route, then up to three floods. Upstream tried the stored route twice
        # and flooded once; a stale route (the person moved, or wrote via another path) then lost the answer.
        "dm_max_retries": "4",
        "dm_flood_after": "1",
        "dm_max_flood_attempts": "3",
        "protect_starred": bool_str(g("contacts", "protect_starred", True)),
        "keep_radio_favourites": bool_str(g("contacts", "keep_radio_favourites", True)),
    }

    # Language of the bot's own replies (upstream ships nl.json for about 70% of its texts; the rest falls back to English).
    # local_translation_path: our own commands' catalog (local_shared/local_translations/*.json), merged over
    # upstream's own translations/*.json. Absolute and build-time (COPY'd into the image), not the data dir.
    cfg["Localization"] = {
        "language": str(g("bot", "language", "en")),
        "local_translation_path": "/opt/meshcore-bot/local/translations",
    }

    cfg["Channels"] = {
        "monitor_channels": ",".join(g("bot", "channels", ["test"])),
        "respond_to_dms": bool_str(g("bot", "respond_to_dms", True)),
    }

    # Fixed answers: the SaarMesh ones first (ported from the old SaarMesh bot), the option's lines win over them.
    cfg["Keywords"] = dict(SAARMESH_KEYWORDS) if str(g("weather", "default_country", "DE")).upper() == "DE" else {}
    for line in g("advanced", "keywords", []):
        kv = split_keyval(line)
        if kv and kv[1]:
            cfg["Keywords"][kv[0].lower()] = kv[1]
        elif kv:
            cfg["Keywords"].pop(kv[0].lower(), None)

    # Only honoured for real DMs (which carry a verified public key); channel
    # messages have no cryptographic sender verification.
    cfg["Admin_ACL"] = {
        "admin_pubkeys": ",".join(k.lower() for k in g("bot", "admin_pubkeys", [])),
    }

    cfg["ContactCleanup"] = {
        "enabled": bool_str(g("contacts", "cleanup_enabled", False)),
        "trigger_at": str(g("contacts", "cleanup_at", 300)),
        "target": str(g("contacts", "cleanup_to", 250)),
        "keep_days": str(g("contacts", "cleanup_keep_days", 7)),
        "stale_enabled": bool_str(g("contacts", "stale_enabled", False)),
        "stale_repeater_days": str(g("contacts", "stale_repeater_days", 14)),
        "stale_other_days": str(g("contacts", "stale_other_days", 30)),
    }

    cfg["Notifications"] = {
        "enabled": bool_str(g("notifications", "enabled", False)),
        "destination": str(g("notifications", "destination", "room")),
        "target": str(g("notifications", "target", "")).strip(),
        "min_level": str(g("notifications", "min_level", "ERROR")),
        "events": ",".join(g("notifications", "events", [
            "startup", "radio", "room_login", "send_failed", "contacts_full",
            "ha_bridge", "command_error", "admin_command", "error"])),
        "cooldown_minutes": str(g("notifications", "cooldown_minutes", 30)),
        "digest_seconds": str(g("notifications", "digest_seconds", 60)),
        "daily_summary": bool_str(g("notifications", "daily_summary", True)),
        "summary_time": str(g("notifications", "summary_time", "08:00")),
        "ha_notify": bool_str(g("notifications", "ha_notify", True)),
        "ha_notify_service": str(g("notifications", "ha_notify_service", "")).strip(),
    }

    add_public_channel_defaults(cfg)

    # Repeater data from Home Assistant (read-only, no airtime). Off until it is switched on on its card
    # (Plugins -> HARepeater); after that config.ini owns it (MOVED_SECTIONS).
    cfg["HARepeater"] = {
        "enabled": "false",
        "read_interval_minutes": "5",
        "low_battery_notify": "true",
        "low_battery_mv": "3600",
        "keep_days": "365",
    }

    cfg["Feed_Manager"] = {
        "feed_manager_enabled": bool_str(g("commands", "feeds_enabled", True)),
        "default_max_item_age_minutes": str(g("commands", "feed_max_item_age_minutes", 30)),
    }

    precipitation = g("weather", "precipitation_unit", "mm")
    temperature = g("weather", "temperature_unit", "celsius")
    wind = g("weather", "wind_speed_unit", "kmh")
    cfg["Weather"] = {
        "default_country": g("weather", "default_country", "DE"),
        "weather_provider": g("weather", "provider", "openmeteo"),
        # gwx reads its units from [Weather], the plain wx command from [Wx_Command].
        "temperature_unit": temperature,
        "wind_speed_unit": wind,
        "precipitation_unit": precipitation,
    }
    cfg["Wx_Command"] = {"temperature_unit": temperature, "wind_speed_unit": wind}
    cfg["Rain_Command"] = {"amount_unit": precipitation}

    cfg["Webhook"] = {
        "enabled": bool_str(g("webhook", "enabled", False)),   # fresh install: off until a secret token is set
        "host": "0.0.0.0",
        "port": str(g("webhook", "port", 8765)),
        "max_message_length": str(g("webhook", "max_message_length", 140)),
        "secret_token": g("webhook", "secret_token"),
    }

    cfg["RoomServer_Login"] = {
        "enabled": bool_str(g("room_server", "enabled", False)),
        "public_key": g("room_server", "public_key"),
        "password": g("room_server", "password"),
    }

    # lan_access false: listen only on the add-on's internal address (see patch_webviewer_ingress.py), so
    # the viewer port is closed to the local network and the dashboard is only reachable in the sidebar.
    # Without a known internal address the viewer stays open rather than locking you out.
    viewer_host = "0.0.0.0"
    if not g("webviewer", "lan_access", False):
        bind = os.environ.get("MESHCORE_VIEWER_BIND", "").strip()
        if bind:
            viewer_host = bind
        else:
            print("generate_config: webviewer.lan_access is off but the internal address is unknown; "
                  "leaving the viewer port open", file=sys.stderr)
    cfg["Web_Viewer"] = {
        "enabled": bool_str(g("webviewer", "enabled", True)),
        "host": viewer_host,
        "port": str(g("webviewer", "port", 8091)),
        "web_viewer_password": g("webviewer", "password"),
    }

    cfg["Logging"] = {
        "log_level": g("bot", "log_level", "INFO"),
        "log_file": f"{data_dir}/meshcore_bot.log",
        "colored_output": "false",
    }

    webhook_url = str(g("home_assistant", "webhook_url")).strip()
    cfg["HomeAssistantBridge"] = {
        "enabled": bool_str(bool(webhook_url)),
        "webhook_url": webhook_url,
        "node_prefix": str(g("home_assistant", "node_prefix")).strip(),
    }

    # Heartbeat to Home Assistant (bewaking van buiten). Off until it is switched on (Plugins -> Heartbeat).
    cfg["Heartbeat"] = {"enabled": "false", "interval_minutes": "5", "entity_id": "sensor.meshcore_bot_heartbeat"}

    # Formula 1 channel. Off until it is switched on (Plugins -> F1). The f1 command works in this channel only because
    # its own channel list names it: #f1 is deliberately NOT in Bot.channels, so ping, wx and the rest stay out of it.
    cfg["F1"] = {"enabled": "false", "channel": "#f1", "language": str(g("bot", "language", "en"))}
    cfg["F1_Command"] = {"channels": "#f1"}

    # Upstream's repeater command (manage repeater contacts) is DM-only. In a channel it answered "only in DMs" to every
    # message that starts with the word "repeater" ("Repeater update auf 1.18"), so it is switched off for channels:
    # silent there, unchanged in a DM. A channel list set on its card wins (MOVED_SECTIONS).
    cfg["Repeater_Command"] = {"channels": ""}

    # Auto-detect the sender's language from what they typed, and reply in that language for every command
    # (separate from [Localization] language, the fixed fallback). Off until switched on (Plugins -> AutoLanguage).
    cfg["AutoLanguage"] = {"enabled": "false"}

    # Community commands (2.14.0). Reminders delivers what people set with 'herinner' (only the DM they asked for);
    # Community keeps the archive behind dx/xp/badge (reads the bot's own stats, sends nothing). Both on by default:
    # without them those commands only half work. Switch off on their cards (Plugins -> Reminders / Community).
    cfg["Reminders"] = {"enabled": "true", "language": str(g("bot", "language", "en"))}
    cfg["Community"] = {"enabled": "true"}
    # Channel radar: counts which hashtag channels are in use (reads the bot's own packet log, sends nothing). On.
    cfg["ChannelRadar"] = {"enabled": "true"}
    # Night mode: keeps scheduled messages and feeds quiet at night (webhook only when chosen). Off until switched on.
    # Games channel: game commands only in one channel. Off (and empty) until chosen on the card.
    cfg["GamesChannel"] = {"enabled": "false", "channel": "", "commands": "quiz,hangman,poll,peiling,checkin,karma,voorspel,farm", "pointer": "false"}
    # Bot network over the internet (MQTT): off until the owner chooses to join (it shares data with other bots).
    cfg["BotNetwork"] = {"enabled": "false", "region": "", "trusted": "",
                         "share_status": "true", "share_channels": "true", "share_bots": "true",
                         "hello_hours": "24", "info_hours": "168", "status_hours": "1", "lists_hours": "24",
                         "find_neighbours": "false", "neighbours_hours": "24"}
    # Install count: once a day a random id + the version to the maintainer's server (anonymous; README says so). Off
    # one switch on the card to turn it off.
    cfg["InstallCount"] = {"enabled": "false"}   # SaarMesh fork: off by default (no statistics to the upstream author)
    # AutoChannels: hashtag channels the bot is set to use (#test, #games, #f1) are made on the radio when missing.
    cfg["AutoChannels"] = {"enabled": "true"}
    # HASensors: the bot's numbers as Home Assistant sensors (sensor.meshcore_bot_...). On.
    cfg["HASensors"] = {"enabled": "true", "interval_minutes": "5"}
    # ProblemLog: warnings/errors per day and kind for the dashboard page Settings -> Problems. On.
    cfg["ProblemLog"] = {"enabled": "true"}
    # AckProbe: ACK/timeout/retry data of the bot's DMs for Settings -> ACK measurement (observation only). On.
    cfg["AckProbe"] = {"enabled": "true", "retention_days": "90"}
    # ContactSync: keeps the bot's copy of the radio contact list in step and admins as radio favourites. On.
    cfg["ContactSync"] = {"enabled": "true", "interval_minutes": "10", "protect_admins": "true"}
    # Mailbox: delivers messages left with 'post' by DM when the recipient is heard again. On.
    cfg["Mailbox"] = {"enabled": "true"}
    # NameHunt: at quiet hours, tries names against the Channel radar's unknown channels (no airtime). On.
    cfg["NameHunt"] = {"enabled": "true", "hours": "4", "minutes": "30"}
    # ObserverFeed: MeshCore observers on an MQTT broker (meshcore/{IATA}/{KEY}/packets). Off: needs the owner's broker.
    cfg["ObserverFeed"] = {"enabled": "false", "host": "", "port": "1883", "tls": "false", "username": "", "password": "",
                           "topic": "meshcore/#"}
    # AnalyzerFeed: observers of chosen regions from the public EU Meshcore Analyzer (modules/observers.py). Off, no regions.
    cfg["AnalyzerFeed"] = {"enabled": "false", "regions": "", "url": "https://meshcore-analyzer.eu", "packets": "true",
                           "observers_minutes": "5", "packets_seconds": "60"}
    # CoreScopeTelemetry: repeater battery/temperature from Home Assistant to a CoreScope map over MQTT. Off: needs a broker.
    cfg["CoreScopeTelemetry"] = {"enabled": "false", "host": "", "port": "8883", "tls": "true", "username": "",
                                 "password": "", "region": "", "repeaters": "", "read_interval_minutes": "10",
                                 "max_age_hours": "6"}

    # DEWarn: new DWD weather warnings and NINA warnings (Germany) in a channel, with all-clears (modules/de_warn.py).
    # Off. Default area: the Saarland (state SL, its six districts).
    cfg["DEWarn"] = {"enabled": "false", "channel": "#warnings", "states": "SL",
                     "districts": "10041,10042,10043,10044,10045,10046", "min_level": "2", "max_dwd": "6",
                     "all_clear": "true", "poll_seconds": "300", "dwd": "true"}
    # DEWeather: DWD weather warnings in a channel of their own, districts with the same warning in one line
    # (modules/de_weather.py). Off.
    cfg["DEWeather"] = {"enabled": "false", "channel": "#warnings", "states": "SL", "regions": "", "min_level": "3",
                        "ahead_hours": "12", "max_per_hour": "6", "poll_seconds": "300"}
    # PegelAlarm: flood stages of one gauge in a channel, only rises and an all-clear (modules/de_pegel.py). Off.
    cfg["PegelAlarm"] = {"enabled": "false", "channel": "#warnings", "station": "saar",
                         "thresholds": "280:Meldehöhe 1, 320:Warnstufe 1, 350:Meldehöhe 2, "
                                       "380:A620-Sperrung wahrscheinlich, 400:Meldehöhe 3, 750:Meldehöhe 4",
                         "poll_seconds": "600", "prefix": ""}
    # odl command: the BfS stations in this box (lat_min,lon_min,lat_max,lon_max) and what to call the area.
    cfg["Odl_Command"] = {"bbox": "49.1,6.3,49.65,7.45", "area": "Saarland"}
    # pegel command: the gauges it knows (alias=source:id:label; ...) and the one without an alias.
    cfg["Pegel_Command"] = {"stations": "saar=po:26400220:Saar (Sankt Arnual); blies=hmd:W1013120:Blies (Alsfassen); "
                                        "nied=hmd:W1102220:Nied (Niedaltdorf)", "default": "saar"}
    # RepeaterWatch: a directly heard repeater that goes silent is reported (Notifications + Home Assistant). On.
    # Setup: the first-start wizard on the dashboard (a banner until it is done). Only a new installation starts at
    # "false"; an update of an existing installation gets "true" (see merge_with_existing).
    cfg["Setup"] = {"done": "false"}
    # FarmDaily: the Farming Idle's task of the day in the games channel at 06:00. On (posts nothing without a games channel).
    cfg["FarmDaily"] = {"enabled": "true", "time": "06:00", "invite_time": "14:00", "orders_time": "12:00", "channel": ""}
    cfg["RepeaterWatch"] = {"enabled": "true", "silent_hours": "24", "extra": "", "ha_notification": "true"}
    cfg["NightMode"] = {"enabled": "false", "start": "23:00", "end": "07:00", "scheduled": "true", "feeds": "true", "webhook": "false"}

    for name in DEFAULT_OFF:
        set_option(cfg, command_section(name), "enabled", "false")
    if str(g("bot", "language", "en")).strip().lower().startswith("de"):
        for name, words in GERMAN_ALIASES.items():
            set_option(cfg, command_section(name), "aliases", words)
        # sun, moon and satpass in 24-hour time
        set_option(cfg, "Solar_Config", "use_zulu_time", "true")
    country = str(g("weather", "default_country", "DE") or "DE").strip().upper()
    for land, names in COUNTRY_ONLY.items():
        if land != country:
            for name in names:
                set_option(cfg, command_section(name), "enabled", "false")
    if country != "NL":
        # feestdag: the holidays of this country instead of NL/BE (a starting value; the card owns it)
        set_option(cfg, "Feestdag_Command", "countries", country)
    forced = set()
    for name in g("commands", "enable", []):
        set_option(cfg, command_section(name), "enabled", "true")
        forced.add((command_section(name), "enabled"))
    for name in g("commands", "disable", []):
        set_option(cfg, command_section(name), "enabled", "false")
        forced.add((command_section(name), "enabled"))

    # Free-form overrides last, so they win over everything above.
    # Format: "Section.key = value"
    for line in g("advanced", "extra_config", []):
        target = split_keyval(line)
        if not target or "." not in target[0]:
            print(f"generate_config: ignoring extra_config line without 'Section.key': {line!r}",
                  file=sys.stderr)
            continue
        section, _, key = target[0].partition(".")
        set_option(cfg, section.strip(), key.strip(), target[1])
        forced.add((section.strip(), key.strip()))

    cfg.forced_keys = forced   # options that switch a seed key (read by merge_with_existing)
    return cfg


def add_public_channel_defaults(cfg: configparser.ConfigParser) -> None:
    """Defaults for a fresh installation only (everything off). The channel hint, the greeter and their
    channels are set on the dashboard's Plugins page since 2.8.0; existing values are never touched
    (see MOVED_SECTIONS). Weekly announcements are ordinary scheduled messages on the Schedule page."""
    cfg["ChannelHint"] = {
        "enabled": "false",
        "channels": "",
        "where": "",
        "message": "",                 # empty = standard text in the bot's language (channel_hint.default_texts)
        "ignore_words": "hello,hi,hey",
        "yield_seconds": "15",
        "cooldown_seconds": "120",
    }


def apply_maintenance(opts: dict, db_path: str) -> None:
    """Scheduled database backups are switched on through the bot's own
    bot_metadata table (the same place its Maintenance page writes to).

    Since 2.7.0 this only fills in what is missing (a fresh install: daily at 02:00, keep 7): the
    dashboard's Maintenance page owns these settings and a restart must not undo its changes."""
    values = {
        "maint.db_backup_enabled": bool_str(get(opts, "contacts", "backup_enabled", True)),
        "maint.db_backup_schedule": "daily",
        "maint.db_backup_time": str(get(opts, "contacts", "backup_time", "02:00")),
        "maint.db_backup_retention_count": str(get(opts, "contacts", "backup_keep", 7)),
        "maint.db_backup_dir": "/data/backups" if db_path.startswith("/data") else
                               db_path.rsplit("/", 1)[0] + "/backups",
    }
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("""CREATE TABLE IF NOT EXISTS bot_metadata (
            key TEXT PRIMARY KEY, value TEXT NOT NULL,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)""")
        for key, value in values.items():
            conn.execute(
                "INSERT OR IGNORE INTO bot_metadata (key, value, updated_at) "
                "VALUES (?, ?, CURRENT_TIMESTAMP)", (key, value))
        conn.commit()
    finally:
        conn.close()


STATE_FILE = "generated_keys.json"

# Sections whose settings moved from the add-on options to the dashboard's Plugins page (2.7.0, 2.8.0).
# config.ini owns their values now: the options for them are gone, so this only fills in what is
# missing (a fresh install gets the defaults from build()) and never overwrites or removes a key
# that is already there. Every value the options ever produced is already in config.ini, because
# it was rewritten on every start until 2.6.1.
MOVED_SECTIONS = {"Notifications", "ContactCleanup", "RoomServer_Login", "HomeAssistantBridge",
                  "Webhook", "ChannelHint", "Greeter_Command", "HARepeater", "F1", "F1_Command", "Repeater_Command", "Heartbeat",
                  "AutoLanguage", "Reminders", "Community", "ChannelRadar", "NightMode", "GamesChannel", "BotNetwork", "InstallCount", "AutoChannels", "HASensors", "RepeaterWatch", "Setup", "FarmDaily", "ProblemLog", "Mailbox", "NameHunt", "ObserverFeed", "AnalyzerFeed",
                  "CoreScopeTelemetry", "AckProbe", "ContactSync", "DEWarn", "DEWeather", "PegelAlarm", "Pegel_Command", "Odl_Command", "HashHint", "StandIn", "Watchlist"}
# Never removed by the "generated last time but not now" cleanup: the moved sections, and the scheduled
# messages (the dashboard's Schedule page owns them since 2.8.0; the old announcement option is gone).
KEEP_SECTIONS = MOVED_SECTIONS | {"Scheduled_Messages"}

# Keys that are only a starting value: written when missing, never over a value that is there (set on a card).
# airplanes/worldcup start off, but switching them on on their card must survive a restart (GitHub issue #1: the
# generator used to switch airplanes off again at every start).
SEED_KEYS = ({(command_section(name), "enabled") for name in DEFAULT_OFF}
             | {(command_section(name), "enabled") for names in COUNTRY_ONLY.values() for name in names}
             | {("Feestdag_Command", "countries")})


# Keys an earlier version put on a card and that no longer exist: removed at the start, so the card does not show them
# under "Other config values". BotNetwork: the radio variant (2.20.0) and the broker fields (2.21.0) are gone; the
# server is fixed in the code since 2.21.1.
OBSOLETE_KEYS = {"BotNetwork": ("channel", "max_per_hour", "transport", "broker", "port", "tls", "username", "password", "topic")}


def merge_with_existing(generated: configparser.ConfigParser, config_path: str, state_path: str):
    """Keep what was set in the bot's own dashboard, overwrite only what the add-on options manage.

    - Keys the options generate always win (the options are the source of truth for them), except in
      MOVED_SECTIONS: there config.ini wins and only missing keys are filled in.
    - Keys the options generated last time but no longer do are removed (option switched off or
      list entry deleted), so they fall back to the bot's defaults.
    - Everything else in the existing file (for example a command's Channels list set on the
      dashboard's Plugins page) is kept.
    Returns the merged parser and the list of keys generated this time.
    """
    merged = configparser.ConfigParser(interpolation=None, strict=False)
    merged.optionxform = str
    if os.path.exists(config_path):
        try:
            merged.read(config_path, encoding="utf-8")
        except (configparser.Error, OSError) as exc:
            print(f"generate_config: existing config unreadable, starting fresh: {exc}", file=sys.stderr)
            merged = configparser.ConfigParser(interpolation=None, strict=False)
            merged.optionxform = str

    # An existing installation (config.ini already there) never gets the first-start wizard banner.
    if merged.sections() and not merged.has_section("Setup") and generated.has_section("Setup"):
        generated["Setup"]["done"] = "true"

    for section, keys in OBSOLETE_KEYS.items():
        if merged.has_section(section):
            for key in keys:
                merged.remove_option(section, key)
        # a list saved empty by the card API once came back as the text "[]"
        if merged.has_section(section) and merged.get(section, "trusted", fallback="").strip() == "[]":
            merged[section]["trusted"] = ""

    now_keys = [[s, k] for s in generated.sections() for k in generated[s]]
    forced = getattr(generated, "forced_keys", set())
    try:
        with open(state_path, encoding="utf-8") as fh:
            previous = json.load(fh)
    except (OSError, ValueError):
        previous = []
    still = {(s, k) for s, k in now_keys}
    for section, key in previous:
        if (section, key) not in still and merged.has_section(section) and section not in KEEP_SECTIONS:
            merged.remove_option(section, key)
    for section in generated.sections():
        if not merged.has_section(section):
            merged.add_section(section)
        for key, value in generated[section].items():
            if section in MOVED_SECTIONS and merged.has_option(section, key) and (section, key) not in forced:
                continue   # set on the dashboard (or by an earlier run): keep it - unless extra_config sets it
            if (section, key) in SEED_KEYS and merged.has_option(section, key) and (section, key) not in forced:
                continue   # a starting value only (for example airplanes off): the card's choice stays
            merged[section][key] = value
    return merged, now_keys


OVERRIDE_TEMPLATE = """# override.ini - your own config.ini lines, read at every start of the add-on (after a restart).
# What you put here wins over the Configuration tab and the dashboard cards. Same format as config.ini:
#
# [Bot]
# bot_latitude = 50.89
# bot_longitude = 5.98
#
# [Path_Command]
# max_hops_shown = 7
#
# Remove a line again to go back to the normal setting. config-current.ini next to this file shows the full config
# the bot used at its last start (a copy: changes there are not used).
"""

USER_README = """This folder belongs to the MeshCore Bot add-on (the File Editor shows it under /addon_configs).

config-current.ini  A copy of the bot's config.ini, written at every start of the add-on. Read-only for you:
                    changes in this file are not used, and it is overwritten at the next start. Changes made on
                    the dashboard's Plugins page are in it after the next restart.
override.ini        Your own config.ini lines. Read at every start and they win over everything else.
                    Restart the add-on after a change.

The real config.ini lives inside the add-on (/data/config.ini) and is rebuilt from the Configuration tab, the
dashboard cards and override.ini at every start.
"""


def apply_override(merged: configparser.ConfigParser, user_dir: str) -> None:
    """override.ini in the add-on's own config folder (/addon_configs/..._meshcore_bot): every key in it wins.
    Made (all comments) on the first start. A broken file is reported and ignored, never stops the start."""
    path = os.path.join(user_dir, "override.ini")
    try:
        if not os.path.exists(path):
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(OVERRIDE_TEMPLATE)
            return
        own = configparser.ConfigParser(interpolation=None, strict=False)
        own.optionxform = str
        own.read(path, encoding="utf-8")
        for section in own.sections():
            for key, value in own[section].items():
                set_option(merged, section, key, value)
    except (configparser.Error, OSError) as exc:
        print(f"generate_config: override.ini not used: {exc}", file=sys.stderr)


def write_user_copy(config_path: str, user_dir: str) -> None:
    """config-current.ini (a read-only copy for comparing) and README.txt in the add-on's own config folder."""
    try:
        with open(config_path, encoding="utf-8") as src:
            body = src.read()
        with open(os.path.join(user_dir, "config-current.ini"), "w", encoding="utf-8") as fh:
            fh.write("# COPY of the bot's config.ini at the last start of the add-on. Changes here are NOT used;\n"
                     "# put your own lines in override.ini (see README.txt).\n\n" + body)
        with open(os.path.join(user_dir, "README.txt"), "w", encoding="utf-8") as fh:
            fh.write(USER_README)
    except OSError as exc:
        print(f"generate_config: could not write config-current.ini: {exc}", file=sys.stderr)


def main() -> int:
    if len(sys.argv) < 3:
        print(__doc__)
        return 2
    options_path, config_path = sys.argv[1], sys.argv[2]
    data_dir = sys.argv[3] if len(sys.argv) > 3 else "/data"
    user_dir = sys.argv[4] if len(sys.argv) > 4 and os.path.isdir(sys.argv[4]) else None   # /config = /addon_configs/...
    with open(options_path, encoding="utf-8") as fh:
        opts = json.load(fh)
    generated = build(opts, data_dir)
    state_path = os.path.join(data_dir, STATE_FILE)
    merged, keys = merge_with_existing(generated, config_path, state_path)
    if user_dir:
        apply_override(merged, user_dir)
    with open(config_path, "w", encoding="utf-8") as fh:
        merged.write(fh)
    if user_dir:
        write_user_copy(config_path, user_dir)
    try:
        with open(state_path, "w", encoding="utf-8") as fh:
            json.dump(keys, fh)
    except OSError as exc:
        print(f"generate_config: could not store generated key list: {exc}", file=sys.stderr)
    try:
        apply_maintenance(opts, f"{data_dir}/meshcore_bot.db")
    except Exception as exc:  # never stop the bot from starting over a backup setting
        print(f"generate_config: could not set backup schedule: {exc}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
