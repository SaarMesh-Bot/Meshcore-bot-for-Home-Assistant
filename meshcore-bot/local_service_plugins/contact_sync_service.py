#!/usr/bin/env python3
"""ContactSync: keeps the bot's copy of the radio's contact list in step with the radio (card: Plugins -> ContactSync).

The meshcore library reads the contact list once and afterwards only ADDS what it is told about. Changes made behind the
bot's back - by another client on the meshcore-mux (Home Assistant, the phone app, meshcli), or by the firmware
overwriting the oldest non-favourite contact - never reach it. Result (16-12-2026): an admin was re-added on the radio,
the radio ACKed his DM, but the bot answered "Contact not found for DM recipient" because its copy did not know him.

Every `interval_minutes` this service reads the full contact list from the radio (local serial query, nothing goes over
the air) and makes the bot's copy match it: new contacts are added, changed ones updated, removed ones dropped.
send_dm also calls resync_contacts() once when a recipient is missing (patch_dm_contact_resync.py), so a reply is
not lost while waiting for the next round.

With `protect_admins` on (default) the admins from Admin_ACL also get the favourite mark on the radio, so the
firmware's "overwrite the oldest non-favourite" can never push them out, and an admin missing from the radio is put
back (name from the bot database; the path is learnt from the next message).
"""
import asyncio
import time
from typing import Any, Optional

from .base_service import BaseServicePlugin

MIN_RESYNC_GAP_S = 20          # on-demand resyncs closer together than this reuse the last result
FIRST_RUN_DELAY_S = 120        # after the bot's own start-up reads and favourite passes
_lock: Optional[asyncio.Lock] = None
_last_sync: float = 0.0


async def resync_contacts(bot: Any, logger: Any, reason: str = "interval", force: bool = False) -> Optional[dict]:
    """Read the full contact list from the radio and make bot.meshcore.contacts match it. Returns a summary or None."""
    global _lock, _last_sync
    mc = getattr(bot, "meshcore", None)
    if mc is None or not getattr(bot, "connected", True):
        return None
    if _lock is None:
        _lock = asyncio.Lock()
    async with _lock:
        if not force and reason != "interval" and time.time() - _last_sync < MIN_RESYNC_GAP_S:
            return {"skipped": True}
        try:
            from meshcore import EventType
            res = await mc.commands.get_contacts(lastmod=0, timeout=15)
        except Exception as e:  # noqa: BLE001
            logger.warning("ContactSync: reading the contact list failed (%s): %s", reason, e)
            return None
        if res is None or getattr(res, "type", None) == EventType.ERROR or not isinstance(res.payload, dict):
            logger.warning("ContactSync: radio did not return a contact list (%s)", reason)
            return None
        radio = res.payload
        cache = getattr(mc, "_contacts", None)
        if not isinstance(cache, dict):
            return None
        added = [k for k in radio if k not in cache]
        removed = [k for k in list(cache) if k not in radio]
        for k in removed:
            cache.pop(k, None)
        for k, c in radio.items():   # the library's own CONTACTS handler has normally done this already
            if k in cache:
                cache[k].update(c)
            else:
                cache[k] = c
        _last_sync = time.time()
        if added or removed:
            names = lambda keys, src: ", ".join(str(src.get(k, {}).get("adv_name") or k[:12]) for k in keys[:8])
            logger.info("ContactSync (%s): %d contacts on the radio; added %d [%s], dropped %d", reason, len(radio),
                        len(added), names(added, radio), len(removed))
        else:
            logger.debug("ContactSync (%s): %d contacts, bot copy already matched", reason, len(radio))
        return {"total": len(radio), "added": len(added), "removed": len(removed)}


class ContactSyncService(BaseServicePlugin):
    config_section = "ContactSync"
    name = "contactsync"
    description = "Keeps the bot's copy of the radio contact list in step with the radio and protects admins from being overwritten"
    settings_schema = [
        {"key": "interval_minutes", "label": "Compare with the radio every", "type": "int", "default": 10, "min": 2,
         "max": 120, "unit": "min", "help": "Local query to the companion over USB/TCP, no airtime."},
        {"key": "protect_admins", "label": "Keep admins on the radio as favourites", "type": "bool", "default": True,
         "help": "Admins (Admin_ACL) get the favourite mark and are put back when missing, so the firmware never overwrites them."},
    ]

    def __init__(self, bot: Any):
        super().__init__(bot)
        cfg = bot.config
        s = self.config_section
        has = cfg.has_section(s)
        try:
            minutes = cfg.getint(s, "interval_minutes", fallback=10) if has else 10
        except ValueError:
            minutes = 10
        self.interval = max(2, min(120, minutes)) * 60
        self.protect_admins = cfg.getboolean(s, "protect_admins", fallback=True) if has else True
        self._task: Optional[asyncio.Task] = None

    async def start(self) -> None:
        self._running = True
        self._task = asyncio.get_running_loop().create_task(self._loop())
        self.logger.info("ContactSync: started (every %d min, protect admins: %s)", self.interval // 60, self.protect_admins)

    async def stop(self) -> None:
        self._running = False
        if self._task:
            self._task.cancel()
            self._task = None

    async def _loop(self) -> None:
        await asyncio.sleep(FIRST_RUN_DELAY_S)
        while self._running:
            try:
                if getattr(self.bot, "connected", True):
                    await resync_contacts(self.bot, self.logger, "interval")
                    if self.protect_admins:
                        await self._protect_admins()
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                self.logger.warning("ContactSync: round failed: %s", e)
            await asyncio.sleep(self.interval)

    def _admin_keys(self) -> list:
        raw = self.bot.config.get("Admin_ACL", "admin_pubkeys", fallback="")
        return [k.strip().lower() for k in raw.split(",") if len(k.strip()) == 64]

    async def _protect_admins(self) -> None:
        from meshcore import EventType
        mc = self.bot.meshcore
        contacts = getattr(mc, "contacts", {}) or {}
        changed = False
        for pk in self._admin_keys():
            c = contacts.get(pk)
            if c is None:
                name = None
                rm = getattr(self.bot, "repeater_manager", None)
                row = rm.get_tracked_contact_row(pk) if rm and hasattr(rm, "get_tracked_contact_row") else None
                if row:
                    name = row.get("name")
                new = {"public_key": pk, "type": 1, "flags": 1, "out_path_len": -1, "out_path": "",
                       "out_path_hash_mode": 0, "adv_name": (name or f"Admin {pk[:8]}")[:31],
                       "last_advert": int(time.time()), "adv_lat": 0.0, "adv_lon": 0.0}
                r = await mc.commands.add_contact(new)
                ok = getattr(r, "type", None) == EventType.OK
                self.logger.info("ContactSync: admin %s was missing on the radio - %s", new["adv_name"],
                                 "put back as favourite" if ok else f"could not put back ({getattr(r, 'payload', r)})")
                changed = changed or ok
            elif not (int(c.get("flags", 0) or 0) & 1):
                r = await mc.commands.change_contact_flags(dict(c), int(c.get("flags", 0) or 0) | 1)
                ok = getattr(r, "type", None) == EventType.OK
                self.logger.info("ContactSync: admin %s marked as favourite%s", c.get("adv_name", pk[:12]),
                                 "" if ok else f" FAILED ({getattr(r, 'payload', r)})")
                changed = changed or ok
            await asyncio.sleep(0.3)
        if changed:
            await resync_contacts(self.bot, self.logger, "admin fix", force=True)
