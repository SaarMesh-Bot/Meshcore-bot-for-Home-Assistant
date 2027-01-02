#!/usr/bin/env python3
"""DEWeather: DWD weather warnings in a channel of their own (card: Plugins -> DEWeather, off by default).

For a mesh where civil protection (DEWarn) and the weather have separate channels (SaarMesh: #warnings and #saarwarn).
Districts with the same warning share one line. A warning is posted once; again only when it gets a higher level, or
when the end that was announced has come and the warning goes on. Nothing old is posted after the first start. At most
max_per_hour messages an hour, except from severe weather (red) up: those always go out.
"""
import asyncio
import json
import time
from typing import Any, Optional

from .base_service import BaseServicePlugin

SEEN_KEY = "deweather.seen"     # {key: [level, end that was posted, last time in the feed]}
FORGET_S = 24 * 3600
GAP_S = 3
END_MARGIN_S = 600              # "goes on" is posted from 10 minutes before the announced end

DEFAULTS = {"channel": "#warnings", "states": "SL", "regions": "", "min_level": "3", "ahead_hours": "12",
            "max_per_hour": "6", "poll_seconds": "300"}


class DEWeatherService(BaseServicePlugin):
    config_section = "DEWeather"
    name = "deweather"
    description = "DWD weather warnings (Germany) in a channel of their own, one line for districts with the same warning"

    settings_schema = [
        {"key": "channel", "label": "Channel", "type": "str", "default": "#warnings",
         "help": "Where the weather warnings go, e.g. #saarwarn. A missing hashtag channel is made on the radio."},
        {"key": "states", "label": "Federal states (DWD)", "type": "str", "default": "SL",
         "help": "Two-letter codes, comma-separated, e.g. SL, RP."},
        {"key": "regions", "label": "Only these districts", "type": "str", "default": "",
         "help": "Per state, e.g. RP: Kusel, Zweibrücken. A state that is not named here counts as a whole; several "
                 "states are separated by a semicolon."},
        {"key": "min_level", "label": "Minimum DWD level", "type": "int", "default": 3, "min": 2, "max": 5,
         "help": "Feed level: 2 = yellow, 3 = markant (orange, default), 4 = severe weather (red), 5 = extreme only."},
        {"key": "ahead_hours", "label": "Hours ahead", "type": "int", "default": 12, "min": 1, "max": 48,
         "help": "A warning that starts later than this is posted when it comes closer."},
        {"key": "max_per_hour", "label": "At most messages per hour", "type": "int", "default": 6, "min": 1, "max": 20,
         "help": "Orange warnings wait when this is reached; red and extreme ones always go out."},
        {"key": "poll_seconds", "label": "Check every (s)", "type": "int", "default": 300, "min": 120, "max": 1800},
    ]

    def __init__(self, bot: Any):
        super().__init__(bot)
        from ..de_weather import parse_regions
        cfg, sec = bot.config, self.config_section

        def get(key):
            raw = cfg.get(sec, key, fallback="") if cfg.has_section(sec) else ""
            return (raw or DEFAULTS[key]).strip()

        def num(key, lo, hi):
            try:
                return max(lo, min(hi, int(get(key))))
            except ValueError:
                return int(DEFAULTS[key])

        ch = get("channel")
        self.channel = ch.lower() if ch.startswith("#") else ch
        self.states = [s.strip().upper() for s in get("states").split(",") if s.strip()]
        self.regions = parse_regions(get("regions"))
        self.min_level = num("min_level", 2, 5)
        self.ahead_hours = num("ahead_hours", 1, 48)
        self.max_per_hour = num("max_per_hour", 1, 20)
        self.poll_s = num("poll_seconds", 120, 1800)
        self._sent_at: list = []
        self._task: Optional[asyncio.Task] = None

    async def start(self) -> None:
        self._running = True
        self._task = asyncio.create_task(self._loop())
        self.logger.info("DEWeather: gestartet (Kanal %s, Länder %s, Kreise %s, ab Stufe %d)", self.channel,
                         ", ".join(self.states), self.regions or "alle", self.min_level)

    async def stop(self) -> None:
        self._running = False
        if self._task:
            self._task.cancel()

    async def _loop(self) -> None:
        await asyncio.sleep(60)
        while self._running:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                self.logger.warning("DEWeather: %s", e)
            await asyncio.sleep(self.poll_s)

    def _load(self) -> Optional[dict]:
        """None = never ran before."""
        try:
            raw = self.bot.db_manager.get_metadata(SEEN_KEY)
            return json.loads(raw) if raw else None
        except Exception:  # noqa: BLE001
            return None

    def _save(self, seen: dict) -> None:
        try:
            self.bot.db_manager.set_metadata(SEEN_KEY, json.dumps(seen))
        except Exception as e:  # noqa: BLE001
            self.logger.debug("DEWeather: speichern fehlgeschlagen: %s", e)

    @staticmethod
    def _is_new(item: dict, old: Optional[list], now: float) -> bool:
        if not old:
            return True
        level, end = old[0], old[1]
        if item["level"] > level:
            return True
        if not end or (item["end"] and item["end"] <= end):
            return False
        # a later end: a new warning after the old one, or the old one goes on past the end that was announced
        return item["start"] > end or now >= end - END_MARGIN_S

    async def tick(self, now: Optional[float] = None, data: Optional[dict] = None) -> int:
        """One round. Returns the number of messages sent."""
        from .. import de_fetch, de_weather as D
        from ..mesh_community import local_now
        now = time.time() if now is None else now
        now_dt = local_now(self.bot, now)
        if data is None:
            data = await de_fetch.dwd(now_dt)
        if data is None:
            return 0
        found = D.items(data, self.states, self.regions, now_dt, self.min_level, self.ahead_hours)
        stored = self._load()
        seen = {k: v for k, v in (stored or {}).items() if now - v[2] < FORGET_S}
        for i in found:
            if i["key"] in seen:
                seen[i["key"]][2] = now

        def remember(members):
            for m in members:
                old = seen.get(m["key"])
                # a higher level or a later warning replaces what was posted; the later end counts
                seen[m["key"]] = [m["level"], max(m["end"], old[1] if old else 0.0), now]

        if stored is None:
            remember(reversed(found))   # first start: only remember (strongest last, so its level stays)
            self._save(seen)
            return 0
        sent = 0
        if getattr(self.bot, "connected", False):
            new = [i for i in found if self._is_new(i, seen.get(i["key"]), now)]
            self._sent_at = [t for t in self._sent_at if now - t < 3600]
            for text, members in D.pack(D.lines(new)):
                if len(self._sent_at) >= self.max_per_hour and max(m["level"] for m in members) < 4:
                    self.logger.info("DEWeather: Stundenlimit erreicht, wartet: %s", text)
                    continue
                if sent:
                    await asyncio.sleep(GAP_S)
                ok = await self._send(text)
                remember(reversed(members))
                if ok:
                    sent += 1
                    self._sent_at.append(now)
                    self.logger.info("DEWeather: gepostet in %s: %s", self.channel, text)
        self._save(seen)
        return sent

    async def _send(self, text: str) -> bool:
        cm = getattr(self.bot, "command_manager", None)
        if cm is None:
            return False
        try:
            if await cm.send_channel_message(self.channel, text, skip_user_rate_limit=True):
                return True
            self.logger.warning("DEWeather: senden an %s fehlgeschlagen: %s", self.channel, text)
        except Exception as e:  # noqa: BLE001
            self.logger.warning("DEWeather: senden an %s fehlgeschlagen: %s", self.channel, e)
        return False
