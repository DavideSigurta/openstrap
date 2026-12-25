"""Independent binary frame envelope codec (CRC-8/SMBus + IEEE CRC-32 + BLE reassembler).

Wire envelope:
    byte 0       : SOF marker (0xAA)
    bytes 1..2   : uint16 LE `length` = len(inner) + 4  (covers inner + CRC-32 trailer)
    byte 3       : CRC-8 (polynomial 0x07, init 0x00) over bytes 1..2
    bytes 4..L-1 : inner packet `[packet_type, seq, cmd_or_payload...]`
    bytes L..L+3 : IEEE 802.3 CRC-32 (uint32 LE) over `inner`
Total frame size = `length + 4` bytes (minimum valid `length` is 7, i.e. 11 total bytes).
"""
from __future__ import annotations

from dataclasses import dataclass
import struct
import zlib

FRAME_START_BYTE = 0xAA
_MAX_FRAME_LENGTH = 4096


def _build_crc8_table(poly: int = 0x07) -> tuple[int, ...]:
    table: list[int] = []
    for byte_val in range(256):
        crc = byte_val
        for _ in range(8):
            if crc & 0x80:
                crc = ((crc << 1) ^ poly) & 0xFF
            else:
                crc = (crc << 1) & 0xFF
        table.append(crc)
    return tuple(table)


_CRC8_TABLE = _build_crc8_table(0x07)


def crc8(data: bytes | bytearray | memoryview) -> int:
    """Compute CRC-8/SMBus (poly 0x07, init 0x00, no reflection/xorout)."""
    crc = 0
    for b in data:
        crc = _CRC8_TABLE[crc ^ b]
    return crc


def crc32(data: bytes | bytearray | memoryview) -> int:
    """Compute unsigned IEEE 802.3 CRC-32."""
    return zlib.crc32(data) & 0xFFFFFFFF


@dataclass(frozen=True)
class FrameCheck:
    ok: bool
    length: int | None = None
    crc8_ok: bool | None = None
    crc32_ok: bool | None = None


def verify_frame(frame: bytes) -> FrameCheck:
    """Validate SOF byte, length CRC-8, bounds, and payload CRC-32."""
    if len(frame) < 8 or frame[0] != FRAME_START_BYTE:
        return FrameCheck(ok=False)

    length = struct.unpack_from("<H", frame, 1)[0]
    hdr_ok = crc8(frame[1:3]) == frame[3]
    if not hdr_ok or length < 7 or length + 4 > len(frame):
        return FrameCheck(ok=False, length=length, crc8_ok=hdr_ok, crc32_ok=None)

    inner = frame[4:length]
    expected_crc = struct.unpack_from("<I", frame, length)[0]
    body_ok = crc32(inner) == expected_crc
    return FrameCheck(
        ok=hdr_ok and body_ok,
        length=length,
        crc8_ok=hdr_ok,
        crc32_ok=body_ok,
    )


def frame_from_payload(
    payload: bytes,
    *,
    type_byte: int = 35,
    seq: int = 0,
    cmd: int = 0,
) -> bytes:
    """Wrap `[type_byte, seq, cmd] + payload` in a valid CRC-8 + CRC-32 envelope."""
    inner = bytes((type_byte & 0xFF, seq & 0xFF, cmd & 0xFF)) + bytes(payload)
    length = len(inner) + 4
    len_bytes = struct.pack("<H", length)
    hdr_crc = bytes((crc8(len_bytes),))
    trailer = struct.pack("<I", crc32(inner))
    return bytes((FRAME_START_BYTE,)) + len_bytes + hdr_crc + inner + trailer


class Reassembler:
    """Stateful byte-stream accumulator that extracts complete BLE frames across fragments."""

    def __init__(self) -> None:
        self._buf = bytearray()

    def reset(self) -> None:
        self._buf.clear()

    def feed(self, chunk: bytes | bytearray) -> list[bytes]:
        if chunk:
            self._buf.extend(chunk)

        frames: list[bytes] = []
        while self._buf:
            sof_idx = self._buf.find(FRAME_START_BYTE)
            if sof_idx < 0:
                self._buf.clear()
                break
            if sof_idx > 0:
                del self._buf[:sof_idx]

            if len(self._buf) < 4:
                break

            length = struct.unpack_from("<H", self._buf, 1)[0]
            if crc8(self._buf[1:3]) != self._buf[3] or length < 7 or length > _MAX_FRAME_LENGTH:
                # False SOF byte inside noise/corrupted stream; advance by 1 byte and resync.
                del self._buf[:1]
                continue

            total = length + 4
            if len(self._buf) < total:
                break

            frame = bytes(self._buf[:total])
            del self._buf[:total]
            frames.append(frame)

        return frames
