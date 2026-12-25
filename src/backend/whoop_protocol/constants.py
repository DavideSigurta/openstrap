"""Minimal wire-protocol constants for safe telemetry interoperability."""
from __future__ import annotations

from enum import IntEnum


class PacketType(IntEnum):
    COMMAND = 35
    COMMAND_RESPONSE = 36
    REALTIME_DATA = 40
    HISTORICAL_DATA = 47
    EVENT = 48
    METADATA = 49


class MetadataCode(IntEnum):
    HISTORY_START = 1
    HISTORY_END = 2
    HISTORY_COMPLETE = 3


class CommandCode(IntEnum):
    """Curated read-only and telemetry-control commands (no DFU/reboot/wipe/force-trim)."""

    TOGGLE_REALTIME_HR = 3
    REPORT_VERSION_INFO = 7
    SET_CLOCK = 10
    GET_CLOCK = 11
    TOGGLE_GENERIC_HR_PROFILE = 14
    ABORT_HISTORICAL_TRANSMITS = 20
    SEND_HISTORICAL_DATA = 22
    HISTORICAL_DATA_RESULT = 23
    GET_BATTERY_LEVEL = 26
    GET_HELLO_HARVARD = 35
    SEND_R10_R11_REALTIME = 63
    ENTER_HIGH_FREQ_SYNC = 96
    EXIT_HIGH_FREQ_SYNC = 97
    GET_EXTENDED_BATTERY_INFO = 98


class EventCode(IntEnum):
    BATTERY_LEVEL = 3
    CHARGING_ON = 7
    CHARGING_OFF = 8
    WRIST_ON = 9
    WRIST_OFF = 10
    BLE_CONNECTION_UP = 11
    BLE_CONNECTION_DOWN = 12
    RTC_LOST = 13
    DOUBLE_TAP = 14
    BOOT = 15
    SET_RTC = 16
    BATTERY_PACK_CONNECTED = 21
    BATTERY_PACK_REMOVED = 22
    BLE_BONDED = 23
    BLE_HR_PROFILE_ENABLED = 24
    BLE_HR_PROFILE_DISABLED = 25
    HIGH_FREQ_SYNC_ENABLED = 97
    HIGH_FREQ_SYNC_DISABLED = 98


def format_enum(enum_cls: type[IntEnum], raw: int) -> str:
    """Format a wire code as `NAME(raw)` or `0xXX(raw)` if unrecognized."""
    try:
        return f"{enum_cls(raw).name}({raw})"
    except ValueError:
        return f"0x{raw:02X}({raw})"


def packet_type_name(raw: int) -> str:
    try:
        return PacketType(raw).name
    except ValueError:
        return f"type{raw}"
