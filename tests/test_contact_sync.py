#!/usr/bin/env python3
"""ContactSync: the bot's contact copy follows the radio; admins become favourites / are put back (SaarMesh sm.32)."""
import asyncio, configparser, logging, os, sys, types

SIM = sys.argv[1] if len(sys.argv) > 1 else os.getcwd()
sys.path.insert(0, SIM)
import shutil
shutil.copy(os.path.join(os.path.dirname(__file__), "..", "meshcore-bot", "local_service_plugins", "contact_sync_service.py"),
            os.path.join(SIM, "modules", "service_plugins", "contact_sync_service.py"))
from meshcore import EventType
from modules.service_plugins import contact_sync_service as cs

errors = 0
def check(ok, msg):
    global errors
    print(("OK   " if ok else "FAIL ") + msg)
    errors += 0 if ok else 1

ADMIN = "aa" * 32
OTHER = "bb" * 32
NEWC = "cc" * 32

class Ev:
    def __init__(self, t, p): self.type, self.payload = t, p

class Cmds:
    def __init__(self, radio): self.radio, self.calls = radio, []
    async def get_contacts(self, lastmod=0, timeout=5):
        return Ev(EventType.CONTACTS, {k: dict(v) for k, v in self.radio.items()})
    async def add_contact(self, c):
        self.calls.append(("add", c["public_key"])); self.radio[c["public_key"]] = dict(c); return Ev(EventType.OK, {})
    async def change_contact_flags(self, c, flags):
        self.calls.append(("fav", c["public_key"])); self.radio[c["public_key"]]["flags"] = flags; return Ev(EventType.OK, {})

class MC:
    def __init__(self, radio, cache): self.commands, self._contacts = Cmds(radio), cache
    @property
    def contacts(self): return self._contacts

def bot_with(radio, cache, admins):
    cfg = configparser.ConfigParser()
    cfg["Admin_ACL"] = {"admin_pubkeys": ",".join(admins)}
    cfg["ContactSync"] = {"enabled": "true", "interval_minutes": "10", "protect_admins": "true"}
    b = types.SimpleNamespace(config=cfg, connected=True, logger=logging.getLogger("bot"), meshcore=MC(radio, cache),
                              repeater_manager=types.SimpleNamespace(get_tracked_contact_row=lambda pk: {"name": "Admin Home"}))
    return b

log = logging.getLogger("t")
radio = {OTHER: {"public_key": OTHER, "adv_name": "Other", "type": 1, "flags": 0},
         NEWC: {"public_key": NEWC, "adv_name": "New", "type": 1, "flags": 0}}
cache = {OTHER: {"public_key": OTHER, "adv_name": "Other", "type": 1, "flags": 0},
         "dd" * 32: {"public_key": "dd" * 32, "adv_name": "Gone", "type": 2, "flags": 0}}
bot = bot_with(radio, cache, [ADMIN])
r = asyncio.run(cs.resync_contacts(bot, log, "interval"))
check(set(cache) == {OTHER, NEWC}, "copy matches the radio: new contact added, removed one dropped")
check(r == {"total": 2, "added": 1, "removed": 1}, "summary counts")

svc = cs.ContactSyncService(bot)
asyncio.run(svc._protect_admins())
check(("add", ADMIN) in bot.meshcore.commands.calls and radio[ADMIN]["flags"] == 1, "missing admin is put back as favourite")
check(radio[ADMIN]["adv_name"] == "Admin Home", "name of the put-back admin comes from the bot database")
check(ADMIN in cache, "copy knows the admin afterwards")

radio[ADMIN]["flags"] = 0; cache[ADMIN]["flags"] = 0
bot.meshcore.commands.calls.clear(); cs._last_sync = 0
asyncio.run(svc._protect_admins())
check(bot.meshcore.commands.calls[:1] == [("fav", ADMIN)] and radio[ADMIN]["flags"] == 1, "admin without favourite mark gets it")
check(all(c[1] != OTHER for c in bot.meshcore.commands.calls), "non-admins are not touched")

print(f"{errors} fouten")
sys.exit(1 if errors else 0)
