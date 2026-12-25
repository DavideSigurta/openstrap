"""Independent BLE interoperability wire codec for OpenStrap (WHOOP 4.0 compatible).

Implements only the safe, read/telemetry subset of the binary BLE protocol:
- Envelope framing: `[0xAA][len: u16 LE][crc8(len)][inner...][crc32(inner): u32 LE]`
- Stream reassembly across fragmented BLE GATT notifications
- Decoders for `COMMAND_RESPONSE` (36), `REALTIME_DATA` (40), `HISTORICAL_DATA` (47),
  `EVENT` (48), and `METADATA` (49)
- Stream extractors for realtime and historical offload batches
"""
from .constants import CommandCode, EventCode, MetadataCode, PacketType
from .decoder import extract_historical_streams, extract_streams, parse_frame
from .framing import (
    FRAME_START_BYTE,
    FrameCheck,
    Reassembler,
    crc8,
    crc32,
    frame_from_payload,
    verify_frame,
)

__all__ = [
    "FRAME_START_BYTE",
    "CommandCode",
    "EventCode",
    "MetadataCode",
    "PacketType",
    "FrameCheck",
    "Reassembler",
    "crc8",
    "crc32",
    "frame_from_payload",
    "verify_frame",
    "parse_frame",
    "extract_streams",
    "extract_historical_streams",
]
