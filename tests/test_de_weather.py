"""DEWeather: DWD warnings in a channel of their own. Level and district filter, one line for districts with the same
warning, nothing old at the first start, no repeats, again on a higher level or when a warning outlasts its announced
end, the hourly limit (not for red), the channel made on the radio. No network."""
import asyncio
import configparser
import logging
import os
import sys
import types
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

TREE = sys.argv[1]
os.chdir(TREE)
sys.path.insert(0, TREE)
from modules import de_weather as D  # noqa: E402
from modules.channel_autocreate import wanted_channels  # noqa: E402
from modules.service_plugins import de_weather_service as S  # noqa: E402

fails = []


def check(c, m):
    print(("OK   " if c else "FAIL ") + m)
    if not c:
        fails.append(m)


NOW = datetime(2027, 1, 2, 14, 0, tzinfo=ZoneInfo("Europe/Berlin"))
H = lambda h: NOW + timedelta(hours=h)
SL = ["Regionalverband Saarbrücken", "Kreis Merzig-Wadern", "Kreis Neunkirchen", "Kreis Saarlouis", "Saarpfalz-Kreis",
      "Kreis St. Wendel"]
RP = "RP: Kusel, Kaiserslautern, Südwestpfalz, Zweibrücken"


def w(state, region, level, headline="Amtliche WARNUNG vor STURMBÖEN", start=4, end=9, alt=None):
    return {"stateShort": state, "regionName": region, "level": level, "headline": headline, "altitudeStart": alt,
            "start": int(H(start).timestamp() * 1000), "end": int(H(end).timestamp() * 1000)}


def feed(*ws):
    return {"warnings": {str(n): [x] for n, x in enumerate(ws)}}


class DB(dict):
    get_metadata = dict.get
    set_metadata = dict.__setitem__


class CM:
    def __init__(self):
        self.sent = []

    async def send_channel_message(self, ch, text, **kw):
        self.sent.append((ch, text))
        return True


def bot(db=None, **over):
    cfg = configparser.ConfigParser()
    cfg["Bot"] = {"timezone": "Europe/Berlin"}
    cfg["DEWeather"] = {"enabled": "true", "channel": "#Saarwarn", "states": "SL, RP", "regions": RP, **over}
    return types.SimpleNamespace(config=cfg, logger=logging.getLogger("t"), db_manager=DB() if db is None else db,
                                 command_manager=CM(), connected=True)


for raw, want in (("Kreis und Stadt Kaiserslautern", "Kaiserslautern"), ("Regionalverband Saarbrücken", "Saarbrücken"),
                  ("Kreis Südwestpfalz und Stadt Pirmasens", "Südwestpfalz"), ("Saarpfalz-Kreis", "Saarpfalz-Kreis")):
    check(D.place(raw) == want, f"{raw} -> {D.place(raw)}")
reg = D.parse_regions(RP)
got = D.items(feed(w("SL", SL[0], 2), w("SL", SL[0], 3), w("RP", "Kreis Kusel", 3), w("RP", "Kreis Ahrweiler", 4),
                   w("BW", "Ortenaukreis", 4), w("SL", SL[1], 3, start=20, end=30)), ["SL", "RP"], reg, NOW)
check([i["place"] for i in got] == ["Saarbrücken", "Kusel"], f"Stufe, Land, Kreis, Vorlauf gefiltert: {got}")
ln = D.lines(D.items(feed(*(w("SL", r, 3) for r in SL)), ["SL"], {}, NOW))
check([t for t, _ in ln] == ["[SL] DWD 🟧 Sturmböen 18:00–23:00: ganzes Saarland"], f"ganzes Saarland: {ln[0][0]}")
ln = D.lines(D.items(feed(w("SL", SL[1], 3, alt=600)), ["SL"], {}, NOW))
check(ln[0][0] == "[SL] DWD 🟧 Sturmböen ab 600 m 18:00–23:00: Merzig-Wadern", f"Höhe: {ln[0][0]}")
long = D.lines(D.items(feed(*(w("RP", f"Kreis Langername-Nummer-{n}", 3) for n in range(9))), ["RP"], {}, NOW))
check(len(long) == 1 and len(long[0][0].encode()) <= 130 and " +" in long[0][0], f"gekürzt: {long[0][0]}")


async def main():
    S.GAP_S = 0
    ts = NOW.timestamp()
    b = bot()
    s, sent = S.DEWeatherService(b), b.command_manager.sent
    check(s.channel == "#saarwarn" and s.min_level == 3, "Karte gelesen, Standard ab orange")
    a = w("SL", SL[3], 3)
    await s.tick(ts, feed(a))
    check(sent == [], "erster Start: nur merken")
    n1 = w("SL", SL[1], 3, "Amtliche WARNUNG vor GLÄTTE", 0, 4)
    await s.tick(ts + 300, feed(a, n1))
    check(sent == [("#saarwarn", "[SL] DWD 🟧 Glätte 14:00–18:00: Merzig-Wadern".replace("14:00–18:00", "bis 18:00"))], f"neue: {sent}")
    await s.tick(ts + 600, feed(a, n1))
    await s.tick(ts + 900, feed(a))
    await s.tick(ts + 1200, feed(a, n1))
    check(len(sent) == 1, "nichts doppelt, auch nicht nach kurzem Verschwinden")
    n2 = w("SL", SL[1], 3, "Amtliche WARNUNG vor GLÄTTE", 0, 7)
    await s.tick(ts + 1500, feed(a, n2))
    check(len(sent) == 1, "verlängert: noch kein neuer Post")
    s = S.DEWeatherService(b)
    await s.tick(ts + 4 * 3600 - 300, feed(a, n2))
    check(len(sent) == 2 and "bis 21:00" in sent[-1][1], f"nach Neustart, am angekündigten Ende: {sent[-1]}")
    await s.tick(ts + 4 * 3600, feed(a, n2))
    check(len(sent) == 2, "danach wieder Ruhe")
    await s.tick(ts + 4 * 3600 + 300, feed(w("SL", SL[3], 4)))
    check(len(sent) == 3 and "🟥" in sent[-1][1], f"höhere Stufe: {sent[-1]}")
    await s.tick(ts + 4 * 3600 + 600, feed(w("SL", SL[3], 3)))
    check(len(sent) == 3, "Herabstufung: kein Post")
    # both levels of one hazard at the same time (mountain / valley): stable
    c = bot()
    sc = S.DEWeatherService(c)
    await sc.tick(ts, feed())
    both = feed(w("SL", SL[3], 3), w("SL", SL[3], 4, alt=600))
    for k in range(3):
        await sc.tick(ts + 300 * k + 300, both)
    check(len(c.command_manager.sent) == 1, f"zwei Stufen gleichzeitig: einmal: {c.command_manager.sent}")
    # hourly limit: orange waits, red goes
    d = bot(max_per_hour="1")
    sd, ds = S.DEWeatherService(d), d.command_manager.sent
    await sd.tick(ts, feed())
    await sd.tick(ts + 300, feed(w("SL", SL[0], 3)))
    o, r = w("SL", SL[2], 3, "Amtliche WARNUNG vor GLÄTTE", 0, 9), w("RP", "Kreis Kusel", 4, "Amtliche UNWETTERWARNUNG vor GLATTEIS", 0, 9)
    await sd.tick(ts + 600, feed(o))
    check(len(ds) == 1, "Limit: orange wartet")
    await sd.tick(ts + 900, feed(r))
    check(len(ds) == 2 and ds[-1][1].startswith("[RP] DWD 🟥"), f"rot geht trotzdem: {ds[-1]}")
    await sd.tick(ts + 4600, feed(o, r))
    check(len(ds) == 3 and "Neunkirchen" in ds[-1][1], "orange kommt nach")
    d.connected = False
    await sd.tick(ts + 9000, feed(w("SL", SL[4], 4)))
    d.connected = True
    await sd.tick(ts + 9300, feed(w("SL", SL[4], 4)))
    check(len(ds) == 4, "Node kurz weg: Warnung kommt danach")
    check("#saarwarn" in wanted_channels(b), "Kanal wird auf der Node angelegt")
    off = bot(enabled="false")
    check("#saarwarn" not in wanted_channels(off), "Karte aus: Kanal nicht angelegt")

asyncio.run(main())
print(f"\n{len(fails)} Fehler")
sys.exit(1 if fails else 0)
