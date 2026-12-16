#!/usr/bin/env python3
"""AckProbe: records ACK, timeout and retry data of the bot's direct messages for the dashboard page Settings -> ACK
measurement (card: Plugins -> AckProbe, on by default). See modules/ack_probe.py. Observation only: nothing is sent
over the radio, no timeout or retry setting is changed. Every 5 min it also reads the companion's own radio statistics
(CMD_GET_STATS, a local serial command).
"""
import asyncio
import time
from typing import Any, Optional

from .base_service import BaseServicePlugin

META_EVERY_S = 6 * 3600
STATS_EVERY_S = 300


class AckProbeService(BaseServicePlugin):
    config_section = "AckProbe"
    name = "ackprobe"
    description = "Records ACK/timeout/retry data of the bot's DMs (observation only) for Settings -> ACK measurement"
    settings_schema = [
        {"key": "retention_days", "label": "Keep days", "type": "int", "default": 90, "min": 7, "max": 365,
         "help": "How long the measurements stay in the bot database."},
    ]

    def __init__(self, bot: Any):
        super().__init__(bot)
        self._rec = None
        self._tasks: list = []

    async def start(self) -> None:
        self._running = True
        cfg = self.bot.config
        if not (cfg.has_section("AckProbe") and cfg.getboolean("AckProbe", "enabled", fallback=False)):
            return
        from .. import ack_probe
        db_path = str(getattr(self.bot.db_manager, "db_path", "") or "")
        if not db_path:
            return
        try:
            days = cfg.getint("AckProbe", "retention_days", fallback=90)
            self._rec = ack_probe.Recorder(db_path, self.logger, days)
            if not ack_probe.install(self.bot, self._rec):
                self.logger.warning("AckProbe: meshcore library looks different, nothing is recorded")
                self._rec = None
                return
        except Exception as e:  # noqa: BLE001
            self.logger.warning("AckProbe: not started: %s", e)
            self._rec = None
            return
        self._tasks = [asyncio.create_task(self._rec.run()), asyncio.create_task(self._meta_loop()),
                       asyncio.create_task(self._stats_loop())]
        self.logger.info("AckProbe: recording ACK/timeout/retry data of DMs (observation only)")

    async def _meta_loop(self) -> None:
        from .. import ack_probe
        device: Optional[dict] = None
        while self._running and self._rec is not None:
            try:
                mc = getattr(self.bot, "meshcore", None)
                if mc is not None and getattr(self.bot, "connected", False):
                    if device is None:
                        # local serial query to the companion, no radio traffic
                        try:
                            ev = await asyncio.wait_for(mc.commands.send_device_query(), 15)
                            device = dict(getattr(ev, "payload", None) or {})
                        except Exception:  # noqa: BLE001
                            device = {}
                    si = dict(getattr(mc, "self_info", None) or {})
                    try:
                        from importlib.metadata import version
                        lib = version("meshcore")
                    except Exception:  # noqa: BLE001
                        lib = None
                    b = self.bot.config
                    self._rec.emit(
                        "meta", None, lib_version=lib,
                        fw_ver=device.get("ver"), fw_build=device.get("fw_build"), model=device.get("model"),
                        fw_proto=device.get("fw ver"),
                        radio_freq=si.get("radio_freq"), radio_bw=si.get("radio_bw"), radio_sf=si.get("radio_sf"),
                        radio_cr=si.get("radio_cr"), tx_power=si.get("tx_power"),
                        name=si.get("name"), public_key=str(si.get("public_key", ""))[:12],
                        dm_max_retries=b.get("Bot", "dm_max_retries", fallback=None),
                        dm_flood_after=b.get("Bot", "dm_flood_after", fallback=None),
                        dm_max_flood_attempts=b.get("Bot", "dm_max_flood_attempts", fallback=None))
                    await asyncio.sleep(META_EVERY_S)
                    continue
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                self.logger.debug("AckProbe meta: %s", e)
            await asyncio.sleep(30)

    async def _stats_loop(self) -> None:
        """Every 5 min: the companion's own counters (CMD_GET_STATS) - a local serial command, no radio traffic."""
        warned = False
        await asyncio.sleep(60)
        while self._running and self._rec is not None:
            try:
                mc = getattr(self.bot, "meshcore", None)
                cmds = getattr(mc, "commands", None)
                if mc is not None and getattr(self.bot, "connected", False) and hasattr(cmds, "get_stats_core"):
                    rec: dict = {}
                    for fn in ("get_stats_core", "get_stats_radio", "get_stats_packets"):
                        ev = await asyncio.wait_for(getattr(cmds, fn)(), 15)
                        p = getattr(ev, "payload", None)
                        if getattr(getattr(ev, "type", None), "name", "") == "ERROR" or not isinstance(p, dict):
                            raise RuntimeError(f"{fn}: {p}")
                        rec.update(p)
                    rec["uptime"] = rec.get("uptime_secs", rec.get("uptime"))
                    self._rec.emit("stats", None, **rec)
                elif mc is not None and not hasattr(cmds, "get_stats_core") and not warned:
                    self.logger.info("AckProbe: meshcore library has no get_stats_* - radio statistics not recorded")
                    warned = True
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                if not warned:
                    self.logger.info("AckProbe: radio statistics not available (%s)", e)
                    warned = True
            await asyncio.sleep(STATS_EVERY_S)

    async def stop(self) -> None:
        self._running = False
        for t in self._tasks:
            t.cancel()
        self._tasks = []
        if self._rec is not None:
            try:
                await self._rec.flush()
            except Exception:  # noqa: BLE001
                pass
        from .. import ack_probe
        ack_probe.detach()
        self._rec = None
