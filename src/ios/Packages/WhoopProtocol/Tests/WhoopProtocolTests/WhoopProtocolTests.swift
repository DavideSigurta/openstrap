import Foundation
import XCTest
@testable import WhoopProtocol

final class WhoopProtocolTests: XCTestCase {
    func testCRC8AndCRC32KnownVectors() {
        // Standard check vectors: "123456789" -> CRC-8/SMBus = 0xF4, IEEE CRC-32 = 0xCBF43926
        let vector = Array("123456789".utf8)
        XCTAssertEqual(crc8(vector), 0xF4)
        XCTAssertEqual(crc32(vector), 0xCBF43926)
    }

    func testCommandFramingAndReassemblerRoundtrip() {
        let frame = WhoopCommand.toggleGenericHRProfile.frame(
            seq: 7,
            payload: WhoopCommand.togglePayload(true)
        )
        let check = verifyFrame(frame)
        XCTAssertTrue(check.ok)
        XCTAssertEqual(check.crc8OK, true)
        XCTAssertEqual(check.crc32OK, true)
        XCTAssertEqual(frame[4], 35)
        XCTAssertEqual(frame[5], 7)
        XCTAssertEqual(frame[6], 14)
        XCTAssertEqual(frame[7], 1)

        var corrupted = frame
        corrupted[7] ^= 0xFF
        XCTAssertFalse(verifyFrame(corrupted).ok)

        let reassembler = Reassembler()
        XCTAssertTrue(reassembler.feed([0x00, 0x01] + Array(frame.prefix(5))).isEmpty)
        let recovered = reassembler.feed(Array(frame.dropFirst(5)))
        XCTAssertEqual(recovered, [frame])
    }

    func testSetClockPayloadLittleEndian() {
        let epoch: UInt32 = 0x6939_A1B2
        let payload = WhoopCommand.setClockPayload(epochSec: epoch)
        XCTAssertEqual(payload.count, 9)
        XCTAssertEqual(payload, [0xB2, 0xA1, 0x39, 0x69, 0x39, 0x04, 0x00, 0x00, 0x00])
        let frame = WhoopCommand.setClock.frame(seq: 1, payload: payload)
        XCTAssertTrue(verifyFrame(frame).ok)
    }

    func testNoDestructiveCommandsExposed() {
        let forbiddenOpcodes: Set<UInt8> = [25, 29, 31, 32, 36, 37, 38, 45, 49, 50, 51, 52, 99]
        let exposed = Set(WhoopCommand.allCases.map(\.rawValue))
        XCTAssertTrue(exposed.isDisjoint(with: forbiddenOpcodes))
    }

    func testAbortHistoricalAndHighFreqSyncCommands() {
        for (cmd, code, seq): (WhoopCommand, UInt8, UInt8) in [
            (.abortHistoricalTransmits, 20, 3),
            (.enterHighFreqSync, 96, 4),
            (.exitHighFreqSync, 97, 5),
        ] {
            XCTAssertEqual(cmd.rawValue, code)
            let frame = cmd.frame(seq: seq, payload: [0x00])
            let check = verifyFrame(frame)
            XCTAssertTrue(check.ok)
            XCTAssertEqual(frame[4], WhoopCommand.commandType)
            XCTAssertEqual(frame[5], seq)
            XCTAssertEqual(frame[6], code)
        }
    }

    func testRealtimeAndHistoricalV24BinaryParityVectors() {
        // 1. REALTIME_DATA (type 40): ts=1000, subsec=250, hr=68, rr=[880, 895]
        var rtInner: [UInt8] = [40, 2]
        let ts: UInt32 = 1000
        rtInner += [UInt8(ts & 0xFF), UInt8((ts >> 8) & 0xFF), UInt8((ts >> 16) & 0xFF), UInt8((ts >> 24) & 0xFF)]
        rtInner += [0xFA, 0x00] // subsec = 250
        rtInner += [68, 2]      // hr=68, rr_count=2
        rtInner += [0x70, 0x03, 0x7F, 0x03] // 880, 895
        let rtLen = UInt16(rtInner.count + 4)
        let rtLenBytes: [UInt8] = [UInt8(rtLen & 0xFF), UInt8(rtLen >> 8)]
        let rtCrc = crc32(rtInner)
        let rtFrame = [frameStartByte] + rtLenBytes + [crc8(rtLenBytes)] + rtInner + [
            UInt8(rtCrc & 0xFF), UInt8((rtCrc >> 8) & 0xFF),
            UInt8((rtCrc >> 16) & 0xFF), UInt8((rtCrc >> 24) & 0xFF),
        ]
        let parsedRT = parseFrame(rtFrame)
        XCTAssertTrue(parsedRT.ok)
        XCTAssertEqual(parsedRT.crcOK, true)
        XCTAssertEqual(parsedRT.typeName, "REALTIME_DATA")
        XCTAssertEqual(parsedRT.parsed["timestamp"]?.intValue, 1000)
        XCTAssertEqual(parsedRT.parsed["heart_rate"]?.intValue, 68)
        XCTAssertEqual(parsedRT.parsed["rr_intervals"]?.intArrayValue, [880, 895])

        // 2. HISTORICAL_DATA v24 (type 47, seq 24, 96 bytes) with gravity + spo2 + resp_rate_raw=2817 + u86=97
        var payload = [UInt8](repeating: 0, count: 96 - 7)
        func putU16(_ frameOff: Int, _ v: UInt16) {
            payload[frameOff - 7] = UInt8(v & 0xFF)
            payload[frameOff - 6] = UInt8(v >> 8)
        }
        func putU32(_ frameOff: Int, _ v: UInt32) {
            payload[frameOff - 7] = UInt8(v & 0xFF)
            payload[frameOff - 6] = UInt8((v >> 8) & 0xFF)
            payload[frameOff - 5] = UInt8((v >> 16) & 0xFF)
            payload[frameOff - 4] = UInt8((v >> 24) & 0xFF)
        }
        func putF32(_ frameOff: Int, _ v: Float) {
            putU32(frameOff, v.bitPattern)
        }

        putU32(11, 1_765_380_000)
        payload[21 - 7] = 62 // HR
        payload[22 - 7] = 2  // rr_count
        putU16(23, 940)
        putU16(25, 955)
        putF32(40, 0.25)
        putF32(44, -0.5)
        putF32(48, 0.75)
        putU16(68, 12000)
        putU16(70, 13000)
        putU16(72, 3150)
        putU16(80, 2817)
        putU16(82, 2018)
        putU16(86, 97)

        let histFrame = frameFromPayload(payload, type: 47, seq: 24, cmd: 0)
        let parsedHist = parseFrame(histFrame)
        XCTAssertTrue(parsedHist.ok)
        XCTAssertEqual(parsedHist.crcOK, true)
        XCTAssertEqual(parsedHist.typeName, "HISTORICAL_DATA")
        XCTAssertEqual(parsedHist.parsed["unix"]?.intValue, 1_765_380_000)
        XCTAssertEqual(parsedHist.parsed["heart_rate"]?.intValue, 62)
        XCTAssertEqual(parsedHist.parsed["rr_intervals"]?.intArrayValue, [940, 955])
        XCTAssertEqual(parsedHist.parsed["gravity_x"]?.doubleValue, 0.25)
        XCTAssertEqual(parsedHist.parsed["gravity_y"]?.doubleValue, -0.5)
        XCTAssertEqual(parsedHist.parsed["gravity_z"]?.doubleValue, 0.75)
        XCTAssertEqual(parsedHist.parsed["skin_temp_raw"]?.intValue, 3150)
        XCTAssertEqual(parsedHist.parsed["raw_spo2_u86"]?.intValue, 97)

        let streams = extractHistoricalStreams([parsedHist], deviceClockRef: 0, wallClockRef: 0)
        XCTAssertEqual(streams.hr, [HRSample(ts: 1_765_380_000, bpm: 62)])
        XCTAssertEqual(streams.rr.map(\.rrMs), [940, 955])
        XCTAssertEqual(streams.spo2.first?.rawSpo2U86, 97)
        XCTAssertEqual(streams.skinTemp.first?.raw, 3150)
        XCTAssertEqual(streams.gravity.first?.z, 0.75)
    }

    func testMetadataAndCommandResponseDecoding() {
        // METADATA HISTORY_END with unix + trim_cursor
        var metaPayload = [UInt8](repeating: 0, count: 14)
        let unix: UInt32 = 1_765_380_100
        let trim: UInt32 = 45_678
        metaPayload[0] = UInt8(unix & 0xFF)
        metaPayload[1] = UInt8((unix >> 8) & 0xFF)
        metaPayload[2] = UInt8((unix >> 16) & 0xFF)
        metaPayload[3] = UInt8((unix >> 24) & 0xFF)
        metaPayload[10] = UInt8(trim & 0xFF)
        metaPayload[11] = UInt8((trim >> 8) & 0xFF)
        metaPayload[12] = UInt8((trim >> 16) & 0xFF)
        metaPayload[13] = UInt8((trim >> 24) & 0xFF)

        let endFrame = frameFromPayload(metaPayload, type: 49, seq: 1, cmd: 2)
        XCTAssertEqual(classifyHistoricalMeta(parseFrame(endFrame)), .end(unix: unix, trim: trim))

        let startFrame = frameFromPayload([0x00], type: 49, seq: 1, cmd: 1)
        XCTAssertEqual(classifyHistoricalMeta(parseFrame(startFrame)), .start)

        let completeFrame = frameFromPayload([0x00], type: 49, seq: 1, cmd: 3)
        XCTAssertEqual(classifyHistoricalMeta(parseFrame(completeFrame)), .complete)

        // COMMAND_RESPONSE GET_CLOCK
        let clockVal: UInt32 = 1_765_381_234
        let clockPay: [UInt8] = [
            0x00, 0x00,
            UInt8(clockVal & 0xFF),
            UInt8((clockVal >> 8) & 0xFF),
            UInt8((clockVal >> 16) & 0xFF),
            UInt8((clockVal >> 24) & 0xFF),
        ]
        let clockResp = parseFrame(frameFromPayload(clockPay, type: 36, seq: 2, cmd: 11))
        XCTAssertEqual(clockResp.parsed["clock"]?.intValue, Int(clockVal))
    }

    private func batteryLevelEventFrame(
        ts: UInt32 = 1_765_400_000,
        socTenths: UInt16 = 835,
        mv: UInt16 = 4150,
        chargingByte: UInt8?
    ) -> [UInt8] {
        let payloadLen = chargingByte == nil ? 19 : 21
        var payload = [UInt8](repeating: 0, count: payloadLen)
        payload[1] = UInt8(ts & 0xFF)
        payload[2] = UInt8((ts >> 8) & 0xFF)
        payload[3] = UInt8((ts >> 16) & 0xFF)
        payload[4] = UInt8((ts >> 24) & 0xFF)
        payload[10] = UInt8(socTenths & 0xFF)
        payload[11] = UInt8(socTenths >> 8)
        payload[14] = UInt8(mv & 0xFF)
        payload[15] = UInt8(mv >> 8)
        if let chargingByte {
            payload[19] = chargingByte
        }
        return frameFromPayload(payload, type: 48, seq: 3, cmd: 3)
    }

    func testBatteryLevelEventExplicitChargingBitAndNeverInferredFromVoltage() {
        let notCharging = parseFrame(batteryLevelEventFrame(socTenths: 950, mv: 4250, chargingByte: 0x00))
        XCTAssertTrue(notCharging.ok)
        XCTAssertEqual(notCharging.crcOK, true)
        XCTAssertEqual(notCharging.parsed["battery_pct"]?.doubleValue, 95.0)
        XCTAssertEqual(notCharging.parsed["battery_mV"]?.intValue, 4250)
        XCTAssertEqual(notCharging.parsed["battery_charging"]?.intValue, 0)
        XCTAssertEqual(notCharging.isCharging, false)

        let charging = parseFrame(batteryLevelEventFrame(socTenths: 420, mv: 3820, chargingByte: 0x01))
        XCTAssertEqual(charging.isCharging, true)

        let upperBitOff = parseFrame(batteryLevelEventFrame(socTenths: 500, mv: 4200, chargingByte: 0x02))
        XCTAssertEqual(upperBitOff.isCharging, false)

        let upperBitOn = parseFrame(batteryLevelEventFrame(socTenths: 500, mv: 3800, chargingByte: 0x03))
        XCTAssertEqual(upperBitOn.isCharging, true)

        let shortFrame = parseFrame(batteryLevelEventFrame(socTenths: 990, mv: 4280, chargingByte: nil))
        XCTAssertNil(shortFrame.parsed["battery_charging"])
        XCTAssertNil(shortFrame.isCharging)

        let streams = extractHistoricalStreams([notCharging, charging, shortFrame], deviceClockRef: 0, wallClockRef: 0)
        XCTAssertEqual(streams.battery.count, 3)
        XCTAssertEqual(streams.battery[0].charging, false)
        XCTAssertEqual(streams.battery[1].charging, true)
        XCTAssertNil(streams.battery[2].charging)
    }

    func testExplicitChargingEvents7_8_21_22() {
        func makeEvent(_ code: UInt8) -> ParsedFrame {
            let ts: UInt32 = 1_765_400_123
            let payload: [UInt8] = [
                0x00,
                UInt8(ts & 0xFF),
                UInt8((ts >> 8) & 0xFF),
                UInt8((ts >> 16) & 0xFF),
                UInt8((ts >> 24) & 0xFF),
            ]
            return parseFrame(frameFromPayload(payload, type: 48, seq: 5, cmd: code))
        }

        XCTAssertEqual(makeEvent(7).isCharging, true)
        XCTAssertEqual(makeEvent(8).isCharging, false)
        XCTAssertEqual(makeEvent(21).isCharging, true)
        XCTAssertEqual(makeEvent(22).isCharging, false)
        XCTAssertNil(makeEvent(24).isCharging)
    }

    func testCorruptedCRC8CRC32TruncatedAndRealtimeZeroBpmRejected() {
        var payload = [UInt8](repeating: 0, count: 96 - 7)
        let unix: UInt32 = 1_765_380_000
        payload[11 - 7] = UInt8(unix & 0xFF)
        payload[12 - 7] = UInt8((unix >> 8) & 0xFF)
        payload[13 - 7] = UInt8((unix >> 16) & 0xFF)
        payload[14 - 7] = UInt8((unix >> 24) & 0xFF)
        payload[21 - 7] = 70
        let valid = frameFromPayload(payload, type: 47, seq: 24, cmd: 0)

        var badCRC8 = valid
        badCRC8[3] ^= 0xFF

        var badCRC32 = valid
        badCRC32[badCRC32.count - 1] ^= 0xFF

        let truncated = Array(valid.dropLast(2))

        for bad in [badCRC8, badCRC32, truncated] {
            let parsed = parseFrame(bad)
            XCTAssertFalse(parsed.ok)
            XCTAssertEqual(parsed.crcOK, false)
            XCTAssertTrue(parsed.parsed.isEmpty)
            let streams = extractHistoricalStreams([parsed], deviceClockRef: 0, wallClockRef: 0)
            XCTAssertTrue(streams.hr.isEmpty)
        }

        // Realtime 0 bpm ignored and rr_count capped strictly to packet body (never reads CRC-32)
        var rtInner: [UInt8] = [40, 2]
        let ts: UInt32 = 1000
        rtInner += [UInt8(ts & 0xFF), UInt8((ts >> 8) & 0xFF), UInt8((ts >> 16) & 0xFF), UInt8((ts >> 24) & 0xFF)]
        rtInner += [0x00, 0x00, 0, 5, 0x52, 0x03] // hr=0, rr_count=5 (only 1 RR present: 850)
        let rtLen = UInt16(rtInner.count + 4)
        let rtLenBytes: [UInt8] = [UInt8(rtLen & 0xFF), UInt8(rtLen >> 8)]
        let rtCrc = crc32(rtInner)
        let rtFrame = [frameStartByte] + rtLenBytes + [crc8(rtLenBytes)] + rtInner + [
            UInt8(rtCrc & 0xFF), UInt8((rtCrc >> 8) & 0xFF),
            UInt8((rtCrc >> 16) & 0xFF), UInt8((rtCrc >> 24) & 0xFF),
        ]
        let parsedRT = parseFrame(rtFrame)
        XCTAssertTrue(parsedRT.ok)
        XCTAssertEqual(parsedRT.parsed["rr_intervals"]?.intArrayValue, [850])
        let rtStreams = extractStreams([parsedRT], deviceClockRef: 1000, wallClockRef: 1_765_380_000)
        XCTAssertTrue(rtStreams.hr.isEmpty)
        XCTAssertEqual(rtStreams.rr.map(\.rrMs), [850])
    }
}
