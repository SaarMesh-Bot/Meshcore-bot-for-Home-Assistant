"""Ordinary chat that starts with a weather word is no command (01-01-2027: "schnee endlich Schnee" in #saarland got
"Ort 'endlich Schnee' in DE nicht gefunden"). Without "/" in a channel: sentence words or only emoji after the keyword
-> no match; a place that is not found -> silence. With "/", a mention of the bot or in a DM everything answers."""
import asyncio
import configparser
import contextlib
import json
import logging
import os
import sqlite3
import subprocess
import sys
import tempfile
from unittest.mock import MagicMock

TREE = sys.argv[1] if len(sys.argv) > 1 else os.environ["SIM_TREE"]
HERE = os.path.dirname(os.path.abspath(__file__))
ADDON = os.path.join(HERE, "..", "meshcore-bot")
fails = []


def check(cond, msg):
    print(("OK   " if cond else "FAIL ") + msg)
    if not cond:
        fails.append(msg)


os.chdir(TREE)
sys.path.insert(0, TREE)
logging.basicConfig(level=logging.CRITICAL)
from modules.command_manager import CommandManager
from modules.i18n import Translator
from modules.models import MeshMessage


class DB:
    def __init__(self, d):
        self.path = os.path.join(d, "bot.db")

    @contextlib.contextmanager
    def connection(self):
        c = sqlite3.connect(self.path)
        yield c
        c.close()

    def execute_query(self, *a, **k):
        return []

    def __getattr__(self, k):
        return MagicMock()


d = tempfile.mkdtemp()
opts = json.load(open(os.path.join(HERE, "fixtures", "options_sample.json")))
opts.setdefault("bot", {}).update(language="de", channels=["saarland"])
opts["bot"].pop("command_prefix", None)
opts.setdefault("weather", {}).update(default_country="DE", provider="openmeteo")
json.dump(opts, open(f"{d}/options.json", "w"))
subprocess.run([sys.executable, os.path.join(ADDON, "generate_config.py"), f"{d}/options.json", f"{d}/config.ini", d],
               check=True, capture_output=True)
cfg = configparser.ConfigParser(interpolation=None)
cfg.read(f"{d}/config.ini")
cfg.set("Bot", "bot_name", "Saarlodri")
bot = MagicMock()
bot.config, bot.logger, bot.db_manager = cfg, logging.getLogger("t"), DB(d)
bot.translator = Translator("de", "translations/", "local/translations")
bot.meshcore.self_info = {"name": "Saarlodri"}
cm = CommandManager(bot)
bot.command_manager = cm

GUARDED = ("rain", "wx", "gwx", "vorhersage", "solarforecast", "aqi", "aurora", "sun", "moon", "zeit")


def msg(text, dm=False):
    return MeshMessage(content=text, sender_id="Mmethe", channel=None if dm else "#saarland", is_dm=dm, hops=4, path="41a985")


def matched(text, dm=False):
    """Which guarded command takes the message, and the text it gets."""
    m = msg(text, dm)
    m.content = cm.normalize_command_content(m.content)
    m.prefix_normalized = True
    hit = [n for n in GUARDED if n in cm.commands and cm.commands[n].matches_keyword(m)]
    return hit, m


for text in ("schnee endlich Schnee ⛄⛄⛄⛄⛄", "Schnee ⛄⛄", "Schnee in Sicht!", "schnee liegt hier keiner", "Schnee ist toll",
             "Wetter ist heute echt mies", "Wetter wird wieder besser", "Luft ist raus", "Sonne scheint endlich",
             "Mond ist heute riesig", "Zeit für Kaffee ☕", "Vorhersage war wohl nix"):
    hit, m = matched(text)
    check(hit == [], f"Geplauder {text!r} ist kein Befehl ({hit})")
    check(m.content == text, f"  Text bleibt unverändert ({m.content!r})")

for text, want in (("schnee", "rain"), ("schnee Saarbrücken", "rain"), ("Schnee 66117", "rain"), ("schnee St. Ingbert", "rain"),
                   ("regenradar Bad Homburg vor der Höhe", "rain"), ("wetter Trier", "wx"), ("wetter Neunkirchen 7d", "wx"),
                   ("wetter Rothenburg ob der Tauber", "wx"), ("wetter Weil am Rhein", "wx"), ("wetter Frankfurt Oder", "wx"), ("wetter Regen", "wx"), ("wetter Ohne", "wx"), ("wetter 49.2,7.0", "wx"),
                   ("gwx Kirchdorf, AT", "gwx"), ("vorhersage Trier 12", "vorhersage"), ("sonne", "sun"), ("zeit", "zeit"),
                   ("luft Völklingen", "aqi")):
    if want not in cm.commands:
        print(f"SKIP {text!r}: {want} nicht geladen (Paket fehlt in der Testumgebung)")
        continue
    hit, _ = matched(text)
    check(want in hit, f"{text!r} bleibt Befehl {want} ({hit})")

hit, m = matched("schnee Saarbrücken ⛄⛄")
check("rain" in hit and m.content == "schnee Saarbrücken", f"Emojis fallen aus dem Ort ({m.content!r})")
for text, dm in (("/schnee endlich Schnee", False), ("@[Saarlodri] schnee endlich Schnee", False), ("schnee endlich Schnee", True)):
    check("rain" in matched(text, dm)[0], f"ausdrücklich gefragt: {text!r} dm={dm} bleibt Befehl")

# ---- place not found
rain, wx, vor = cm.commands["rain"], cm.commands["wx"], cm.commands["vorhersage"]
rain._resolve_location = lambda m, loc: (None, None, None, "commands.rain.no_location_zipcode" if loc.isdigit()
                                         else "commands.rain.no_location_city")
wx.delegate_command.geocode_location = lambda *a, **k: (None, None, None, None)


async def no_place(place):
    return None
vor._geocode = no_place


def run(name, text, dm=False):
    sent, c = [], cm.commands[name]

    async def send_response(message, content, *a, **k):
        sent.append(content)
        return True
    c.send_response = send_response
    if getattr(c, "delegate_command", None):
        c.delegate_command.send_response = send_response
    hit, m = matched(text, dm)
    assert name in hit, (name, text, hit)
    asyncio.run(c.execute(m))
    return sent


for name, kw in (("rain", "schnee"), ("wx", "wetter"), ("vorhersage", "vorhersage")):
    check(run(name, f"{kw} Xyzhausen") == [], f"{kw}: unbekannter Ort ohne / im Kanal -> still")
    for text, dm in ((f"/{kw} Xyzhausen", False), (f"{kw} Xyzhausen", True), (f"{kw} 00000", False)):
        r = run(name, text, dm)
        check(len(r) == 1 and "nicht gefunden" in r[0], f"{text!r} dm={dm}: Antwort ({r})")
check(run("rain", "Schnee in 66914 Waldmohr bei 300 m") == [], "Zahl im Satz ist keine PLZ-Abfrage -> still")
check(run("wx", "wetter Xyzhausen 7d") == [], "wetter 7d: unbekannter Ort -> still")

# ---- weather commands kept out of one channel ([X_Command] channels = the others): silent there, no channel hint
for n in ("Rain", "Wx", "Gwx", "Vorhersage"):
    if not cfg.has_section(f"{n}_Command"):
        cfg.add_section(f"{n}_Command")
    cfg.set(f"{n}_Command", "channels", "#wetter,#test")
cm = CommandManager(bot)
bot.command_manager = cm
cm.monitor_channels = ["#saarland", "#wetter", "#test"]


def reached(text, channel, dm=False):
    """Commands whose execute() is reached, plus whatever is sent otherwise (hints)."""
    got = []
    for n, c in cm.commands.items():
        async def ex(m, n=n):
            got.append(n)
            return True
        c.execute = ex

    async def send(*a, **k):
        got.append(("sent", a[1:]))
        return True
    cm.send_response = cm.send_channel_message = cm.send_dm = send
    m = msg(text, dm)
    m.channel = None if dm else channel
    m.sender_id = f"T{text}{channel}"   # no cooldown between the cases
    for c in cm.commands.values():
        c.can_execute_now = lambda m: True
    got += [("kw", r) for _, r in cm.check_keywords(m) if r]
    asyncio.run(cm.execute_commands(m))
    return got


for text, name in (("schnee Trier", "rain"), ("wetter Trier", "wx"), ("gwx Trier", "gwx"), ("vorhersage Trier", "vorhersage"),
                   ("wetter", "wx"), ("/wetter Trier", "wx")):
    for ch, dm, want in (("#saarland", False, []), ("#wetter", False, [name]), (None, True, [name])):
        r = reached(text, ch, dm)
        check(r == want, f"{text!r} in {ch or 'DM'}: {want} ({r})")

print(f"\n{len(fails)} Fehler")
sys.exit(1 if fails else 0)
