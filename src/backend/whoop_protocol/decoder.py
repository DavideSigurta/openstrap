"""Independent binary decoder and stream extractors for OpenStrap BLE telemetry."""
from __future__ import annotations

import math
import struct
from typing import Any, Iterable

from .constants import (
    CommandCode,
    EventCode,
    MetadataCode,
    PacketType,
    format_enum,
    packet_type_name,
)
from .framing import FRAME_START_BYTE, verify_frame


def _u8(frame: bytes, off: int) -> int | None:
    return frame[off] if off + 1 <= len(frame) else None


def _u16(frame: bytes, off: int) -> int | None:
    return struct.unpack_from("<H", frame, off)[0] if off + 2 <= len(frame) else None


def _u32(frame: bytes, off: int) -> int | None:
    return struct.unpack_from("<I", frame, off)[0] if off + 4 <= len(frame) else None


def _f32(frame: bytes, off: int) -> float | None:
    if off + 4 > len(frame):
        return None
    val = struct.unpack_from("<f", frame, off)[0]
    return val if math.isfinite(val) else None


def _decode_realtime_data(
    frame: bytes, length: int | None, parsed: dict[str, Any]
) -> None:
    body_end = min(length, len(frame)) if length is not None else len(frame)
    body = frame[:body_end]
    ts = _u32(body, 6)
    subsec = _u16(body, 10)
    hr = _u8(body, 12)
    rr_count = _u8(body, 13)
    if ts is not None:
        parsed["timestamp"] = ts
    if subsec is not None:
        parsed["subseconds"] = subsec
    if hr is not None:
        parsed["heart_rate"] = hr
    if rr_count is not None:
        parsed["rr_count"] = rr_count
    rr_vals: list[int] = []
    for idx in range(rr_count or 0):
        val = _u16(body, 14 + idx * 2)
        if val is None:
            break
        if val != 0:
            rr_vals.append(val)
    parsed["rr_intervals"] = rr_vals


def _decode_historical_data(frame: bytes, parsed: dict[str, Any]) -> None:
    version = frame[5]
    parsed["hist_version"] = version
    if version not in (5, 7, 9, 12, 24):
        return

    unix_ts = _u32(frame, 11)
    hr = _u8(frame, 21)
    rr_count = _u8(frame, 22)
    if unix_ts is not None:
        parsed["unix"] = unix_ts
    if hr is not None:
        parsed["heart_rate"] = hr
    if rr_count is not None:
        parsed["rr_count"] = rr_count

    rr_vals: list[int] = []
    for idx in range(min(rr_count or 0, 4)):
        val = _u16(frame, 23 + idx * 2)
        if val:
            rr_vals.append(val)
    parsed["rr_intervals"] = rr_vals

    if version not in (12, 24):
        return

    for key, off, reader in (
        ("gravity_x", 40, _f32),
        ("gravity_y", 44, _f32),
        ("gravity_z", 48, _f32),
        ("spo2_red", 68, _u16),
        ("spo2_ir", 70, _u16),
        ("skin_temp_raw", 72, _u16),
        ("resp_rate_raw", 80, _u16),
        ("signal_quality", 82, _u16),
    ):
        val = reader(frame, off)
        if val is not None:
            parsed[key] = val

    # Observational SpO2 ADC trailer field present on resp_rate_raw == 2817 bursts
    if len(frame) >= 92:
        u86 = _u16(frame, 86)
        if parsed.get("resp_rate_raw") == 2817 and u86 is not None and 0 < u86 <= 32767:
            parsed["raw_spo2_u86"] = u86


def _decode_event(frame: bytes, length: int | None, parsed: dict[str, Any]) -> None:
    ev_code = _u8(frame, 6)
    if ev_code is not None:
        parsed["event"] = format_enum(EventCode, ev_code)
    ev_ts = _u32(frame, 8)
    if ev_ts is not None:
        parsed["event_timestamp"] = ev_ts

    if ev_code == EventCode.BATTERY_LEVEL:
        soc = _u16(frame, 17)
        if soc is not None and 0 <= soc <= 1100:
            parsed["battery_pct"] = soc / 10.0
        mv = _u16(frame, 21)
        if mv is not None and 3000 <= mv <= 4300:
            parsed["battery_mV"] = mv
        # Explicit charging bit at offset 26 only when strictly within the packet body;
        # never infer charging state from voltage.
        if length is not None and 26 < length:
            ch = _u8(frame, 26)
            if ch is not None:
                parsed["battery_charging"] = ch & 1


def _decode_command_response(frame: bytes, length: int | None, parsed: dict[str, Any]) -> None:
    cmd_code = _u8(frame, 6)
    if cmd_code is not None:
        parsed["resp_cmd"] = format_enum(CommandCode, cmd_code)
    if length is None or length < 7:
        return

    pay = frame[7 : min(length, len(frame))]
    if cmd_code == CommandCode.GET_BATTERY_LEVEL and len(pay) >= 4:
        parsed["battery_pct"] = struct.unpack_from("<H", pay, 2)[0] / 10.0
    elif cmd_code == CommandCode.GET_CLOCK and len(pay) >= 6:
        parsed["clock"] = struct.unpack_from("<I", pay, 2)[0]
    elif cmd_code == CommandCode.GET_EXTENDED_BATTERY_INFO and len(pay) >= 9:
        parsed["battery_mV"] = struct.unpack_from("<H", pay, 7)[0]
    elif cmd_code == CommandCode.REPORT_VERSION_INFO and len(pay) >= 31:
        buf = pay[:35] if len(pay) >= 35 else pay[:31].ljust(35, b"\x00")
        parts = struct.unpack_from("<8I", buf, 3)
        parsed["fw_harvard"] = f"{parts[0]}.{parts[1]}.{parts[2]}.{parts[3]}"
        parsed["fw_boylston"] = f"{parts[4]}.{parts[5]}.{parts[6]}.{parts[7]}"


def _decode_metadata(frame: bytes, length: int | None, parsed: dict[str, Any]) -> None:
    meta_code = _u8(frame, 6)
    if meta_code is not None:
        parsed["meta_type"] = format_enum(MetadataCode, meta_code)
    if length is None:
        return
    pay = frame[7 : min(length, len(frame))]
    if len(pay) >= 14:
        unix_ts, subsec, unk0, trim = struct.unpack_from("<IHII", pay, 0)
        parsed["unix"] = unix_ts
        parsed["subsec"] = subsec
        parsed["unk0"] = unk0
        parsed["trim_cursor"] = trim


def parse_frame(frame: bytes) -> dict[str, Any]:
    """Decode a single framed BLE packet into a normalized dictionary."""
    out: dict[str, Any] = {"ok": False, "raw": frame.hex(), "len_bytes": len(frame)}
    if len(frame) < 8 or frame[0] != FRAME_START_BYTE:
        out["type_name"] = "INVALID/FRAGMENT"
        return out

    check = verify_frame(frame)
    pkt_type = frame[4]
    seq = frame[5]
    type_name = packet_type_name(pkt_type)
    cmd_name = (
        format_enum(CommandCode, frame[6])
        if pkt_type in (PacketType.COMMAND, PacketType.COMMAND_RESPONSE) and len(frame) > 6
        else None
    )

    if not check.ok:
        out.update(
            {
                "ok": False,
                "crc_ok": False,
                "type_name": type_name,
                "seq": seq,
                "cmd_name": cmd_name,
                "parsed": {},
            }
        )
        return out

    parsed: dict[str, Any] = {}

    if pkt_type == PacketType.REALTIME_DATA:
        _decode_realtime_data(frame, check.length, parsed)
    elif pkt_type == PacketType.HISTORICAL_DATA:
        _decode_historical_data(frame, parsed)
    elif pkt_type == PacketType.EVENT:
        _decode_event(frame, check.length, parsed)
    elif pkt_type == PacketType.COMMAND_RESPONSE:
        _decode_command_response(frame, check.length, parsed)
    elif pkt_type == PacketType.METADATA:
        _decode_metadata(frame, check.length, parsed)

    out.update(
        {
            "ok": True,
            "crc_ok": True,
            "type_name": type_name,
            "seq": seq,
            "cmd_name": cmd_name,
            "parsed": parsed,
        }
    )
    return out


def _to_wall_ts(device_ts: int | None, device_clock_ref: int, wall_clock_ref: int) -> int | None:
    if device_ts is None:
        return None
    return wall_clock_ref + (device_ts - device_clock_ref)


def _battery_row(ts: int | None, parsed: dict[str, Any]) -> dict[str, Any]:
    ch = parsed.get("battery_charging")
    return {
        "ts": ts,
        "soc": parsed.get("battery_pct"),
        "mv": parsed.get("battery_mV"),
        "charging": bool(ch) if ch is not None else None,
    }


def extract_streams(
    parsed_results: Iterable[dict[str, Any]],
    device_clock_ref: int,
    wall_clock_ref: int,
) -> dict[str, list[dict[str, Any]]]:
    """Extract realtime HR, RR, device events, and battery rows from parsed frames."""
    out: dict[str, list[dict[str, Any]]] = {
        "hr": [],
        "rr": [],
        "events": [],
        "battery": [],
    }
    for res in parsed_results:
        if not res.get("ok") or res.get("crc_ok") is not True:
            continue
        p = res.get("parsed") or {}
        tname = res.get("type_name")
        if tname == "REALTIME_DATA":
            ts = _to_wall_ts(p.get("timestamp"), device_clock_ref, wall_clock_ref)
            if ts is not None and p.get("heart_rate"):
                out["hr"].append({"ts": ts, "bpm": p["heart_rate"]})
            for seq_idx, rr in enumerate(p.get("rr_intervals", [])):
                out["rr"].append({"ts": ts, "seq": seq_idx, "rr_ms": rr})
        elif tname == "EVENT":
            ts = p.get("event_timestamp")
            ev_kind = p.get("event")
            payload = {k: v for k, v in p.items() if k not in ("event", "event_timestamp")}
            out["events"].append({"ts": ts, "kind": ev_kind, "payload": payload})
            if (ev_kind or "").startswith("BATTERY_LEVEL") and (
                "battery_pct" in p or "battery_mV" in p
            ):
                out["battery"].append(_battery_row(ts, p))
        elif tname == "COMMAND_RESPONSE":
            if "battery_pct" in p or "battery_mV" in p:
                out["battery"].append(_battery_row(wall_clock_ref, p))
    return out


def extract_historical_streams(
    parsed_results: Iterable[dict[str, Any]],
    device_clock_ref: int,
    wall_clock_ref: int,
) -> dict[str, list[dict[str, Any]]]:
    """Extract historical offload biometric records, events, and battery rows."""
    out: dict[str, list[dict[str, Any]]] = {
        "hr": [],
        "rr": [],
        "spo2": [],
        "skin_temp": [],
        "resp": [],
        "gravity": [],
        "events": [],
        "battery": [],
    }
    for res in parsed_results:
        if not res.get("ok") or res.get("crc_ok") is not True:
            continue
        p = res.get("parsed") or {}
        tname = res.get("type_name")
        if tname == "HISTORICAL_DATA":
            ts = p.get("unix")
            if ts is None:
                continue
            if p.get("heart_rate"):
                out["hr"].append({"ts": ts, "bpm": p["heart_rate"]})
            for seq_idx, rr in enumerate(p.get("rr_intervals", [])):
                out["rr"].append({"ts": ts, "seq": seq_idx, "rr_ms": rr})
            if "spo2_red" in p:
                out["spo2"].append(
                    {
                        "ts": ts,
                        "red": p.get("spo2_red"),
                        "ir": p.get("spo2_ir"),
                        "raw_spo2_u86": p.get("raw_spo2_u86"),
                        "unit": "raw_adc",
                    }
                )
            if "skin_temp_raw" in p:
                out["skin_temp"].append({"ts": ts, "raw": p["skin_temp_raw"], "unit": "raw_adc"})
            if "resp_rate_raw" in p:
                out["resp"].append({"ts": ts, "raw": p["resp_rate_raw"], "unit": "raw_adc"})
            if "gravity_x" in p:
                out["gravity"].append(
                    {
                        "ts": ts,
                        "x": p.get("gravity_x"),
                        "y": p.get("gravity_y"),
                        "z": p.get("gravity_z"),
                        "unit": "g",
                    }
                )
        elif tname == "EVENT":
            ts = p.get("event_timestamp")
            ev_kind = p.get("event")
            payload = {k: v for k, v in p.items() if k not in ("event", "event_timestamp")}
            out["events"].append({"ts": ts, "kind": ev_kind, "payload": payload})
            if (ev_kind or "").startswith("BATTERY_LEVEL") and (
                "battery_pct" in p or "battery_mV" in p
            ):
                out["battery"].append(_battery_row(ts, p))
        elif tname == "COMMAND_RESPONSE":
            if "battery_pct" in p or "battery_mV" in p:
                out["battery"].append(_battery_row(wall_clock_ref, p))
    return out
