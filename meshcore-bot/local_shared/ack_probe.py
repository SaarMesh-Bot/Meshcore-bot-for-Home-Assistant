"""AckProbe: measures ACK, timeout and retry behaviour of the bot's own direct messages - observation only.

Asked for by the SaarMesh admins (Dec 2026) to check whether companions wait too short for ACKs and so cause needless
retries and early flood fallbacks. Nothing here sends anything, changes a timeout or touches a retry: the meshcore
library methods are wrapped at class level (so they survive reconnects) and every wrapper calls the original with
exactly the arguments it got and returns exactly what it returned. Recording errors are swallowed.

What is recorded (table ack_probe in the bot database, one JSON record per event, no message text):
- msg_start / msg_end   one send_msg_with_retry call: retry settings, outcome, duration
- sent                  one attempt: attempt number, direct/flood, expected ACK hash, firmware's suggested timeout,
                        stored path (hops, hash width), estimated packet size and airtime, gap to the previous attempt
- send_error            an attempt the companion refused
- flood_switch          reset_path inside a retry (direct -> flood)
- ack                   PUSH SEND_CONFIRMED: ACK hash, firmware round trip, which attempt it belongs to, whether a
                        later attempt had already gone out, time since the attempt
- rx                    packets the bot's radio heard that matter here: DMs/PATHs addressed to the bot (retries of
                        other companions, recognised by their identical encrypted tail - AES-ECB) and ACKs that match
                        one of our attempts; only short fingerprints, never the encrypted data itself
- meta                  firmware/library version and radio parameters (at start and every 6 h)
- stats                 local radio statistics of the companion every 5 min (CMD_GET_STATS core/radio/packets:
                        TX/RX airtime, packets, flood/direct, receive errors, noise floor, queue, error flags) -
                        a local serial command, no radio traffic
"""
from __future__ import annotations

import asyncio
import contextvars
import functools
import hashlib
import inspect
import itertools
import json
import math
import sqlite3
import time
from contextlib import closing
from typing import Any, Optional

TABLE = "ack_probe"
FLOOD_BASE_MS, FLOOD_FACTOR = 500, 16.0            # companion_radio MyMesh.cpp calcFloodTimeoutMillisFor
DIRECT_BASE_MS, DIRECT_FACTOR, DIRECT_EXTRA_MS = 500, 6.0, 250   # calcDirectTimeoutMillisFor
PENDING_KEEP_S = 1800

_ctx: contextvars.ContextVar = contextvars.ContextVar("ack_probe_msg", default=None)
_msg_ids = itertools.count(1)


class _State:
    rec: Optional["Recorder"] = None
    installed = False
    bot: Any = None
    pending: dict = {}      # expected ack hex -> info of the attempt
    msgs: dict = {}         # msg_id -> list of attempt infos (shared with the context)
    recent_rx: dict = {}    # (src hash, length, tail fingerprint) -> [first mono, count, last mono]


S = _State()


def _now_ms() -> float:
    return time.monotonic() * 1000.0


# ---------------------------------------------------------------- storage

def ensure_table(conn: sqlite3.Connection) -> None:
    conn.execute(f"CREATE TABLE IF NOT EXISTS {TABLE} (id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, "
                 "kind TEXT NOT NULL, msg_id INTEGER, data TEXT NOT NULL)")
    conn.execute(f"CREATE INDEX IF NOT EXISTS idx_{TABLE}_ts ON {TABLE}(ts)")
    conn.execute(f"CREATE INDEX IF NOT EXISTS idx_{TABLE}_msg ON {TABLE}(msg_id)")


class Recorder:
    def __init__(self, db_path: str, logger: Any, retention_days: int = 90):
        self.db_path, self.logger, self.retention_days = db_path, logger, retention_days
        self.buf: list = []
        self.boot = int(time.time())
        self._task: Optional[asyncio.Task] = None
        self._last_cleanup = 0.0
        with closing(sqlite3.connect(db_path, timeout=30)) as conn:
            ensure_table(conn)
            conn.commit()

    def emit(self, kind: str, msg_id: Optional[int] = None, **data: Any) -> None:
        try:
            data["boot"] = self.boot
            self.buf.append((time.time(), kind, msg_id, json.dumps(data, separators=(",", ":"), default=str)))
            if len(self.buf) > 5000:
                del self.buf[:1000]
        except Exception:  # noqa: BLE001
            pass

    def _write(self, rows: list) -> None:
        with closing(sqlite3.connect(self.db_path, timeout=30)) as conn:
            conn.executemany(f"INSERT INTO {TABLE}(ts,kind,msg_id,data) VALUES (?,?,?,?)", rows)
            if time.time() - self._last_cleanup > 86400:
                conn.execute(f"DELETE FROM {TABLE} WHERE ts < ?", (time.time() - self.retention_days * 86400,))
                self._last_cleanup = time.time()
            conn.commit()

    async def flush(self) -> None:
        if not self.buf:
            return
        rows, self.buf = self.buf, []
        try:
            await asyncio.to_thread(self._write, rows)
        except Exception as e:  # noqa: BLE001
            self.logger.warning("AckProbe: could not write %d records: %s", len(rows), e)

    async def run(self) -> None:
        while True:
            await asyncio.sleep(5)
            await self.flush()
            _expire_pending()


# ---------------------------------------------------------------- helpers

def _hex(v: Any) -> str:
    if isinstance(v, (bytes, bytearray)):
        return v.hex()
    return str(v or "")


def _contact_of(cmd: Any, dst: Any) -> Optional[dict]:
    if isinstance(dst, dict):
        return dst
    try:
        key = dst.hex() if isinstance(dst, (bytes, bytearray)) else str(dst)
        return cmd._get_contact_by_prefix(key[:12])
    except Exception:  # noqa: BLE001
        return None


def _dst_prefix(dst: Any, contact: Optional[dict]) -> str:
    if contact and contact.get("public_key"):
        return str(contact["public_key"])[:12]
    if isinstance(dst, (bytes, bytearray)):
        return dst.hex()[:12]
    return str(dst)[:12]


def lora_airtime_ms(n_bytes: int, sf: int, bw_khz: float, cr: int, preamble: int = 16) -> Optional[float]:
    """Semtech time on air (explicit header, CRC on, LDRO when a symbol is longer than 16 ms) - MeshCore: preamble 16."""
    try:
        if not (sf and bw_khz and cr):
            return None
        cr = cr - 4 if cr > 4 else cr          # companion reports 5..8
        tsym = (2 ** sf) / (bw_khz * 1000.0) * 1000.0
        de = 1 if tsym > 16.0 else 0
        num = 8 * n_bytes - 4 * sf + 28 + 16
        nsym = 8 + max(math.ceil(num / (4 * (sf - 2 * de))) * (cr + 4), 0)
        return round((preamble + 4.25) * tsym + nsym * tsym, 1)
    except Exception:  # noqa: BLE001
        return None


def _radio() -> dict:
    try:
        si = getattr(S.bot.meshcore, "self_info", None) or {}
        return {"sf": si.get("radio_sf"), "bw": si.get("radio_bw"), "cr": si.get("radio_cr"),
                "freq": si.get("radio_freq"), "tx_power": si.get("tx_power")}
    except Exception:  # noqa: BLE001
        return {}


def _bot_hash() -> str:
    try:
        return str((S.bot.meshcore.self_info or {}).get("public_key", ""))[:2].lower()
    except Exception:  # noqa: BLE001
        return ""


def _est_packet_bytes(text_bytes: int, route_flood: bool, hops: int, hash_size: int) -> int:
    # header + path_len + path (direct: the stored route) + dest/src hash + MAC + AES blocks of (ts4 + flags1 + text)
    path = 0 if route_flood or hops < 0 else hops * hash_size
    return 1 + 1 + path + 1 + 1 + 2 + 16 * math.ceil((5 + text_bytes) / 16)


def _fw_airtime(sugg_ms: int, flood: bool, hops: int) -> Optional[float]:
    """The airtime the firmware assumed, back-derived from its suggested timeout."""
    try:
        if flood:
            return round((sugg_ms - FLOOD_BASE_MS) / FLOOD_FACTOR, 1)
        h = max(hops, 0)
        return round(((sugg_ms - DIRECT_BASE_MS) / (h + 1) - DIRECT_EXTRA_MS) / DIRECT_FACTOR, 1)
    except Exception:  # noqa: BLE001
        return None


def _expire_pending() -> None:
    cut = _now_ms() - PENDING_KEEP_S * 1000
    for k in [k for k, v in S.pending.items() if v["mono_sent"] < cut]:
        S.pending.pop(k, None)
    for k in [k for k, v in S.msgs.items() if v and v[-1]["mono_sent"] < cut]:
        S.msgs.pop(k, None)
    rcut = _now_ms() - 600_000
    for k in [k for k, v in S.recent_rx.items() if v[2] < rcut]:
        S.recent_rx.pop(k, None)


def parse_packet(raw: bytes) -> Optional[dict]:
    """Header, route, payload type, hops, hash width and payload of a raw MeshCore packet."""
    if len(raw) < 2:
        return None
    hdr = raw[0]
    route, ptype = hdr & 0x03, (hdr >> 2) & 0x0F
    i = 1 + (4 if route in (0, 3) else 0)          # transport codes on TRANSPORT_FLOOD / TRANSPORT_DIRECT
    if i >= len(raw):
        return None
    pl = raw[i]
    i += 1
    hs, hops = (pl >> 6) + 1, pl & 0x3F
    i += hops * hs
    if i > len(raw):
        return None
    return {"route": route, "ptype": ptype, "hops": hops, "hash_size": hs, "len": len(raw), "payload": raw[i:]}


def _fp(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()[:8] if b else ""


# ---------------------------------------------------------------- wrappers

def _wrap_retry(orig):
    sig = inspect.signature(orig)

    @functools.wraps(orig)
    async def send_msg_with_retry(self, *args, **kwargs):
        rec = S.rec
        if rec is None:
            return await orig(self, *args, **kwargs)
        msg_id = next(_msg_ids)
        ctx = {"msg_id": msg_id, "sends": [], "t0": _now_ms()}
        try:
            b = sig.bind(self, *args, **kwargs)
            b.apply_defaults()
            a = b.arguments
            contact = _contact_of(self, a.get("dst"))
            rec.emit("msg_start", msg_id, dst=_dst_prefix(a.get("dst"), contact),
                     text_bytes=len(str(a.get("msg", "")).encode("utf-8")),
                     max_attempts=a.get("max_attempts"), max_flood_attempts=a.get("max_flood_attempts"),
                     flood_after=a.get("flood_after"), timeout=a.get("timeout"), min_timeout=a.get("min_timeout"),
                     path_len=(contact or {}).get("out_path_len"), hash_mode=(contact or {}).get("out_path_hash_mode"))
            S.msgs[msg_id] = ctx["sends"]
        except Exception:  # noqa: BLE001
            pass
        token = _ctx.set(ctx)
        result = None
        try:
            result = await orig(self, *args, **kwargs)
            return result
        finally:
            _ctx.reset(token)
            try:
                code = _hex((getattr(result, "payload", None) or {}).get("expected_ack")) if result else ""
                att = next((s["attempt_seq"] for s in ctx["sends"] if s["exp_ack"] == code), None)
                rec.emit("msg_end", msg_id, acked=result is not None, acked_code=code or None, acked_attempt=att,
                         attempts=len(ctx["sends"]), duration_ms=round(_now_ms() - ctx["t0"]))
            except Exception:  # noqa: BLE001
                pass

    send_msg_with_retry._ack_probe = True
    return send_msg_with_retry


def _wrap_send(orig):
    sig = inspect.signature(orig)

    @functools.wraps(orig)
    async def send_msg(self, *args, **kwargs):
        rec = S.rec
        if rec is None:
            return await orig(self, *args, **kwargs)
        t_call = _now_ms()
        info: dict = {}
        try:
            b = sig.bind(self, *args, **kwargs)
            b.apply_defaults()
            a = b.arguments
            contact = _contact_of(self, a.get("dst"))
            info = {"dst": _dst_prefix(a.get("dst"), contact), "attempt": a.get("attempt", 0),
                    "text_bytes": len(str(a.get("msg", "")).encode("utf-8")),
                    "path_len": (contact or {}).get("out_path_len"),
                    "hash_mode": (contact or {}).get("out_path_hash_mode")}
        except Exception:  # noqa: BLE001
            pass
        result = await orig(self, *args, **kwargs)
        try:
            _record_sent(rec, info, t_call, result)
        except Exception:  # noqa: BLE001
            pass
        return result

    send_msg._ack_probe = True
    return send_msg


def _record_sent(rec: Recorder, info: dict, t_call: float, result: Any) -> None:
    ctx = _ctx.get()
    msg_id = ctx["msg_id"] if ctx else next(_msg_ids)
    t_sent = _now_ms()
    payload = getattr(result, "payload", None) or {}
    if not isinstance(payload, dict) or "expected_ack" not in payload:
        rec.emit("send_error", msg_id, attempt=info.get("attempt"), payload=str(payload)[:200],
                 call_to_reply_ms=round(t_sent - t_call))
        return
    flood = payload.get("type") == 1
    exp = _hex(payload.get("expected_ack"))
    sugg = int(payload.get("suggested_timeout") or 0)
    pl = info.get("path_len")
    hops = pl if isinstance(pl, int) and pl >= 0 else -1
    hm = info.get("hash_mode")
    hsz = (hm + 1) if isinstance(hm, int) and hm >= 0 else 1
    est = _est_packet_bytes(info.get("text_bytes", 0), flood, hops, hsz)
    r = _radio()
    sends = ctx["sends"] if ctx else []
    prev = sends[-1] if sends else None
    entry = {"msg_id": msg_id, "attempt_seq": len(sends), "attempt": info.get("attempt"), "exp_ack": exp,
             "mono_call": t_call, "mono_sent": t_sent, "sugg": sugg, "flood": flood}
    sends.append(entry)
    if not ctx:
        S.msgs[msg_id] = sends
    S.pending[exp] = entry
    rec.emit("sent", msg_id, dst=info.get("dst"), attempt=info.get("attempt"), attempt_seq=entry["attempt_seq"],
             route="flood" if flood else "direct", exp_ack=exp, suggested_timeout_ms=sugg,
             lib_wait_ms=round(sugg * 1.2) if ctx else None,
             path_len=pl, hops=hops if not flood else None, hash_size=hsz if not flood else None,
             text_bytes=info.get("text_bytes"), est_packet_bytes=est,
             fw_airtime_ms=_fw_airtime(sugg, flood, hops),
             calc_airtime_ms=lora_airtime_ms(est, r.get("sf") or 0, r.get("bw") or 0, r.get("cr") or 0),
             call_to_sent_ms=round(t_sent - t_call),
             gap_from_prev_sent_ms=round(t_call - prev["mono_sent"]) if prev else None)


def _wrap_reset(orig):
    @functools.wraps(orig)
    async def reset_path(self, *args, **kwargs):
        ctx = _ctx.get()
        if ctx is not None and S.rec is not None:
            try:
                S.rec.emit("flood_switch", ctx["msg_id"], before_attempt_seq=len(ctx["sends"]),
                           since_start_ms=round(_now_ms() - ctx["t0"]))
            except Exception:  # noqa: BLE001
                pass
        return await orig(self, *args, **kwargs)

    reset_path._ack_probe = True
    return reset_path


def _on_event(event: Any) -> None:
    rec = S.rec
    if rec is None:
        return
    name = getattr(getattr(event, "type", None), "name", "")
    if name == "ACK":
        p = event.payload or {}
        code = str(p.get("code", ""))
        now = _now_ms()
        e = S.pending.get(code)
        if e is None:
            rec.emit("ack", None, code=code, trip_ms=p.get("trip_time"), matched=False)
            return
        sends = S.msgs.get(e["msg_id"], [])
        later = [s for s in sends if s["attempt_seq"] > e["attempt_seq"]]
        e["acks"] = e.get("acks", 0) + 1
        rec.emit("ack", e["msg_id"], code=code, trip_ms=p.get("trip_time"), matched=True,
                 attempt_seq=e["attempt_seq"], attempt=e.get("attempt"), route="flood" if e["flood"] else "direct",
                 since_sent_ms=round(now - e["mono_sent"]), suggested_timeout_ms=e["sugg"],
                 lib_wait_ms=round(e["sugg"] * 1.2),
                 after_later_attempt=bool(later), later_attempts=len(later),
                 since_last_attempt_ms=round(now - later[-1]["mono_sent"]) if later else None,
                 duplicate=e["acks"] > 1)
    elif name == "RX_LOG_DATA":
        p = event.payload or {}
        raw_hex = p.get("payload")
        if not raw_hex:
            return
        pk = parse_packet(bytes.fromhex(raw_hex))
        if not pk:
            return
        body = pk["payload"]
        if pk["ptype"] == 3 and len(body) >= 4:            # plain ACK
            code = body[:4].hex()
            if code in S.pending:
                e = S.pending[code]
                rec.emit("rx", e["msg_id"], ptype="ack", code=code, attempt_seq=e["attempt_seq"],
                         route=pk["route"], hops=pk["hops"], hash_size=pk["hash_size"], len=pk["len"],
                         snr=p.get("snr"), rssi=p.get("rssi"), since_sent_ms=round(_now_ms() - e["mono_sent"]))
        elif pk["ptype"] in (2, 8) and len(body) >= 4:      # TXT_MSG or PATH to the bot
            if body[0:1].hex() != _bot_hash():
                return
            src, cipher = body[1:2].hex(), body[4:]
            tail = _fp(cipher[16:]) if len(cipher) > 16 else ""
            key = (src, pk["ptype"], len(cipher), tail or _fp(cipher))
            now = _now_ms()
            seen = S.recent_rx.get(key)
            if seen and (now - seen[2]) > 120_000:
                seen = None
            if seen:
                seen[1] += 1
                gap, first_gap = round(now - seen[2]), round(now - seen[0])
                seen[2] = now
                n = seen[1]
            else:
                S.recent_rx[key] = [now, 1, now]
                gap = first_gap = None
                n = 1
            rec.emit("rx", None, ptype="txt" if pk["ptype"] == 2 else "path", src=src, route=pk["route"],
                     hops=pk["hops"], hash_size=pk["hash_size"], len=pk["len"], cipher_len=len(cipher),
                     head_fp=_fp(cipher[:16]), tail_fp=tail or None, copy_no=n, gap_ms=gap, since_first_ms=first_gap,
                     snr=p.get("snr"), rssi=p.get("rssi"))


def _wrap_dispatch(orig):
    @functools.wraps(orig)
    async def dispatch(self, event):
        try:
            _on_event(event)
        except Exception:  # noqa: BLE001
            pass
        return await orig(self, event)

    dispatch._ack_probe = True
    return dispatch


def install(bot: Any, rec: Recorder) -> bool:
    """Wrap the library methods once (class level); returns False if the library looks different."""
    S.bot, S.rec = bot, rec
    if S.installed:
        return True
    from meshcore.commands.messaging import MessagingCommands
    from meshcore.commands.contact import ContactCommands
    from meshcore.events import EventDispatcher
    targets = [(MessagingCommands, "send_msg_with_retry", _wrap_retry), (MessagingCommands, "send_msg", _wrap_send),
               (ContactCommands, "reset_path", _wrap_reset), (EventDispatcher, "dispatch", _wrap_dispatch)]
    if not all(hasattr(c, n) for c, n, _ in targets):
        return False
    for cls, name, wrap in targets:
        fn = getattr(cls, name)
        if not getattr(fn, "_ack_probe", False):
            setattr(cls, name, wrap(fn))
    S.installed = True
    return True


def detach() -> None:
    """Stop recording; the wrappers stay but pass everything straight through."""
    S.rec = None


# ---------------------------------------------------------------- evaluation (web page, export)

def _load(conn: sqlite3.Connection, since: float) -> list:
    ensure_table(conn)
    rows = conn.execute(f"SELECT ts,kind,msg_id,data FROM {TABLE} WHERE ts >= ? ORDER BY id", (since,)).fetchall()
    out = []
    for ts, kind, mid, data in rows:
        try:
            d = json.loads(data)
        except Exception:  # noqa: BLE001
            d = {}
        d.update({"ts": ts, "kind": kind, "msg_id": mid})
        out.append(d)
    return out


def _pct(vals: list, q: float) -> Optional[float]:
    v = sorted(x for x in vals if x is not None)
    if not v:
        return None
    return round(v[min(len(v) - 1, int(round(q * (len(v) - 1))))])


def summary(conn: sqlite3.Connection, days: int = 7) -> dict:
    ev = _load(conn, time.time() - days * 86400)
    # messages are unique per (boot, msg_id)
    msgs: dict = {}
    for e in ev:
        if e["msg_id"] is None or e["kind"] not in ("msg_start", "msg_end", "sent", "ack", "flood_switch", "send_error"):
            continue
        m = msgs.setdefault((e.get("boot"), e["msg_id"]), {"sent": [], "acks": [], "switch": None})
        if e["kind"] == "msg_start":
            m["start"] = e
        elif e["kind"] == "msg_end":
            m["end"] = e
        elif e["kind"] == "sent":
            m["sent"].append(e)
        elif e["kind"] == "ack":
            m["acks"].append(e)
        elif e["kind"] == "flood_switch":
            m["switch"] = e
    res = {"days": days, "messages": 0, "attempts": 0, "attempts_direct": 0, "attempts_flood": 0,
           "acked": 0, "acked_without_retry": 0, "first_attempt_arrived": 0, "not_acked": 0, "flood_switches": 0,
           "acks": 0, "acks_after_lib_timeout": 0, "acks_after_later_attempt": 0,
           "needless_retries": 0, "needless_flood_switches": 0, "late_ack_rows": []}
    rtt_by: dict = {}
    ratio_by: dict = {}
    for m in msgs.values():
        if not m["sent"]:
            continue
        res["messages"] += 1
        res["attempts"] += len(m["sent"])
        for s in m["sent"]:
            res["attempts_flood" if s.get("route") == "flood" else "attempts_direct"] += 1
        if m["switch"]:
            res["flood_switches"] += 1
        good = [a for a in m["acks"] if a.get("matched")]
        if good:
            res["acked"] += 1
            if min(a.get("attempt_seq", 99) for a in good) == 0:
                res["first_attempt_arrived"] += 1
            if len(m["sent"]) == 1:
                res["acked_without_retry"] += 1
        else:
            res["not_acked"] += 1
        for a in good:
            res["acks"] += 1
            key = f'{a.get("route")}'
            s = next((x for x in m["sent"] if x.get("attempt_seq") == a.get("attempt_seq")), {})
            if a.get("route") == "direct" and s.get("hops") is not None:
                key = f'direct {s.get("hops")} hops'
            rtt_by.setdefault(key, []).append(a.get("trip_ms"))
            if a.get("suggested_timeout_ms"):
                ratio_by.setdefault(key, []).append(100.0 * (a.get("trip_ms") or 0) / a["suggested_timeout_ms"])
            late_t = a.get("since_sent_ms", 0) > (a.get("lib_wait_ms") or 1e12)
            res["acks_after_lib_timeout"] += late_t
            res["acks_after_later_attempt"] += bool(a.get("after_later_attempt"))
            if late_t or a.get("after_later_attempt"):
                res["late_ack_rows"].append({"ts": a["ts"], "route": a.get("route"), "hops": s.get("hops"),
                                             "attempt_seq": a.get("attempt_seq"), "trip_ms": a.get("trip_ms"),
                                             "suggested_ms": a.get("suggested_timeout_ms"),
                                             "lib_wait_ms": a.get("lib_wait_ms"),
                                             "later_attempts": a.get("later_attempts")})
        # a retry was needless when the ACK of an earlier attempt came in after the later attempt went out
        if good:
            first_acked = min(a.get("attempt_seq", 99) for a in good)
            needless = [s for s in m["sent"] if s.get("attempt_seq", 0) > first_acked]
            res["needless_retries"] += len(needless)
            if m["switch"] and m["switch"].get("before_attempt_seq", 99) > first_acked:
                res["needless_flood_switches"] += 1
    res["rtt"] = {k: {"n": len(v), "p50": _pct(v, .5), "p90": _pct(v, .9), "max": _pct(v, 1)} for k, v in rtt_by.items()}
    res["rtt_pct_of_suggested"] = {k: {"p50": _pct(v, .5), "p90": _pct(v, .9), "max": _pct(v, 1)}
                                   for k, v in ratio_by.items()}
    res["late_ack_rows"] = res["late_ack_rows"][-50:]
    # incoming DMs: retries of other companions towards the bot
    rx = [e for e in ev if e["kind"] == "rx" and e.get("ptype") in ("txt", "path")]
    copies = [e for e in rx if (e.get("copy_no") or 1) > 1]
    res["incoming"] = {"packets": len(rx), "first_copies": len(rx) - len(copies), "repeat_copies": len(copies),
                       "gap_ms": {"p50": _pct([e.get("gap_ms") for e in copies], .5),
                                  "p90": _pct([e.get("gap_ms") for e in copies], .9)},
                       "route_flood_share_pct": round(100.0 * sum(1 for e in rx if e.get("route") in (0, 1)) / len(rx))
                       if rx else None}
    res["radio_stats"] = stats_summary([e for e in ev if e["kind"] == "stats"])
    metas = [e for e in ev if e["kind"] == "meta"]
    res["meta"] = metas[-1] if metas else None
    return res


def stats_summary(rows: list) -> dict:
    """Local radio statistics of the bot's companion (CMD_GET_STATS, no radio traffic): sums of the counter
    increases between samples; a smaller uptime or counter means a reboot/reset and starts a new run."""
    keys = ("tx_air_secs", "rx_air_secs", "recv", "sent", "flood_tx", "direct_tx", "flood_rx", "direct_rx", "recv_errors")
    tot = {k: 0 for k in keys}
    prev = None
    noise, queue, flags = [], [], 0
    for r in rows:
        if r.get("noise_floor") is not None:
            noise.append(r["noise_floor"])
        if r.get("queue_len") is not None:
            queue.append(r["queue_len"])
        if r.get("errors"):
            flags += 1
        if prev is not None and (r.get("uptime") or 0) >= (prev.get("uptime") or 0):
            for k in keys:
                a, b = prev.get(k), r.get(k)
                if isinstance(a, (int, float)) and isinstance(b, (int, float)) and b >= a:
                    tot[k] += b - a
        prev = r
    rx_total = tot["recv"] + tot["recv_errors"]
    return {"samples": len(rows), **tot,
            "recv_error_rate_pct": round(100.0 * tot["recv_errors"] / rx_total, 2) if rx_total else None,
            "noise_floor_median": _pct(noise, .5), "noise_floor_p90": _pct(noise, .9),
            "queue_max": max(queue) if queue else None, "samples_with_error_flags": flags,
            "last": rows[-1] if rows else None}


def export_rows(conn: sqlite3.Connection, days: int = 30, anonymise: bool = True) -> list:
    rows = _load(conn, time.time() - days * 86400)
    if anonymise:
        salt = str(rows[0]["ts"]) if rows else ""
        for r in rows:
            if r.get("dst"):
                r["dst"] = hashlib.sha256((salt + r["dst"]).encode()).hexdigest()[:8]
            if r.get("kind") == "meta":
                r.pop("name", None)
                r.pop("public_key", None)
    return rows
