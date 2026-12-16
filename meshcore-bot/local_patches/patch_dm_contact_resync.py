#!/usr/bin/env python3
"""Source patch: send_dm reads the radio's contact list once more before giving up on an unknown recipient.

The bot's copy of the contact list misses contacts that were added on the radio by another mux client or put back by
hand. Instead of "Contact not found for DM recipient identifier" (reply lost, 16-12-2026) send_dm calls
ContactSync's resync_contacts() once (local serial query, no airtime) and looks the recipient up again.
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
    "modules/command_manager.py",
    """            if not contact:
                self.logger.error(
                    "Contact not found for DM recipient identifier: %s",
""",
    """            if not contact:
                # SaarMesh: the radio may know the recipient although the bot's copy does not (mux, firmware).
                try:
                    from modules.service_plugins.contact_sync_service import resync_contacts
                    await resync_contacts(self.bot, self.logger, "dm recipient missing")
                    _rk = (recipient_id or "").strip().lower()
                    for _cd in list((getattr(self.bot.meshcore, "contacts", None) or {}).values()):
                        _pk = (_cd.get("public_key", "") or "").lower() if isinstance(_cd, dict) else ""
                        if _pk and _rk and (_pk == _rk or _pk.startswith(_rk)):
                            contact = _cd
                            lookup_type = "contact resync"
                            break
                except Exception as _e:  # noqa: BLE001
                    self.logger.debug("DM recipient resync failed: %s", _e)
            if not contact:
                self.logger.error(
                    "Contact not found for DM recipient identifier: %s",
""",
)
