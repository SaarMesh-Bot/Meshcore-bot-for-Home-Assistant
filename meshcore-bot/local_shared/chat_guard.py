"""Ordinary chat that happens to start with a weather word is no command.

The prefix "/" is optional, so "schnee endlich Schnee ⛄" in a channel was read as "schnee <place>" and answered with
"Ort 'endlich Schnee ⛄' in DE nicht gefunden" (#saarland, 01-01-2027). For the commands below, and only for a channel
message without prefix and without a mention of the bot:
- words that belong in a sentence, or nothing but emoji, after the keyword: not a command (is_chat);
- a place that cannot be found: no answer (quiet_not_found). Postal codes and coordinates still get one.
With "/", with @[bot] or in a DM the bot was asked on purpose and answers as before.
"""
import re

COMMANDS = {"rain", "wx", "gwx", "vorhersage", "solarforecast", "aqi", "aurora", "sun", "moon", "zeit"}

# Never words that are (part of) place names: am, an, auf, bei, der, im, in, ob, unter, vor, ... and the towns Weil,
# Regen, Wetter, Ohne, Mehr, Eben, Halt, Frankfurt (Oder).
CHAT_WORDS = frozenset("""
ist sind war waren wird werden wäre wär hat haben hatte hätte gibt gibts gab kommt kommen kam liegt liegen lag fällt
fallen fiel bleibt bleiben schmilzt taut scheint geht macht soll sollte kann könnte muss will
endlich heute gestern jetzt gerade bald wieder immer noch schon nur auch mal doch leider hoffentlich
vielleicht wohl nicht nix nichts kein keine keinen keiner keins sehr echt ganz so viel wenig genug überall draußen
hier sicht juhu jippie hurra yeah toll super geil mies blöd
ich du er sie es wir ihr mich dich mir dir uns euch man mein dein unser
was wie wo wann warum wer und aber dass wenn für mit
schnee sonne
""".split())


def _emoji(ch: str) -> bool:
    o = ord(ch)
    return o >= 0x1F000 or 0x2190 <= o <= 0x2BFF or o in (0x200D, 0x20E3) or 0xFE00 <= o <= 0xFE0F


def strip_emoji(text: str) -> str:
    return " ".join("".join(" " if _emoji(c) else c for c in text).split())


def asked_on_purpose(bot, message) -> bool:
    """A DM, a prefixed message or one that mentions the bot (the caller has checked that it is the bot)."""
    if getattr(message, "is_dm", False):
        return True
    raw = getattr(message, "original_content", None)
    raw = (raw if isinstance(raw, str) and raw else message.content or "").strip()
    if "@[" in raw or raw.startswith(("!", "/")):
        return True
    prefix = bot.config.get("Bot", "command_prefix", fallback="") or ""
    return any(raw.startswith(p.strip()) for p in str(prefix).split(",") if p.strip())


def is_chat(command, message) -> bool:
    """True when a matched message is chat. Otherwise emoji are dropped from its text ("schnee Trier ⛄")."""
    if getattr(command, "name", "") not in COMMANDS:
        return False
    text = message.content or ""
    clean = strip_emoji(text)
    if not asked_on_purpose(command.bot, message):
        words = re.findall(r"[^\W\d_]+", clean.lower())[1:]   # without the keyword itself
        if any(w in CHAT_WORDS for w in words):
            return True
        if clean != " ".join(text.split()) and len(clean.split()) < 2:   # "Schnee ⛄⛄"
            return True
    if clean != " ".join(text.split()):
        message.content, message.content_lower = clean, clean.lower()
    return False


def quiet_not_found(bot, message, place) -> bool:
    """True when "place not found" should stay unsaid."""
    if message is None or re.fullmatch(r"[\d\s.,+-]+", str(place or "")):   # only a bare postal code or coordinates
        return False
    return not asked_on_purpose(bot, message)
