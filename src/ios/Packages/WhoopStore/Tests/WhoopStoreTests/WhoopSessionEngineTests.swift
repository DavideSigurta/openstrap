import Foundation
import XCTest
import WhoopProtocol
@testable import WhoopStore

private final class MockBLETransport: BLECommandTransport {
    struct SentCommand: Equatable {
        let command: WhoopCommand
        let payload: [UInt8]
        let withResponse: Bool
    }

    var sent: [SentCommand] = []

    func send(_ command: WhoopCommand, payload: [UInt8], withResponse: Bool) {
        sent.append(SentCommand(command: command, payload: payload, withResponse: withResponse))
    }
}

final class WhoopSessionEngineTests: XCTestCase {
    private func buildFrame(type: UInt8, seq: UInt8 = 1, cmd: UInt8 = 0, payload: [UInt8]) -> [UInt8] {
        let inner: [UInt8] = [type, seq, cmd] + payload
        let length = UInt16(inner.count + 4)
        let lenBytes: [UInt8] = [UInt8(length & 0xFF), UInt8(length >> 8)]
        let c8 = crc8(lenBytes)
        let c32 = crc32(inner)
        let trailer: [UInt8] = [
            UInt8(c32 & 0xFF),
            UInt8((c32 >> 8) & 0xFF),
            UInt8((c32 >> 16) & 0xFF),
            UInt8((c32 >> 24) & 0xFF),
        ]
        return [0xAA] + lenBytes + [c8] + inner + trailer
    }

    private func getClockResponseFrame(epoch: UInt32) -> [UInt8] {
        // COMMAND_RESPONSE (type 36), cmd=11 (GET_CLOCK), pay[2..5] = u32 LE epoch
        let payload: [UInt8] = [
            0x00, 0x01,
            UInt8(epoch & 0xFF),
            UInt8((epoch >> 8) & 0xFF),
            UInt8((epoch >> 16) & 0xFF),
            UInt8((epoch >> 24) & 0xFF),
        ]
        return buildFrame(type: 36, cmd: 11, payload: payload)
    }

    private func eventFrame(eventCode: UInt8, ts: UInt32 = 1_765_400_000) -> [UInt8] {
        // EVENT (type 48): cmd byte carries event number in WHOOP framing
        let payload: [UInt8] = [
            0x00,
            UInt8(ts & 0xFF),
            UInt8((ts >> 8) & 0xFF),
            UInt8((ts >> 16) & 0xFF),
            UInt8((ts >> 24) & 0xFF),
        ]
        return buildFrame(type: 48, cmd: eventCode, payload: payload)
    }

    private func metadataFrame(
        metaType: UInt8,
        unix: UInt32 = 1_765_400_000,
        trim: UInt32 = 0,
        wrapCount: UInt32? = nil
    ) -> [UInt8] {
        // METADATA (type 49): cmd=metaType (1=HISTORY_START, 2=HISTORY_END, 3=HISTORY_COMPLETE)
        // data[0..9] padding/unix, data[10..13]=trim u32 LE, data[14..17]=next u32 LE
        var payload = [UInt8](repeating: 0, count: 18)
        payload[0] = UInt8(unix & 0xFF)
        payload[1] = UInt8((unix >> 8) & 0xFF)
        payload[2] = UInt8((unix >> 16) & 0xFF)
        payload[3] = UInt8((unix >> 24) & 0xFF)
        payload[10] = UInt8(trim & 0xFF)
        payload[11] = UInt8((trim >> 8) & 0xFF)
        payload[12] = UInt8((trim >> 16) & 0xFF)
        payload[13] = UInt8((trim >> 24) & 0xFF)
        if let wrapCount {
            payload[14] = UInt8(wrapCount & 0xFF)
            payload[15] = UInt8((wrapCount >> 8) & 0xFF)
            payload[16] = UInt8((wrapCount >> 16) & 0xFF)
            payload[17] = UInt8((wrapCount >> 24) & 0xFF)
        } else {
            payload[14] = 0xAA
            payload[15] = 0xBB
            payload[16] = 0xCC
            payload[17] = 0xDD
        }
        return buildFrame(type: 49, cmd: metaType, payload: payload)
    }

    func testHandshakeRunsOnceAndDisablesR10R11() throws {
        let store = try WhoopStore(inMemory: true)
        let transport = MockBLETransport()
        let engine = WhoopSessionEngine(
            deviceId: "DEMO-STRAP-01",
            store: store,
            transport: transport,
            nowProvider: { 1_765_400_000 }
        )

        engine.onBonded()
        let firstCount = transport.sent.count
        XCTAssertEqual(firstCount, 6)
        XCTAssertTrue(transport.sent.allSatisfy(\.withResponse))
        XCTAssertEqual(transport.sent[0].command, .exitHighFreqSync)
        XCTAssertEqual(transport.sent[1].command, .sendR10R11Realtime)
        XCTAssertEqual(transport.sent[1].payload, [0x00])
        XCTAssertEqual(transport.sent[2].command, .reportVersionInfo)
        XCTAssertTrue(transport.sent[2].withResponse)
        XCTAssertEqual(transport.sent[3].command, .getBatteryLevel)
        XCTAssertTrue(transport.sent[3].withResponse)
        XCTAssertEqual(transport.sent[4].command, .getClock)
        XCTAssertTrue(transport.sent[4].withResponse)
        XCTAssertEqual(transport.sent[5].command, .toggleRealtimeHR)

        // Second onBonded() call on same connection must be a no-op (prevents didWriteValueFor re-entry)
        engine.onBonded()
        XCTAssertEqual(transport.sent.count, firstCount)
    }

    func testIssue1DormantClockTriggersSetClockAndBlocksBackfillUntilVerified() throws {
        let store = try WhoopStore(inMemory: true)
        let transport = MockBLETransport()
        let now: TimeInterval = 1_765_400_000
        let engine = WhoopSessionEngine(
            deviceId: "DEMO-STRAP-01",
            store: store,
            transport: transport,
            nowProvider: { now },
            tzOffsetProvider: { 60 }
        )

        engine.onBonded()
        transport.sent.removeAll()

        // Backfill before clock validation must be deferred
        XCTAssertFalse(engine.requestBackfill())

        // Dormant RTC (clock == 0) triggers ONLY 9-byte SET_CLOCK and awaits cmd=10 response
        engine.handleControlFrame(getClockResponseFrame(epoch: 0))
        XCTAssertFalse(engine.snapshot.clockValidated)
        XCTAssertTrue(engine.isAwaitingSetClockResponse)
        XCTAssertEqual(transport.sent.map(\.command), [.getClock, .setClock])
        XCTAssertEqual(transport.sent[1].payload, WhoopCommand.setClockPayload(epochSec: UInt32(now)))
        XCTAssertEqual(transport.sent[1].payload.count, 9)
        XCTAssertTrue(transport.sent.allSatisfy(\.withResponse))

        // Deferring backfill while waiting for cmd=10 must NOT send a premature GET_CLOCK
        XCTAssertFalse(engine.requestBackfill())
        XCTAssertEqual(transport.sent.map(\.command), [.getClock, .setClock])

        // Receiving COMMAND_RESPONSE(cmd=10, status=0x01) triggers GET_CLOCK(11) re-verification
        let setClockAck = buildFrame(type: 36, seq: 2, cmd: 10, payload: [0x01])
        engine.handleControlFrame(setClockAck)
        XCTAssertFalse(engine.isAwaitingSetClockResponse)
        XCTAssertEqual(transport.sent.map(\.command), [.getClock, .setClock, .getClock])

        // Re-verified GET_CLOCK within drift threshold unlocks backfill
        transport.sent.removeAll()
        engine.handleControlFrame(getClockResponseFrame(epoch: UInt32(now - 2)))
        XCTAssertTrue(engine.snapshot.clockValidated)
        XCTAssertTrue(engine.requestBackfill())
        XCTAssertEqual(transport.sent.map(\.command), [.enterHighFreqSync, .sendHistoricalData])
        XCTAssertTrue(transport.sent[0].withResponse)
        XCTAssertTrue(transport.sent[1].withResponse)
    }

    func testIssues4And6DisconnectMidChunkDiscardsPartialAndSafeTrimCommitsBeforeAck() throws {
        let store = try WhoopStore(inMemory: true)
        let transport = MockBLETransport()
        let now: TimeInterval = 1_765_400_000
        let engine = WhoopSessionEngine(
            deviceId: "DEMO-STRAP-01",
            store: store,
            transport: transport,
            nowProvider: { now },
            tzOffsetProvider: { 60 }
        )

        // Session 1: start backfill, receive 2 frames, disconnect BEFORE HISTORY_END
        engine.onBonded()
        engine.handleControlFrame(getClockResponseFrame(epoch: UInt32(now)))
        XCTAssertTrue(engine.requestBackfill())
        transport.sent.removeAll()

        let startFrame = metadataFrame(metaType: 1)
        let dummyDataFrame = buildFrame(type: 47, seq: 24, cmd: 0, payload: [0x01, 0x02, 0x03, 0x04])
        engine.handleDataFragment(startFrame)
        engine.handleDataFragment(dummyDataFrame)
        engine.handleDataFragment(dummyDataFrame)

        // Sudden disconnect mid-chunk: nothing persisted, no ACK sent!
        engine.onDisconnected()
        XCTAssertEqual(try store.pendingRawBatchCount(), 0)
        XCTAssertEqual(engine.snapshot.lastTrim, 0)
        XCTAssertTrue(transport.sent.isEmpty)

        // Session 2: reconnect, complete chunk with HISTORY_END(trim=42)
        engine.onBonded()
        engine.handleControlFrame(getClockResponseFrame(epoch: UInt32(now)))
        XCTAssertTrue(engine.requestBackfill())
        transport.sent.removeAll()

        let endFrame = metadataFrame(metaType: 2, unix: UInt32(now), trim: 42)
        engine.handleDataFragment(startFrame)
        engine.handleDataFragment(dummyDataFrame)
        engine.handleDataFragment(endFrame)

        // Outbox persisted + cursor advanced + ACK sent with [0x01] + 8-byte endData
        XCTAssertEqual(try store.pendingRawBatchCount(), 1)
        XCTAssertEqual(try store.pendingRawBatches().first?.tzOffsetMin, 60)
        XCTAssertEqual(try store.cursor(for: "DEMO-STRAP-01")?.lastTrim, 42)
        XCTAssertEqual(transport.sent.count, 1)
        XCTAssertEqual(transport.sent[0].command, .historicalDataResult)
        XCTAssertTrue(transport.sent[0].withResponse)
        XCTAssertEqual(transport.sent[0].payload, [0x01] + Array(endFrame[17..<25]))

        // HISTORY_COMPLETE closes backfill
        engine.handleDataFragment(metadataFrame(metaType: 3))
        XCTAssertFalse(engine.snapshot.isBackfilling)
    }

    func testHRBroadcastCommandAndEvents24And25() throws {
        let store = try WhoopStore(inMemory: true)
        let transport = MockBLETransport()
        let engine = WhoopSessionEngine(
            deviceId: "DEMO-STRAP-01",
            store: store,
            transport: transport
        )

        engine.setHRBroadcast(true)
        XCTAssertEqual(transport.sent.last?.command, .toggleGenericHRProfile)
        XCTAssertEqual(transport.sent.last?.payload, [0x01])

        engine.handleControlFrame(eventFrame(eventCode: 24))
        XCTAssertEqual(engine.snapshot.hrBroadcastEnabled, true)

        engine.setHRBroadcast(false)
        XCTAssertEqual(transport.sent.last?.payload, [0x00])

        engine.handleControlFrame(eventFrame(eventCode: 25))
        XCTAssertEqual(engine.snapshot.hrBroadcastEnabled, false)
    }

    func testStandardHeartRateParser() {
        // flags=0x10 (8-bit HR, RR present), HR=72, RR=819 (800 ms)
        let bytes: [UInt8] = [0x10, 72, 0x33, 0x03]
        let parsed = StandardHeartRate.parse(bytes)
        XCTAssertEqual(parsed?.hr, 72)
        XCTAssertEqual(parsed?.rrMs, [800])
    }

    func testRealtimeDataDuringBackfillUpdatesHRWithoutEnteringRawOutboxAndClockCallbackFires() throws {
        let store = try WhoopStore(inMemory: true)
        let transport = MockBLETransport()
        let now: TimeInterval = 1_765_400_000
        let engine = WhoopSessionEngine(
            deviceId: "DEMO-STRAP-01",
            store: store,
            transport: transport,
            nowProvider: { now },
            tzOffsetProvider: { 60 }
        )

        var clockValidatedCount = 0
        engine.onClockValidated = {
            clockValidatedCount += 1
        }

        engine.onBonded()

        // Dormant clock (0) must NOT fire onClockValidated
        engine.handleControlFrame(getClockResponseFrame(epoch: 0))
        XCTAssertEqual(clockValidatedCount, 0)
        XCTAssertFalse(engine.snapshot.clockValidated)

        // Valid clock response MUST set clockValidated and fire onClockValidated
        engine.handleControlFrame(getClockResponseFrame(epoch: UInt32(now)))
        XCTAssertEqual(clockValidatedCount, 1)
        XCTAssertTrue(engine.snapshot.clockValidated)

        XCTAssertTrue(engine.requestBackfill())

        let startFrame = metadataFrame(metaType: 1)
        let historicalFrame = buildFrame(type: 47, seq: 10, cmd: 0, payload: [0x01, 0x02, 0x03, 0x04])
        // REALTIME_DATA (type 40): off 6..9 timestamp (cmd + payload[0..2]), off 10..11 subsec, off 12 heart_rate=68, off 13 rr_count=0
        let realtimeFrame = buildFrame(
            type: 40,
            seq: 11,
            cmd: 0x10,
            payload: [0x00, 0x00, 0x00, 0x00, 0x00, 68, 0x00]
        )
        let endFrame = metadataFrame(metaType: 2, unix: UInt32(now), trim: 77)

        engine.handleDataFragment(startFrame)
        engine.handleDataFragment(historicalFrame)
        engine.handleDataFragment(realtimeFrame)
        engine.handleDataFragment(endFrame)

        XCTAssertEqual(engine.snapshot.heartRate, 68)

        let batches = try store.pendingRawBatches()
        XCTAssertEqual(batches.count, 1)
        let decodedFrames = try batches[0].decodedFramesB64()
        XCTAssertEqual(decodedFrames.count, 1)
        XCTAssertEqual(decodedFrames[0], Data(historicalFrame).base64EncodedString())
    }

    private func batteryLevelEventFrame(
        seq: UInt8 = 3,
        ts: UInt32 = 1_765_400_000,
        socTenths: UInt16 = 780,
        mv: UInt16 = 4200,
        chargingByte: UInt8
    ) -> [UInt8] {
        var payload = [UInt8](repeating: 0, count: 21)
        payload[1] = UInt8(ts & 0xFF)
        payload[2] = UInt8((ts >> 8) & 0xFF)
        payload[3] = UInt8((ts >> 16) & 0xFF)
        payload[4] = UInt8((ts >> 24) & 0xFF)
        payload[10] = UInt8(socTenths & 0xFF)
        payload[11] = UInt8(socTenths >> 8)
        payload[14] = UInt8(mv & 0xFF)
        payload[15] = UInt8(mv >> 8)
        payload[19] = chargingByte
        return buildFrame(type: 48, seq: seq, cmd: 3, payload: payload)
    }

    private func getBatteryLevelResponseFrame(seq: UInt8 = 9, socTenths: UInt16 = 640) -> [UInt8] {
        // COMMAND_RESPONSE (type 36), cmd=26 (GET_BATTERY_LEVEL), pay[2..3] = u16 LE soc*10
        let payload: [UInt8] = [
            0x00, 0x01,
            UInt8(socTenths & 0xFF),
            UInt8(socTenths >> 8),
        ]
        return buildFrame(type: 36, seq: seq, cmd: 26, payload: payload)
    }

    func testBatteryEventsAndCmd26UpdateSnapshotWithoutEnqueuingControlFramesInRawOutbox() throws {
        let store = try WhoopStore(inMemory: true)
        let transport = MockBLETransport()
        let now: TimeInterval = 1_765_400_000
        let engine = WhoopSessionEngine(
            deviceId: "DEMO-STRAP-01",
            store: store,
            transport: transport,
            nowProvider: { now },
            tzOffsetProvider: { 60 }
        )

        engine.onBonded()
        engine.handleControlFrame(getClockResponseFrame(epoch: UInt32(now)))
        XCTAssertFalse(engine.snapshot.isCharging)

        // 1. EVENT(BATTERY_LEVEL = 3) with high mV (4250) and bit0 == 0 -> NOT charging, 0 rows in raw_outbox
        let batOff = batteryLevelEventFrame(seq: 1, ts: UInt32(now + 10), socTenths: 920, mv: 4250, chargingByte: 0x00)
        engine.handleControlFrame(batOff)
        XCTAssertEqual(engine.snapshot.batteryPercent, 92.0)
        XCTAssertEqual(engine.snapshot.batteryMillivolts, 4250)
        XCTAssertFalse(engine.snapshot.isCharging)
        XCTAssertEqual(try store.pendingRawBatchCount(), 0)
        XCTAssertEqual(try store.cursor(for: "DEMO-STRAP-01")?.lastTrim, 0)

        // 2. EVENT(BATTERY_LEVEL = 3) with bit0 == 1 -> charging = true, still 0 rows in raw_outbox
        let batOn = batteryLevelEventFrame(seq: 2, ts: UInt32(now + 20), socTenths: 930, mv: 4100, chargingByte: 0x01)
        engine.handleControlFrame(batOn)
        XCTAssertEqual(engine.snapshot.batteryPercent, 93.0)
        XCTAssertEqual(engine.snapshot.batteryMillivolts, 4100)
        XCTAssertTrue(engine.snapshot.isCharging)
        XCTAssertEqual(try store.pendingRawBatchCount(), 0)

        // 3. Explicit charging events 8 (CHARGING_OFF), 21 (BATTERY_PACK_CONNECTED), 22 (BATTERY_PACK_REMOVED), 7 (CHARGING_ON)
        engine.handleControlFrame(eventFrame(eventCode: 8, ts: UInt32(now + 30)))
        XCTAssertFalse(engine.snapshot.isCharging)
        engine.handleControlFrame(eventFrame(eventCode: 21, ts: UInt32(now + 40)))
        XCTAssertTrue(engine.snapshot.isCharging)
        engine.handleControlFrame(eventFrame(eventCode: 22, ts: UInt32(now + 50)))
        XCTAssertFalse(engine.snapshot.isCharging)
        engine.handleControlFrame(eventFrame(eventCode: 7, ts: UInt32(now + 60)))
        XCTAssertTrue(engine.snapshot.isCharging)
        XCTAssertEqual(try store.pendingRawBatchCount(), 0)

        // 4. GET_BATTERY_LEVEL (cmd 26) command response updates batteryPercent in memory and leaves 0 rows in raw_outbox
        engine.handleControlFrame(getBatteryLevelResponseFrame(seq: 9, socTenths: 955))
        XCTAssertEqual(engine.snapshot.batteryPercent, 95.5)
        XCTAssertTrue(engine.snapshot.isCharging)
        XCTAssertEqual(try store.pendingRawBatchCount(), 0)

        // Cursor lastTrim was never polluted by control/event frames
        XCTAssertEqual(try store.cursor(for: "DEMO-STRAP-01")?.lastTrim, 0)

        // 5. requestBatteryLevel sends cmd 26 when bonded
        transport.sent.removeAll()
        engine.requestBatteryLevel()
        XCTAssertEqual(transport.sent.map(\.command), [.getBatteryLevel])
        XCTAssertTrue(transport.sent.first?.withResponse == true)
    }

    func testRequestBackfillRetriesGetClockWithResponseWhenClockNotValidated() throws {
        let store = try WhoopStore(inMemory: true)
        let transport = MockBLETransport()
        let now: TimeInterval = 1_765_400_000
        let engine = WhoopSessionEngine(
            deviceId: "DEMO-STRAP-01",
            store: store,
            transport: transport,
            nowProvider: { now }
        )

        engine.onBonded()
        transport.sent.removeAll()
        XCTAssertFalse(engine.snapshot.clockValidated)

        // Calling requestBackfill before clock validation must retry GET_CLOCK withResponse=true
        XCTAssertFalse(engine.requestBackfill())
        XCTAssertEqual(transport.sent.count, 1)
        XCTAssertEqual(transport.sent[0].command, .getClock)
        XCTAssertTrue(transport.sent[0].withResponse)
        XCTAssertFalse(engine.snapshot.isBackfilling)

        // Once clock validates, requestBackfill starts historical transfer
        transport.sent.removeAll()
        engine.handleControlFrame(getClockResponseFrame(epoch: UInt32(now)))
        XCTAssertTrue(engine.snapshot.clockValidated)
        XCTAssertTrue(engine.requestBackfill())
        XCTAssertTrue(engine.snapshot.isBackfilling)
        XCTAssertEqual(transport.sent.map(\.command), [.enterHighFreqSync, .sendHistoricalData])
        XCTAssertTrue(transport.sent[0].withResponse)
        XCTAssertTrue(transport.sent[1].withResponse)
    }

    func testResetBackfillStateAfterTimeoutClearsStuckBackfillAndAllowsRetry() throws {
        let store = try WhoopStore(inMemory: true)
        let transport = MockBLETransport()
        let now: TimeInterval = 1_765_400_000
        let engine = WhoopSessionEngine(
            deviceId: "DEMO-STRAP-01",
            store: store,
            transport: transport,
            nowProvider: { now }
        )

        engine.onBonded()
        engine.handleControlFrame(getClockResponseFrame(epoch: UInt32(now)))
        XCTAssertTrue(engine.requestBackfill())
        XCTAssertTrue(engine.snapshot.isBackfilling)

        // Simulate partial chunk received before timeout stalls
        let startFrame = metadataFrame(metaType: 1)
        let dummyDataFrame = buildFrame(type: 47, seq: 24, cmd: 0, payload: [0x01, 0x02, 0x03, 0x04])
        engine.handleDataFragment(startFrame)
        engine.handleDataFragment(dummyDataFrame)

        // Duplicate requestBackfill is rejected while stuck
        XCTAssertFalse(engine.requestBackfill())

        // Timeout reset clears isBackfilling and discards uncommitted partial frames
        engine.resetBackfillStateAfterTimeout()
        XCTAssertFalse(engine.snapshot.isBackfilling)
        XCTAssertEqual(try store.pendingRawBatchCount(), 0)
        XCTAssertEqual(engine.snapshot.lastTrim, 0)

        // Next sync can cleanly start backfill again
        transport.sent.removeAll()
        XCTAssertTrue(engine.requestBackfill())
        XCTAssertTrue(engine.snapshot.isBackfilling)
        XCTAssertEqual(transport.sent.map(\.command), [.enterHighFreqSync, .sendHistoricalData])
        XCTAssertTrue(transport.sent[0].withResponse)
        XCTAssertTrue(transport.sent[1].withResponse)
    }

    func testRealtimeHRZeroIgnoredAndStreamResumedWithResponse() throws {
        let store = try WhoopStore(inMemory: true)
        let transport = MockBLETransport()
        let now: TimeInterval = 1_765_400_000
        let engine = WhoopSessionEngine(
            deviceId: "DEMO-STRAP-01",
            store: store,
            transport: transport,
            nowProvider: { now }
        )

        // 1. Handshake sends toggleRealtimeHR(true) withResponse=true
        engine.onBonded()
        XCTAssertEqual(transport.sent.last?.command, .toggleRealtimeHR)
        XCTAssertEqual(transport.sent.last?.payload, [0x01])
        XCTAssertTrue(transport.sent.last?.withResponse == true)

        // 2. Standard 0x2A37 hr=0 must never set or overwrite snapshot.heartRate
        engine.handleStandardHR([0x00, 0x00])
        XCTAssertNil(engine.snapshot.heartRate)

        engine.handleStandardHR([0x00, 72])
        XCTAssertEqual(engine.snapshot.heartRate, 72)

        engine.handleStandardHR([0x00, 0x00])
        XCTAssertEqual(engine.snapshot.heartRate, 72)

        // 3. REALTIME_DATA (type 40, heart_rate at frame offset 12 -> payload[5])
        var rtPayload = [UInt8](repeating: 0, count: 16)
        rtPayload[5] = 68
        engine.handleDataFragment(buildFrame(type: 40, seq: 10, cmd: 0, payload: rtPayload))
        XCTAssertEqual(engine.snapshot.heartRate, 68)

        rtPayload[5] = 0
        engine.handleDataFragment(buildFrame(type: 40, seq: 11, cmd: 0, payload: rtPayload))
        XCTAssertNil(engine.snapshot.heartRate)

        // 4. ensureRealtimeHRStream() sends cmd 3 withResponse=true when bonded and not backfilling
        transport.sent.removeAll()
        engine.ensureRealtimeHRStream()
        XCTAssertEqual(transport.sent.map(\.command), [.toggleRealtimeHR])
        XCTAssertTrue(transport.sent.first?.withResponse == true)

        // 5. Skipped while backfilling
        engine.handleControlFrame(getClockResponseFrame(epoch: UInt32(now)))
        XCTAssertTrue(engine.requestBackfill())
        transport.sent.removeAll()
        engine.ensureRealtimeHRStream()
        XCTAssertTrue(transport.sent.isEmpty)

        // 6. Disconnect clears stale HR
        engine.handleStandardHR([0x00, 75])
        XCTAssertEqual(engine.snapshot.heartRate, 75)
        engine.onDisconnected()
        XCTAssertNil(engine.snapshot.heartRate)
    }

    private func historicalBiometricFrame(unix: UInt32, hr: UInt8 = 64) -> [UInt8] {
        // HISTORICAL_DATA (type 47, version 24 in seq byte):
        // frame[0..3]=SOF/len/crc8, frame[4]=47, frame[5]=24, frame[6]=0 (cmd),
        // frame[7..10]=subheader (payload[0..3]), frame[11..14]=unix u32 LE (payload[4..7]),
        // frame[21]=heart_rate (payload[14]).
        var payload = [UInt8](repeating: 0, count: 24)
        payload[4] = UInt8(unix & 0xFF)
        payload[5] = UInt8((unix >> 8) & 0xFF)
        payload[6] = UInt8((unix >> 16) & 0xFF)
        payload[7] = UInt8((unix >> 24) & 0xFF)
        payload[14] = hr
        return buildFrame(type: 47, seq: 24, cmd: 0, payload: payload)
    }

    func testValidEmptyBurstAcksCmd23AndAdvancesCursorWithZeroOutboxRowsWhileUnopenedOrStaleEndWithholdsAck() throws {
        let store = try WhoopStore(inMemory: true)
        let transport = MockBLETransport()
        let now: TimeInterval = 1_765_400_000
        let engine = WhoopSessionEngine(
            deviceId: "DEMO-STRAP-01",
            store: store,
            transport: transport,
            nowProvider: { now },
            tzOffsetProvider: { 60 }
        )

        engine.onBonded()
        engine.handleControlFrame(getClockResponseFrame(epoch: UInt32(now)))

        let startFrame = metadataFrame(metaType: 1)
        let dataFrame = historicalBiometricFrame(unix: UInt32(now - 60))

        // 0. Unopened HISTORY_END right after requestBackfill() (missing HISTORY_START) must NEVER ACK
        XCTAssertTrue(engine.requestBackfill())
        transport.sent.removeAll()
        engine.handleDataFragment(metadataFrame(metaType: 2, unix: UInt32(now), trim: 99))
        XCTAssertEqual(engine.snapshot.lastTrim, 0)
        XCTAssertEqual(try store.cursor(for: "DEMO-STRAP-01")?.lastTrim, 0)
        XCTAssertEqual(try store.pendingRawBatchCount(), 0)
        XCTAssertFalse(transport.sent.contains(where: { $0.command == .historicalDataResult }))

        // 1. Valid intact empty burst (HISTORY_START -> HISTORY_END with 0 type-47 frames and valid CRC):
        // MUST advance lastTrim cursor, MUST send cmd 23 ACK, and MUST insert 0 rows into raw_outbox!
        let emptyEnd = metadataFrame(metaType: 2, unix: UInt32(now), trim: 100)
        engine.handleDataFragment(startFrame)
        engine.handleDataFragment(emptyEnd)
        XCTAssertEqual(engine.snapshot.lastTrim, 100)
        XCTAssertEqual(try store.cursor(for: "DEMO-STRAP-01")?.lastTrim, 100)
        XCTAssertEqual(try store.pendingRawBatchCount(), 0)
        XCTAssertEqual(transport.sent.count, 1)
        XCTAssertEqual(transport.sent[0].command, .historicalDataResult)
        XCTAssertTrue(transport.sent[0].withResponse)
        XCTAssertEqual(transport.sent[0].payload, [0x01] + Array(emptyEnd[17..<25]))

        // Duplicate HISTORY_END without a new HISTORY_START must NOT re-ACK
        transport.sent.removeAll()
        engine.handleDataFragment(metadataFrame(metaType: 2, unix: UInt32(now), trim: 101))
        XCTAssertEqual(engine.snapshot.lastTrim, 100)
        XCTAssertTrue(transport.sent.isEmpty)

        // Strap sends HISTORY_COMPLETE -> sends cmd 97 and records completedCleanly with 0 hist frames
        engine.handleDataFragment(metadataFrame(metaType: 3))
        XCTAssertFalse(engine.snapshot.isBackfilling)
        XCTAssertEqual(engine.lastWindowStats.completedCleanly, true)
        XCTAssertEqual(engine.lastWindowStats.histFrameCount, 0)
        XCTAssertEqual(transport.sent, [.init(command: .exitHighFreqSync, payload: [0x00], withResponse: true)])

        // 2. HISTORY_END arriving after resetBackfillStateAfterTimeout() must NOT advance lastTrim or ACK
        XCTAssertTrue(engine.requestBackfill())
        engine.handleDataFragment(startFrame)
        engine.handleDataFragment(dataFrame)
        transport.sent.removeAll()
        engine.resetBackfillStateAfterTimeout()
        XCTAssertEqual(transport.sent, [
            .init(command: .abortHistoricalTransmits, payload: [0x00], withResponse: true),
            .init(command: .exitHighFreqSync, payload: [0x00], withResponse: true),
        ])
        transport.sent.removeAll()

        engine.handleDataFragment(metadataFrame(metaType: 2, unix: UInt32(now), trim: 200))
        XCTAssertEqual(engine.snapshot.lastTrim, 100)
        XCTAssertEqual(try store.cursor(for: "DEMO-STRAP-01")?.lastTrim, 100)
        XCTAssertEqual(try store.pendingRawBatchCount(), 0)
        XCTAssertTrue(transport.sent.isEmpty)
        XCTAssertFalse(engine.lastWindowStats.completedCleanly)

        // 3. HISTORY_END arriving after abortBackfillForBackgroundExpiration() must NOT advance lastTrim or ACK
        XCTAssertTrue(engine.requestBackfill())
        engine.handleDataFragment(startFrame)
        engine.handleDataFragment(dataFrame)
        transport.sent.removeAll()
        engine.abortBackfillForBackgroundExpiration()
        XCTAssertEqual(transport.sent, [
            .init(command: .abortHistoricalTransmits, payload: [0x00], withResponse: true),
            .init(command: .exitHighFreqSync, payload: [0x00], withResponse: true),
        ])
        transport.sent.removeAll()

        engine.handleDataFragment(metadataFrame(metaType: 2, unix: UInt32(now), trim: 300))
        XCTAssertEqual(engine.snapshot.lastTrim, 100)
        XCTAssertEqual(try store.cursor(for: "DEMO-STRAP-01")?.lastTrim, 100)
        XCTAssertEqual(try store.pendingRawBatchCount(), 0)
        XCTAssertTrue(transport.sent.isEmpty)
    }

    func testHighFreqSyncEnter96AndGuaranteedExit97AcrossAllExitPaths() throws {
        let store = try WhoopStore(inMemory: true)
        let transport = MockBLETransport()
        let now: TimeInterval = 1_765_400_000
        let engine = WhoopSessionEngine(
            deviceId: "DEMO-STRAP-01",
            store: store,
            transport: transport,
            nowProvider: { now }
        )

        engine.onBonded()
        engine.handleControlFrame(getClockResponseFrame(epoch: UInt32(now)))
        transport.sent.removeAll()

        // Path A: requestBackfill -> cmd 96 (withResponse) + cmd 22 (withResponse), then HISTORY_COMPLETE -> cmd 97 (withResponse)
        XCTAssertTrue(engine.requestBackfill())
        XCTAssertEqual(transport.sent.count, 2)
        XCTAssertEqual(transport.sent[0], .init(command: .enterHighFreqSync, payload: [0x00], withResponse: true))
        XCTAssertEqual(transport.sent[1], .init(command: .sendHistoricalData, payload: [0x00], withResponse: true))

        transport.sent.removeAll()
        engine.handleDataFragment(metadataFrame(metaType: 3))
        XCTAssertFalse(engine.snapshot.isBackfilling)
        XCTAssertEqual(transport.sent, [.init(command: .exitHighFreqSync, payload: [0x00], withResponse: true)])

        // Path B: resetBackfillStateAfterTimeout() -> cmd 20 then cmd 97 (both withResponse)
        transport.sent.removeAll()
        XCTAssertTrue(engine.requestBackfill())
        transport.sent.removeAll()
        engine.resetBackfillStateAfterTimeout()
        XCTAssertFalse(engine.snapshot.isBackfilling)
        XCTAssertEqual(transport.sent, [
            .init(command: .abortHistoricalTransmits, payload: [0x00], withResponse: true),
            .init(command: .exitHighFreqSync, payload: [0x00], withResponse: true),
        ])

        // Path C: abortBackfillForBackgroundExpiration() -> cmd 20 then cmd 97 (both withResponse), discards frames without cmd 23 ACK
        transport.sent.removeAll()
        XCTAssertTrue(engine.requestBackfill())
        engine.handleDataFragment(metadataFrame(metaType: 1))
        engine.handleDataFragment(buildFrame(type: 47, seq: 5, cmd: 0, payload: [0xAA, 0xBB, 0xCC, 0xDD]))
        transport.sent.removeAll()
        engine.abortBackfillForBackgroundExpiration()
        XCTAssertFalse(engine.snapshot.isBackfilling)
        XCTAssertEqual(transport.sent, [
            .init(command: .abortHistoricalTransmits, payload: [0x00], withResponse: true),
            .init(command: .exitHighFreqSync, payload: [0x00], withResponse: true),
        ])
        XCTAssertEqual(try store.pendingRawBatchCount(), 0)
        XCTAssertEqual(engine.snapshot.lastTrim, 0)
    }

    func testCorruptedBurstPoisonsOpenChunkWithholdsCmd23AckAndCleanNextBurstRecovers() throws {
        let store = try WhoopStore(inMemory: true)
        let transport = MockBLETransport()
        let now: TimeInterval = 1_765_400_000
        let engine = WhoopSessionEngine(
            deviceId: "DEMO-STRAP-01",
            store: store,
            transport: transport,
            nowProvider: { now },
            tzOffsetProvider: { 60 }
        )

        var activityCount = 0
        engine.onBackfillActivity = {
            activityCount += 1
        }

        engine.onBonded()
        engine.handleControlFrame(getClockResponseFrame(epoch: UInt32(now)))
        XCTAssertTrue(engine.requestBackfill())
        transport.sent.removeAll()

        let startFrame = metadataFrame(metaType: 1)
        let validFrame1 = historicalBiometricFrame(unix: UInt32(now - 180), hr: 61)
        var corruptedFrame = historicalBiometricFrame(unix: UInt32(now - 120), hr: 62)
        corruptedFrame[11] ^= 0xFF // corrupt payload byte -> invalid CRC32
        let validFrame2 = historicalBiometricFrame(unix: UInt32(now - 60), hr: 65)
        let endFrameCorruptedBurst = metadataFrame(metaType: 2, unix: UInt32(now - 60), trim: 512)

        // Burst 1 has a CRC error mid-burst -> MUST poison burst, withhold cmd 23 ACK, and NOT persist partial data!
        engine.handleDataFragment(startFrame)             // activity #1 (HISTORY_START)
        engine.handleDataFragment(validFrame1)            // activity #2 (valid HISTORICAL_DATA before corruption)
        engine.handleDataFragment(corruptedFrame)         // CRC fails -> chunkCorrupted = true!
        engine.handleDataFragment(validFrame2)            // ignored because chunkCorrupted == true
        engine.handleDataFragment(endFrameCorruptedBurst) // withheld! No cmd 23, no trim advance, 0 outbox rows

        XCTAssertEqual(activityCount, 2)
        XCTAssertEqual(engine.snapshot.lastTrim, 0)
        XCTAssertEqual(try store.cursor(for: "DEMO-STRAP-01")?.lastTrim, 0)
        XCTAssertEqual(try store.pendingRawBatchCount(), 0)
        XCTAssertTrue(transport.sent.isEmpty)

        // Watchdog timeout reset sends cmd 97 (EXIT_HIGH_FREQ_SYNC) and clears state
        engine.resetBackfillStateAfterTimeout()
        XCTAssertEqual(transport.sent, [
            .init(command: .abortHistoricalTransmits, payload: [0x00], withResponse: true),
            .init(command: .exitHighFreqSync, payload: [0x00], withResponse: true),
        ])
        XCTAssertFalse(engine.snapshot.isBackfilling)

        // Burst 2: clean retry commits both frames, extracts maxSampleTs, advances cursor, and sends cmd 23 ACK
        transport.sent.removeAll()
        XCTAssertTrue(engine.requestBackfill())
        transport.sent.removeAll()

        let endFrameClean = metadataFrame(metaType: 2, unix: UInt32(now - 60), trim: 512)
        engine.handleDataFragment(startFrame)
        engine.handleDataFragment(validFrame1)
        engine.handleDataFragment(validFrame2)
        engine.handleDataFragment(endFrameClean)
        engine.handleDataFragment(metadataFrame(metaType: 3))

        XCTAssertEqual(engine.snapshot.lastTrim, 512)
        XCTAssertEqual(try store.cursor(for: "DEMO-STRAP-01")?.lastTrim, 512)
        XCTAssertEqual(transport.sent.map(\.command), [.historicalDataResult, .exitHighFreqSync])
        XCTAssertEqual(engine.lastWindowStats.completedCleanly, true)
        XCTAssertEqual(engine.lastWindowStats.histFrameCount, 2)
        XCTAssertEqual(engine.lastWindowStats.minSampleTs, UInt32(now - 180))
        XCTAssertEqual(engine.lastWindowStats.maxSampleTs, UInt32(now - 60))
        XCTAssertEqual(engine.latestDownloadedSampleTs, UInt32(now - 60))

        let batches = try store.pendingRawBatches()
        XCTAssertEqual(batches.count, 1)
        XCTAssertTrue(batches[0].batchId.hasPrefix("hist-"))
        let decodedFrames = try batches[0].decodedFramesB64()
        XCTAssertEqual(decodedFrames, [
            Data(validFrame1).base64EncodedString(),
            Data(validFrame2).base64EncodedString(),
        ])
    }

    func testPauseRealtimeHRStreamSendsCmd3OffWithResponse() throws {
        let store = try WhoopStore(inMemory: true)
        let transport = MockBLETransport()
        let engine = WhoopSessionEngine(
            deviceId: "DEMO-STRAP-01",
            store: store,
            transport: transport
        )

        // Ignored before bonding
        engine.pauseRealtimeHRStream()
        XCTAssertTrue(transport.sent.isEmpty)

        // Sends cmd 3 ([0x00], withResponse: true) when bonded
        engine.onBonded()
        transport.sent.removeAll()
        engine.pauseRealtimeHRStream()
        XCTAssertEqual(transport.sent, [
            .init(command: .toggleRealtimeHR, payload: [0x00], withResponse: true),
        ])
    }

    func testMultiChunkWindowCommitsConsecutiveChunksWithoutRepeatedHistoryStart() throws {
        let store = try WhoopStore(inMemory: true)
        let transport = MockBLETransport()
        let now: TimeInterval = 1_765_400_000
        let engine = WhoopSessionEngine(
            deviceId: "DEMO-STRAP-01",
            store: store,
            transport: transport,
            nowProvider: { now }
        )

        engine.onBonded()
        engine.handleControlFrame(getClockResponseFrame(epoch: UInt32(now)))
        XCTAssertTrue(engine.requestBackfill())
        transport.sent.removeAll()

        // Chunk 1 starts with HISTORY_START; Chunk 2 streams immediately after cmd 23 ACK without a second HISTORY_START
        engine.handleDataFragment(metadataFrame(metaType: 1))
        engine.handleDataFragment(historicalBiometricFrame(unix: UInt32(now - 120), hr: 60))
        engine.handleDataFragment(metadataFrame(metaType: 2, unix: UInt32(now - 120), trim: 1001))

        engine.handleDataFragment(historicalBiometricFrame(unix: UInt32(now - 60), hr: 64))
        engine.handleDataFragment(metadataFrame(metaType: 2, unix: UInt32(now - 60), trim: 1002))

        // Duplicate trailing HISTORY_END with 0 frames and no new HISTORY_START must still be ignored
        engine.handleDataFragment(metadataFrame(metaType: 2, unix: UInt32(now - 60), trim: 1003))
        engine.handleDataFragment(metadataFrame(metaType: 3))

        XCTAssertEqual(engine.snapshot.lastTrim, 1002)
        XCTAssertEqual(try store.pendingRawBatchCount(), 2)
        XCTAssertEqual(transport.sent.map(\.command), [
            .historicalDataResult,
            .historicalDataResult,
            .exitHighFreqSync,
        ])
        XCTAssertEqual(engine.lastWindowStats.chunksCommitted, 2)
        XCTAssertEqual(engine.lastWindowStats.histFrameCount, 2)
        XCTAssertEqual(engine.lastWindowStats.maxSampleTs, UInt32(now - 60))
    }

    // MARK: - Wrap-around batchId, cmd 20 recovery & COMMAND_RESPONSE

    func testHistoricalBatchIdIsContentAddressedAndWrapAroundSafe() throws {
        let store = try WhoopStore(inMemory: true)
        let transport = MockBLETransport()
        let now: TimeInterval = 1_765_400_000
        let engine = WhoopSessionEngine(
            deviceId: "DEMO-STRAP-01",
            store: store,
            transport: transport,
            nowProvider: { now },
            tzOffsetProvider: { 60 }
        )

        engine.onBonded()
        engine.handleControlFrame(getClockResponseFrame(epoch: UInt32(now)))
        XCTAssertTrue(engine.requestBackfill())
        transport.sent.removeAll()

        let frame = historicalBiometricFrame(unix: UInt32(now - 60), hr: 62)

        // Same trim_page=500, wrap_count=0
        engine.handleDataFragment(metadataFrame(metaType: 1))
        engine.handleDataFragment(frame)
        engine.handleDataFragment(metadataFrame(metaType: 2, unix: UInt32(now), trim: 500, wrapCount: 0))
        XCTAssertEqual(engine.snapshot.lastWrapCount, 0)
        XCTAssertEqual(try store.pendingRawBatchCount(), 1)
        let firstBatch = try XCTUnwrap(try store.pendingRawBatches().first)
        let firstId = firstBatch.batchId
        XCTAssertTrue(firstId.hasPrefix("hist-DEMO-STRAP-01-"))
        // hist-<deviceId>-<16 hex endData>-<8 hex sha256>
        let suffix = firstId.dropFirst("hist-DEMO-STRAP-01-".count)
        let parts = suffix.split(separator: "-")
        XCTAssertEqual(parts.count, 2)
        XCTAssertEqual(parts[0].count, 16)
        XCTAssertEqual(parts[1].count, 8)
        XCTAssertTrue(parts[0].allSatisfy { $0.isHexDigit && !$0.isUppercase })
        XCTAssertTrue(parts[1].allSatisfy { $0.isHexDigit && !$0.isUppercase })

        // Same trim_page=500, wrap_count=1 -> distinct batchId, both persisted
        engine.handleDataFragment(metadataFrame(metaType: 1))
        engine.handleDataFragment(frame)
        engine.handleDataFragment(metadataFrame(metaType: 2, unix: UInt32(now), trim: 500, wrapCount: 1))
        XCTAssertEqual(engine.snapshot.lastWrapCount, 1)
        XCTAssertEqual(try store.pendingRawBatchCount(), 2)
        let ids = try store.pendingRawBatches().map(\.batchId)
        XCTAssertEqual(Set(ids).count, 2)
        XCTAssertTrue(ids.contains(firstId))

        // Exact retransmission (same endData + same frames) produces identical batchId and is idempotent
        engine.handleDataFragment(metadataFrame(metaType: 1))
        engine.handleDataFragment(frame)
        engine.handleDataFragment(metadataFrame(metaType: 2, unix: UInt32(now), trim: 500, wrapCount: 1))
        XCTAssertEqual(try store.pendingRawBatchCount(), 2)
        XCTAssertTrue(transport.sent.contains(where: { $0.command == .historicalDataResult }))

        // Direct helper determinism
        let endA: [UInt8] = [0xF4, 0x01, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00]
        let endB: [UInt8] = [0xF4, 0x01, 0x00, 0x00, 0x01, 0x00, 0x00, 0x00]
        let idA1 = WhoopSessionEngine.makeHistoricalBatchId(deviceId: "DEV", endData: endA, frames: [frame])
        let idA2 = WhoopSessionEngine.makeHistoricalBatchId(deviceId: "DEV", endData: endA, frames: [frame])
        let idB = WhoopSessionEngine.makeHistoricalBatchId(deviceId: "DEV", endData: endB, frames: [frame])
        XCTAssertEqual(idA1, idA2)
        XCTAssertNotEqual(idA1, idB)
        XCTAssertTrue(idA1.contains("f401000000000000"))
        XCTAssertTrue(idB.contains("f401000001000000"))
    }

    func testSendAbortHistoricalTransmitsSendsCmd20WithResponseAndPreservesLastTrim() throws {
        let store = try WhoopStore(inMemory: true)
        let transport = MockBLETransport()
        let now: TimeInterval = 1_765_400_000
        let engine = WhoopSessionEngine(
            deviceId: "DEMO-STRAP-01",
            store: store,
            transport: transport,
            nowProvider: { now },
            tzOffsetProvider: { 60 }
        )

        engine.onBonded()
        engine.handleControlFrame(getClockResponseFrame(epoch: UInt32(now)))
        XCTAssertTrue(engine.requestBackfill())
        engine.handleDataFragment(metadataFrame(metaType: 1))
        engine.handleDataFragment(historicalBiometricFrame(unix: UInt32(now - 60), hr: 64))
        engine.handleDataFragment(metadataFrame(metaType: 2, unix: UInt32(now), trim: 77, wrapCount: 0))
        XCTAssertEqual(engine.snapshot.lastTrim, 77)
        transport.sent.removeAll()

        engine.sendAbortHistoricalTransmits()
        XCTAssertEqual(transport.sent, [
            .init(command: .abortHistoricalTransmits, payload: [0x00], withResponse: true),
        ])
        XCTAssertEqual(engine.snapshot.lastTrim, 77)
        XCTAssertEqual(try store.cursor(for: "DEMO-STRAP-01")?.lastTrim, 77)
        XCTAssertEqual(try store.pendingRawBatchCount(), 1)
    }

    func testOnCommandResponseCallbackNotifiesCmd22AndLogsSyntheticResponse() throws {
        let store = try WhoopStore(inMemory: true)
        let transport = MockBLETransport()
        var logs: [String] = []
        let engine = WhoopSessionEngine(
            deviceId: "DEMO-STRAP-01",
            store: store,
            transport: transport,
            onLog: { logs.append($0) }
        )

        var received: [(Int, [UInt8])] = []
        engine.onCommandResponse = { cmd, raw in
            received.append((cmd, raw))
        }

        let responseFrame = buildFrame(type: 36, seq: 2, cmd: 22, payload: [0x00, 0x00])
        engine.handleControlFrame(responseFrame)

        XCTAssertEqual(received.count, 1)
        XCTAssertEqual(received.first?.0, 22)
        XCTAssertEqual(received.first?.1, responseFrame)
        XCTAssertTrue(logs.contains("CMD_RESP(cmd=22, len=\(responseFrame.count))"))
    }

    func testBadCRC8ControlFrameAndShort25ByteHistoryEndAreRejected() throws {
        let store = try WhoopStore(inMemory: true)
        let transport = MockBLETransport()
        let now: TimeInterval = 1_765_400_500
        let engine = WhoopSessionEngine(
            deviceId: "DEMO-STRAP-01",
            store: store,
            transport: transport,
            nowProvider: { now }
        )

        var received: [Int] = []
        engine.onCommandResponse = { cmd, _ in received.append(cmd) }

        var badCtrl = buildFrame(type: 36, seq: 2, cmd: 22, payload: [0x00, 0x00])
        badCtrl[3] ^= 0xFF // corrupt header CRC-8
        engine.handleControlFrame(badCtrl)
        XCTAssertTrue(received.isEmpty, "Control frame with bad CRC-8 must be rejected")

        // Short 25-byte HISTORY_END (14-byte payload, missing 4-byte wrapCount before CRC-32) must withhold ACK
        engine.onBonded()
        engine.handleControlFrame(getClockResponseFrame(epoch: UInt32(now)))
        XCTAssertTrue(engine.requestBackfill())
        transport.sent.removeAll()

        engine.handleDataFragment(metadataFrame(metaType: 1, unix: UInt32(now)))
        engine.handleDataFragment(historicalBiometricFrame(unix: UInt32(now - 60)))

        var shortPayload = [UInt8](repeating: 0, count: 14) // 7 hdr + 14 pay + 4 crc32 = 25 bytes (< 29)
        let unix = UInt32(now)
        let trim: UInt32 = 88
        shortPayload[0] = UInt8(unix & 0xFF)
        shortPayload[1] = UInt8((unix >> 8) & 0xFF)
        shortPayload[2] = UInt8((unix >> 16) & 0xFF)
        shortPayload[3] = UInt8((unix >> 24) & 0xFF)
        shortPayload[10] = UInt8(trim & 0xFF)
        shortPayload[11] = UInt8((trim >> 8) & 0xFF)
        shortPayload[12] = UInt8((trim >> 16) & 0xFF)
        shortPayload[13] = UInt8((trim >> 24) & 0xFF)
        let shortEnd = buildFrame(type: 49, seq: 1, cmd: 2, payload: shortPayload)
        XCTAssertEqual(shortEnd.count, 25)

        engine.handleDataFragment(shortEnd)
        XCTAssertEqual(engine.snapshot.lastTrim, 0)
        XCTAssertEqual(try store.pendingRawBatchCount(), 0)
        XCTAssertTrue(transport.sent.isEmpty)
    }

    func testSetClockDeferredCoordinatorHookAndFallbackRequestClockValidation() throws {
        let store = try WhoopStore(inMemory: true)
        let transport = MockBLETransport()
        let now: TimeInterval = 1_765_400_000
        let engine = WhoopSessionEngine(
            deviceId: "DEMO-STRAP-01",
            store: store,
            transport: transport,
            nowProvider: { now }
        )

        var setClockSentCount = 0
        var setClockAckCount = 0
        engine.onSetClockSent = { setClockSentCount += 1 }
        engine.onSetClockAcknowledged = { setClockAckCount += 1 }

        engine.onBonded()
        transport.sent.removeAll()

        // 11s soft drift triggers SET_CLOCK(10) only (not GET_CLOCK)
        engine.handleControlFrame(getClockResponseFrame(epoch: UInt32(now - 11)))
        XCTAssertEqual(setClockSentCount, 1)
        XCTAssertEqual(setClockAckCount, 0)
        XCTAssertTrue(engine.isAwaitingSetClockResponse)
        XCTAssertEqual(transport.sent.map(\.command), [.setClock])

        // cmd=10 response notifies coordinator hook so coordinator can apply 250ms settle before GET_CLOCK(11)
        engine.handleControlFrame(buildFrame(type: 36, seq: 3, cmd: 10, payload: [0x01]))
        XCTAssertEqual(setClockAckCount, 1)
        XCTAssertFalse(engine.isAwaitingSetClockResponse)
        XCTAssertEqual(transport.sent.map(\.command), [.setClock])

        // Coordinator requests GET_CLOCK(11) after settle delay -> drift now 0s -> validated
        engine.requestClockValidation()
        XCTAssertEqual(transport.sent.map(\.command), [.setClock, .getClock])
        engine.handleControlFrame(getClockResponseFrame(epoch: UInt32(now)))
        XCTAssertTrue(engine.snapshot.clockValidated)
        XCTAssertTrue(engine.requestBackfill())
    }

    func testSeparatedSoftAndHardClockDriftThresholds() throws {
        let now: TimeInterval = 1_765_400_000

        // 1. Valid epoch with 15s residual drift after SET_CLOCK (<= 300s): logs warning & unlocks backfill
        do {
            let store = try WhoopStore(inMemory: true)
            let transport = MockBLETransport()
            var residualEvents: [(Int64, Int64, Int64)] = []
            let engine = WhoopSessionEngine(
                deviceId: "DEMO-STRAP-01",
                store: store,
                transport: transport,
                nowProvider: { now }
            )
            engine.onClockResidualDrift = { dev, wall, drift in
                residualEvents.append((dev, wall, drift))
            }

            engine.onBonded()
            transport.sent.removeAll()

            // First reading: 12s drift (> 10s soft threshold) -> sends SET_CLOCK(10)
            engine.handleControlFrame(getClockResponseFrame(epoch: UInt32(now - 12)))
            XCTAssertFalse(engine.snapshot.clockValidated)
            XCTAssertEqual(transport.sent.map(\.command), [.setClock])

            // cmd=10 ACK triggers GET_CLOCK(11)
            engine.handleControlFrame(buildFrame(type: 36, seq: 4, cmd: 10, payload: [0x01]))
            XCTAssertEqual(transport.sent.map(\.command), [.setClock, .getClock])

            // Second reading still has 15s residual drift (valid epoch, <= 300s) -> warning + backfill unlocked
            engine.handleControlFrame(getClockResponseFrame(epoch: UInt32(now - 15)))
            XCTAssertTrue(engine.snapshot.clockValidated)
            XCTAssertEqual(residualEvents.count, 1)
            XCTAssertEqual(residualEvents.first?.2, 15)
            XCTAssertTrue(engine.requestBackfill())
        }

        // 2. Hard block: valid epoch with drift > 300s after SET_CLOCK stays blocked
        do {
            let store = try WhoopStore(inMemory: true)
            let transport = MockBLETransport()
            let engine = WhoopSessionEngine(
                deviceId: "DEMO-STRAP-01",
                store: store,
                transport: transport,
                nowProvider: { now }
            )
            engine.onBonded()
            transport.sent.removeAll()

            engine.handleControlFrame(getClockResponseFrame(epoch: UInt32(now - 400)))
            engine.handleControlFrame(buildFrame(type: 36, seq: 4, cmd: 10, payload: [0x01]))
            engine.handleControlFrame(getClockResponseFrame(epoch: UInt32(now - 350)))
            XCTAssertFalse(engine.snapshot.clockValidated)
            XCTAssertFalse(engine.requestBackfill())
        }

        // 3. Hard block: corrupted/reset epoch outside 2020–2100 (e.g. 1971) after SET_CLOCK stays blocked
        do {
            let store = try WhoopStore(inMemory: true)
            let transport = MockBLETransport()
            let engine = WhoopSessionEngine(
                deviceId: "DEMO-STRAP-01",
                store: store,
                transport: transport,
                nowProvider: { now }
            )
            engine.onBonded()
            transport.sent.removeAll()

            engine.handleControlFrame(getClockResponseFrame(epoch: 31_536_000)) // 1971-01-01
            engine.handleControlFrame(buildFrame(type: 36, seq: 4, cmd: 10, payload: [0x01]))
            engine.handleControlFrame(getClockResponseFrame(epoch: 31_536_005)) // still 1971
            XCTAssertFalse(engine.snapshot.clockValidated)
            XCTAssertFalse(engine.requestBackfill())
        }
    }

    func testCommandResponseObservabilityLogsCmd10Cmd11AndCmd35() throws {
        let store = try WhoopStore(inMemory: true)
        let transport = MockBLETransport()
        let now: TimeInterval = 1_765_400_000
        var logs: [String] = []
        var callbacks: [Int] = []
        let engine = WhoopSessionEngine(
            deviceId: "DEMO-STRAP-01",
            store: store,
            transport: transport,
            nowProvider: { now },
            onLog: { logs.append($0) }
        )
        engine.onCommandResponse = { cmd, _ in callbacks.append(cmd) }

        engine.handleControlFrame(buildFrame(type: 36, seq: 1, cmd: 35, payload: [0x01, 0xAB]))
        engine.handleControlFrame(buildFrame(type: 36, seq: 2, cmd: 10, payload: [0x01]))
        engine.handleControlFrame(getClockResponseFrame(epoch: UInt32(now)))

        XCTAssertEqual(callbacks, [35, 10, 11])
        XCTAssertTrue(logs.contains(where: { $0.contains("CMD_RESP(cmd=35 GET_HELLO_HARVARD") && $0.contains("payload=01ab") }))
        XCTAssertTrue(logs.contains(where: { $0.contains("CMD_RESP(cmd=10 SET_CLOCK") && $0.contains("payload=01") }))
        XCTAssertTrue(logs.contains(where: { $0.contains("CMD_RESP(cmd=11 GET_CLOCK") && $0.contains("clock=\(Int64(now))") && $0.contains("payload=") }))
    }
}
