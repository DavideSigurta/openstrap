"""Tests for the OpenStrap BLE wire codec and cross-language binary parity."""
from datetime import datetime, timezone
import struct

from app.archive import ArchivedBatch
from app.models import RawBatchRequest
from app.store import InMemoryStore
from whoop_protocol import (
    CommandCode,
    EventCode,
    MetadataCode,
    PacketType,
    Reassembler,
    crc8,
    crc32,
    extract_historical_streams,
    extract_streams,
    frame_from_payload,
    parse_frame,
    verify_frame,
)


def test_crc8_and_crc32_known_vectors():
    """Verify exact CRC-8/SMBus and IEEE CRC-32 parity against standard test vectors."""
    assert crc8(b"123456789") == 0xF4
    assert crc32(b"123456789") == 0xCBF43926


def test_curated_safe_command_and_event_codes():
    assert CommandCode.TOGGLE_GENERIC_HR_PROFILE == 14
    assert CommandCode.SEND_R10_R11_REALTIME == 63
    assert CommandCode.ENTER_HIGH_FREQ_SYNC == 96
    assert CommandCode.EXIT_HIGH_FREQ_SYNC == 97
    assert EventCode.BLE_HR_PROFILE_ENABLED == 24
    assert EventCode.BLE_HR_PROFILE_DISABLED == 25
    assert MetadataCode.HISTORY_END == 2

    forbidden = {25, 29, 31, 32, 36, 37, 38, 45, 49, 50, 51, 52, 99}
    exposed = {int(c) for c in CommandCode}
    assert exposed.isdisjoint(forbidden)


def test_framing_and_reassembler_roundtrip():
    payload = bytes([0x01, 0x02, 0x03, 0x04, 0x05])
    frame = frame_from_payload(payload, type_byte=PacketType.COMMAND, seq=7, cmd=14)

    check = verify_frame(frame)
    assert check.ok is True
    assert check.crc8_ok is True
    assert check.crc32_ok is True

    corrupted = bytearray(frame)
    corrupted[8] ^= 0xFF
    assert verify_frame(bytes(corrupted)).ok is False

    reassembler = Reassembler()
    assert reassembler.feed(b"\x00\x01" + frame[:5]) == []
    recovered = reassembler.feed(frame[5:])
    assert recovered == [frame]


def test_realtime_metadata_command_response_and_event_binary_parity():
    # 1. REALTIME_DATA (matches Swift WhoopProtocolTests vector byte-for-byte)
    rt_inner = bytes([40, 2]) + struct.pack("<IHBBHH", 1000, 250, 68, 2, 880, 895)
    rt_len = len(rt_inner) + 4
    rt_len_bytes = struct.pack("<H", rt_len)
    rt_frame = bytes([0xAA]) + rt_len_bytes + bytes([crc8(rt_len_bytes)]) + rt_inner + struct.pack("<I", crc32(rt_inner))

    parsed_rt = parse_frame(rt_frame)
    assert parsed_rt["ok"] is True
    assert parsed_rt["crc_ok"] is True
    assert parsed_rt["type_name"] == "REALTIME_DATA"
    assert parsed_rt["parsed"]["timestamp"] == 1000
    assert parsed_rt["parsed"]["heart_rate"] == 68
    assert parsed_rt["parsed"]["rr_intervals"] == [880, 895]

    # 2. METADATA HISTORY_END
    meta_payload = struct.pack("<IHII", 1_765_380_100, 0, 0, 45_678)
    parsed_meta = parse_frame(frame_from_payload(meta_payload, type_byte=49, seq=1, cmd=2))
    assert parsed_meta["type_name"] == "METADATA"
    assert parsed_meta["parsed"]["meta_type"] == "HISTORY_END(2)"
    assert parsed_meta["parsed"]["unix"] == 1_765_380_100
    assert parsed_meta["parsed"]["trim_cursor"] == 45_678

    # 3. COMMAND_RESPONSE GET_CLOCK
    clock_payload = struct.pack("<HHI", 0, 0, 1_765_381_234)[2:]
    parsed_clk = parse_frame(frame_from_payload(clock_payload, type_byte=36, seq=2, cmd=11))
    assert parsed_clk["parsed"]["clock"] == 1_765_381_234

    # 4. EVENT BATTERY_LEVEL explicit charging bit (never inferred from mV)
    ev_pay = bytearray(21)
    struct.pack_into("<I", ev_pay, 1, 1_765_400_000)
    struct.pack_into("<H", ev_pay, 10, 950)
    struct.pack_into("<H", ev_pay, 14, 4250)
    ev_pay[19] = 0x02  # bit 0 == 0 -> not charging
    parsed_ev = parse_frame(frame_from_payload(bytes(ev_pay), type_byte=48, seq=3, cmd=3))
    assert parsed_ev["parsed"]["battery_pct"] == 95.0
    assert parsed_ev["parsed"]["battery_mV"] == 4250
    assert parsed_ev["parsed"]["battery_charging"] == 0


def test_identical_rr_intervals_in_same_second_preserved():
    """Two identical RR intervals in the same packet/second must get distinct `seq`
    values (0, 1) so ON CONFLICT (device_id, ts, seq) never drops beats for RMSSD."""
    parsed = [
        {
            "ok": True,
            "crc_ok": True,
            "type_name": "HISTORICAL_DATA",
            "parsed": {
                "unix": 1765380000,
                "heart_rate": 75,
                "rr_intervals": [800, 800],
            },
        }
    ]
    streams = extract_historical_streams(parsed, device_clock_ref=0, wall_clock_ref=1765380000)
    assert streams["rr"] == [
        {"ts": 1765380000, "seq": 0, "rr_ms": 800},
        {"ts": 1765380000, "seq": 1, "rr_ms": 800},
    ]

    rt_parsed = [
        {
            "ok": True,
            "crc_ok": True,
            "type_name": "REALTIME_DATA",
            "parsed": {
                "timestamp": 100,
                "heart_rate": 75,
                "rr_intervals": [800, 800],
            },
        }
    ]
    rt_streams = extract_streams(rt_parsed, device_clock_ref=100, wall_clock_ref=1765380000)
    assert rt_streams["rr"] == [
        {"ts": 1765380000, "seq": 0, "rr_ms": 800},
        {"ts": 1765380000, "seq": 1, "rr_ms": 800},
    ]

    store = InMemoryStore()
    req = RawBatchRequest(
        batch_id="rr-test-001",
        device_id="DEMO-STRAP-01",
        device_clock_ref=100,
        wall_clock_ref=datetime(2026, 12, 10, 16, 0, tzinfo=timezone.utc),
    )
    archived = ArchivedBatch(
        file_path="DEMO-STRAP-01/2026-12-10/rr-test-001.bin",
        sha256="abc",
        byte_size=10,
        already_existed=False,
    )
    assert store.record_raw_batch(req, archived, streams, packet_count=1) is False
    assert len(store.rr_intervals) == 2
    assert store.rr_intervals[("DEMO-STRAP-01", 1765380000, 0)] == 800
    assert store.rr_intervals[("DEMO-STRAP-01", 1765380000, 1)] == 800

    assert store.record_raw_batch(req, archived, streams, packet_count=1) is True
    assert len(store.rr_intervals) == 2


def _historical_v24_frame(resp_rate_raw: int, u86: int) -> bytes:
    payload = bytearray(96 - 7)
    struct.pack_into("<I", payload, 11 - 7, 1765380000)
    struct.pack_into("<B", payload, 21 - 7, 72)
    struct.pack_into("<B", payload, 22 - 7, 2)
    struct.pack_into("<HH", payload, 23 - 7, 940, 955)
    struct.pack_into("<fff", payload, 40 - 7, 0.25, -0.5, 0.75)
    struct.pack_into("<H", payload, 68 - 7, 12000)
    struct.pack_into("<H", payload, 70 - 7, 13000)
    struct.pack_into("<H", payload, 72 - 7, 3150)
    struct.pack_into("<H", payload, 80 - 7, resp_rate_raw)
    struct.pack_into("<H", payload, 86 - 7, u86)
    return frame_from_payload(bytes(payload), type_byte=47, seq=24, cmd=0)


def test_historical_raw_spo2_u86_extracted_for_resp_2817():
    frame = _historical_v24_frame(resp_rate_raw=2817, u86=1234)
    parsed = parse_frame(frame)
    assert parsed["ok"] is True
    assert parsed["crc_ok"] is True
    assert parsed["parsed"]["raw_spo2_u86"] == 1234
    assert parsed["parsed"]["gravity_x"] == 0.25
    assert parsed["parsed"]["gravity_y"] == -0.5
    assert parsed["parsed"]["gravity_z"] == 0.75

    streams = extract_historical_streams(
        [parsed], device_clock_ref=0, wall_clock_ref=1765380000
    )
    assert streams["spo2"] == [
        {
            "ts": 1765380000,
            "red": 12000,
            "ir": 13000,
            "raw_spo2_u86": 1234,
            "unit": "raw_adc",
        }
    ]


def test_historical_raw_spo2_u86_none_for_resp_3073():
    frame = _historical_v24_frame(resp_rate_raw=3073, u86=1234)
    parsed = parse_frame(frame)
    assert parsed["ok"] is True
    assert parsed["crc_ok"] is True
    assert "raw_spo2_u86" not in parsed["parsed"]

    streams = extract_historical_streams(
        [parsed], device_clock_ref=0, wall_clock_ref=1765380000
    )
    assert streams["spo2"] == [
        {
            "ts": 1765380000,
            "red": 12000,
            "ir": 13000,
            "raw_spo2_u86": None,
            "unit": "raw_adc",
        }
    ]


def test_corrupted_crc8_crc32_and_truncated_frames_rejected_by_parser_and_extractors():
    """Frames with invalid CRC-8, invalid CRC-32, or truncated length must never leak into streams."""
    valid_hist = _historical_v24_frame(resp_rate_raw=2817, u86=1234)

    bad_crc8 = bytearray(valid_hist)
    bad_crc8[3] ^= 0xFF

    bad_crc32 = bytearray(valid_hist)
    bad_crc32[-1] ^= 0xFF

    truncated = valid_hist[:-2]

    for bad in (bytes(bad_crc8), bytes(bad_crc32), truncated):
        parsed = parse_frame(bad)
        assert parsed["ok"] is False
        assert parsed["crc_ok"] is False
        assert parsed["parsed"] == {}
        streams = extract_historical_streams(
            [parsed], device_clock_ref=0, wall_clock_ref=1765380000
        )
        assert streams["hr"] == []
        assert streams["rr"] == []
        assert streams["gravity"] == []

    # Realtime 0 bpm is dropped and excessive rr_count never reads CRC-32 trailer bytes
    rt_inner = bytes([40, 2]) + struct.pack("<IHBBH", 1000, 0, 0, 5, 850)
    rt_len = len(rt_inner) + 4
    rt_len_bytes = struct.pack("<H", rt_len)
    rt_frame = (
        bytes([0xAA])
        + rt_len_bytes
        + bytes([crc8(rt_len_bytes)])
        + rt_inner
        + struct.pack("<I", crc32(rt_inner))
    )
    parsed_rt = parse_frame(rt_frame)
    assert parsed_rt["ok"] is True
    assert parsed_rt["parsed"]["rr_intervals"] == [850]
    rt_streams = extract_streams([parsed_rt], device_clock_ref=1000, wall_clock_ref=1765380000)
    assert rt_streams["hr"] == []
    assert rt_streams["rr"] == [{"ts": 1765380000, "seq": 0, "rr_ms": 850}]


def test_non_finite_gravity_float32_filtered():
    payload = bytearray(96 - 7)
    struct.pack_into("<I", payload, 11 - 7, 1765380000)
    struct.pack_into("<B", payload, 21 - 7, 65)
    struct.pack_into("<fff", payload, 40 - 7, float("nan"), float("inf"), 0.5)
    frame = frame_from_payload(bytes(payload), type_byte=47, seq=24, cmd=0)
    parsed = parse_frame(frame)
    assert parsed["ok"] is True
    assert "gravity_x" not in parsed["parsed"]
    assert "gravity_y" not in parsed["parsed"]
    assert parsed["parsed"]["gravity_z"] == 0.5
