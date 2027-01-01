#!/usr/bin/env python3
"""Source patch (SaarMesh fork): chat that starts with a weather word gets no answer; see modules/chat_guard.py.

"schnee endlich Schnee" in #saarland was answered with "Ort 'endlich Schnee' in DE nicht gefunden" (01-01-2027).
One check in BaseCommand._cleaned_content_matches (every keyword match passes there), and silence instead of "place not
found" in rain, gwx/wx, vorhersage (own code), solarforecast and aurora.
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
    "modules/commands/base_command.py",
    """        if not content_lower or not matcher(content_lower):
            message.content = prior_content""",
    """        from ..chat_guard import is_chat   # (SaarMesh fork) "schnee endlich Schnee" is chat
        if not content_lower or not matcher(content_lower) or is_chat(self, message):
            message.content = prior_content""",
)
for name in ("rain", "aurora"):
    patch(
        f"modules/commands/{name}_command.py",
        f"""            elif err_key == "commands.{name}.no_location_city":
                await self.send_response(""",
        f"""            elif err_key == "commands.{name}.no_location_city":
                from ..chat_guard import quiet_not_found   # (SaarMesh fork)
                if quiet_not_found(self.bot, message, location):
                    return True
                await self.send_response(""",
    )
patch(
    "modules/commands/alternatives/wx_international.py",
    """                return self.translate('commands.gwx.no_location', location=location)""",
    """                from ...chat_guard import quiet_not_found   # (SaarMesh fork) "" = say nothing
                if quiet_not_found(self.bot, message, location):
                    return ""
                return self.translate('commands.gwx.no_location', location=location)""",
)
patch(
    "modules/commands/alternatives/wx_international.py",
    """            weather_data = await self.get_weather_for_location(location, forecast_type, num_days, message)
""",
    """            weather_data = await self.get_weather_for_location(location, forecast_type, num_days, message)
            if weather_data == "":
                return True
""",
)
patch(
    "modules/commands/solarforecast_command.py",
    """                await self.send_response(message, self.translate('commands.solarforecast.no_location', location=location_str))""",
    """                from ..chat_guard import quiet_not_found   # (SaarMesh fork)
                if quiet_not_found(self.bot, message, location_str):
                    return True
                await self.send_response(message, self.translate('commands.solarforecast.no_location', location=location_str))""",
)
