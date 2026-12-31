import Foundation
import CryptoKit
import WhoopProtocol

/// Abstract BLE write transport so `WhoopSessionEngine` is 100% unit-testable without CoreBluetooth.
public protocol BLECommandTransport: AnyObject {
    func send(_ command: WhoopCommand, payload: [UInt8], withResponse: Bool)
}

public struct ClockReference: Equatable, Sendable {
    public let deviceClock: Int64
    public let wallClock: TimeInterval

    public init(deviceClock: Int64, wallClock: TimeInterval) {
        self.deviceClock = deviceClock
        self.wallClock = wallClock
    }
}

public struct SessionSnapshot: Equatable, Sendable {
    public var firmwareVersion: String?
    public var boylstonVersion: String?
    public var batteryPercent: Double?
    public var batteryMillivolts: Int?
    public var isCharging: Bool = false
    public var heartRate: Int?
    public var latestRRMs: [Int] = []
    public var clockValidated: Bool = false
    public var clockRef: ClockReference?
    public var hrBroadcastEnabled: Bool?
    public var isBackfilling: Bool = false
    public var lastEvent: String?
    public var lastTrim: Int64 = 0
    public var lastWrapCount: UInt32 = 0
    public var chunksPersistedThisSession: Int = 0

    public init() {}
}

/// Deterministic WHOOP 4.0 session state machine handling:
/// - Single-shot post-bond handshake (prevents `didWriteValueFor` re-entrancy stall)
/// - Disabling `R10/R11` raw flood (`cmd 63`)
/// - Firmware (`cmd 7`) and battery (`cmd 26`) reads
/// - Issue #1: `GET_CLOCK` validation + `SET_CLOCK` + re-verification before backfill
/// - Issue #4/#6: Atomic persist-before-ACK backfill (`raw_outbox` → `backfill_cursors` → `cmd 23`)
///   and safe partial-buffer discard on disconnect
/// - HR Broadcast (`cmd 14`) confirmed by strap events `24/25`
public final class WhoopSessionEngine {
    /// Plausible UTC Unix epoch bounds (`2020-01-01T00:00:00Z` .. `2100-01-01T00:00:00Z`).
    public static let minValidClockEpoch: Int64 = 1_577_836_800
    public static let maxValidClockEpoch: Int64 = 4_102_444_800

    public let deviceId: String
    /// Soft drift threshold (default `10s`): triggers `SET_CLOCK (10)` + re-read `GET_CLOCK (11)`.
    public let clockDriftThresholdSeconds: Int64
    /// Hard drift threshold (default `300s`): backfill stays blocked after `SET_CLOCK` only if the
    /// RTC epoch is outside `2020–2100` or residual drift exceeds this hard bound.
    public let clockHardBlockDriftSeconds: Int64

    private let store: WhoopStore
    private weak var transport: BLECommandTransport?
    private let nowProvider: () -> TimeInterval
    private let tzOffsetProvider: () -> Int
    private let onLog: (String) -> Void
    private let onBackfillComplete: () -> Void
    public var onClockValidated: (() -> Void)?
    public var onSetClockSent: (() -> Void)?
    /// Optional coordinator hook fired when `COMMAND_RESPONSE(cmd=10)` arrives for a pending `SET_CLOCK`.
    /// When `nil`, `WhoopSessionEngine` immediately sends `GET_CLOCK (11)` synchronously.
    /// When set (e.g. by `StrapLinkCoordinator`), the hook owns scheduling `GET_CLOCK (11)` after settle delay.
    public var onSetClockAcknowledged: (() -> Void)?
    public var onClockResidualDrift: ((_ deviceClock: Int64, _ wallClock: Int64, _ driftSeconds: Int64) -> Void)?
    public var onBackfillActivity: (() -> Void)?
    public var onHistoricalChunkCommitted: ((_ minSampleTs: UInt32?, _ maxSampleTs: UInt32?, _ endUnix: UInt32) -> Void)?
    public var onCommandResponse: ((_ commandNumber: Int, _ rawFrame: [UInt8]) -> Void)?

    public private(set) var snapshot = SessionSnapshot()
    public private(set) var currentWindowStats = BackfillWindowStats()
    public private(set) var lastWindowStats = BackfillWindowStats()
    public private(set) var latestDownloadedSampleTs: UInt32?
    public var isAwaitingSetClockResponse: Bool { awaitingSetClockResponse }

    private var handshakeStarted = false
    private var clockCorrectionAttempted = false
    private var awaitingSetClockResponse = false
    private var chunkOpen = false
    private var burstExplicitlyStarted = false
    private var chunkCorrupted = false
    private var chunkFrames: [[UInt8]] = []
    private var dataReassembler = Reassembler()
    private var deviceName: String?
    private var lastClockSyncAt: TimeInterval?

    public init(
        deviceId: String,
        store: WhoopStore,
        transport: BLECommandTransport?,
        clockDriftThresholdSeconds: Int64 = 10,
        clockHardBlockDriftSeconds: Int64 = 300,
        nowProvider: @escaping () -> TimeInterval = { Date().timeIntervalSince1970 },
        onLog: @escaping (String) -> Void = { _ in },
        onBackfillComplete: @escaping () -> Void = {},
        tzOffsetProvider: @escaping () -> Int = { TimeZone.current.secondsFromGMT() / 60 }
    ) {
        self.deviceId = deviceId
        self.store = store
        self.transport = transport
        self.clockDriftThresholdSeconds = clockDriftThresholdSeconds
        self.clockHardBlockDriftSeconds = max(clockDriftThresholdSeconds, clockHardBlockDriftSeconds)
        self.nowProvider = nowProvider
        self.tzOffsetProvider = tzOffsetProvider
        self.onLog = onLog
        self.onBackfillComplete = onBackfillComplete

        if let cursor = try? store.cursor(for: deviceId) {
            self.snapshot.lastTrim = cursor.lastTrim
            self.snapshot.firmwareVersion = cursor.lastFirmwareVersion
            self.lastClockSyncAt = cursor.lastClockSyncAt
        }
    }

    public func attachTransport(_ transport: BLECommandTransport?) {
        self.transport = transport
    }

    public func setDeviceName(_ name: String?) {
        self.deviceName = name
    }

    // MARK: - Connection Lifecycle

    /// Runs the connect handshake EXACTLY ONCE per connection (guards against `.withResponse` re-entry).
    public func onBonded(enableRealtimeHR: Bool = true) {
        guard !handshakeStarted else { return }
        handshakeStarted = true
        clockCorrectionAttempted = false
        awaitingSetClockResponse = false
        snapshot.clockValidated = false
        snapshot.isBackfilling = false
        chunkOpen = false
        burstExplicitlyStarted = false
        chunkCorrupted = false
        chunkFrames.removeAll(keepingCapacity: false)

        onLog("Handshake: exitHighFreqSync(97) + disable R10/R11(63) + version(7) + battery(26) + getClock(11) + realtimeHR(3=\(enableRealtimeHR ? "ON" : "OFF"))")
        transport?.send(.exitHighFreqSync, payload: [0x00], withResponse: true)
        transport?.send(.sendR10R11Realtime, payload: WhoopCommand.togglePayload(false), withResponse: true)
        transport?.send(.reportVersionInfo, payload: [0x00], withResponse: true)
        transport?.send(.getBatteryLevel, payload: [0x00], withResponse: true)
        transport?.send(.getClock, payload: [0x00], withResponse: true)
        transport?.send(.toggleRealtimeHR, payload: WhoopCommand.togglePayload(enableRealtimeHR), withResponse: true)
    }

    /// Resets transient connection state and discards any uncommitted partial backfill chunk in RAM.
    public func onDisconnected() {
        if !chunkFrames.isEmpty {
            onLog("Disconnected mid-chunk: discarded \(chunkFrames.count) uncommitted frames (persisted trim=\(snapshot.lastTrim))")
        }
        if snapshot.isBackfilling {
            currentWindowStats.completedCleanly = false
            lastWindowStats = currentWindowStats
        }
        handshakeStarted = false
        clockCorrectionAttempted = false
        awaitingSetClockResponse = false
        snapshot.clockValidated = false
        snapshot.isBackfilling = false
        snapshot.heartRate = nil
        chunkOpen = false
        burstExplicitlyStarted = false
        chunkCorrupted = false
        chunkFrames.removeAll(keepingCapacity: false)
        dataReassembler = Reassembler()
    }

    // MARK: - User Actions

    /// Request historical backfill only after RTC clock validation has succeeded (Issue #1).
    @discardableResult
    public func requestBackfill() -> Bool {
        guard handshakeStarted else {
            onLog("Backfill skipped: not bonded")
            return false
        }
        guard snapshot.clockValidated else {
            if awaitingSetClockResponse {
                onLog("Backfill deferred: waiting for SET_CLOCK(10) response before GET_CLOCK(11)")
            } else {
                onLog("Backfill deferred: waiting for validated GET_CLOCK (Issue #1 guard)")
                transport?.send(.getClock, payload: [0x00], withResponse: true)
            }
            return false
        }
        guard !snapshot.isBackfilling else {
            onLog("Backfill already in progress")
            return false
        }
        snapshot.isBackfilling = true
        chunkOpen = true
        burstExplicitlyStarted = false
        chunkCorrupted = false
        chunkFrames.removeAll(keepingCapacity: true)
        currentWindowStats = BackfillWindowStats()
        onLog("Backfill started: enterHighFreqSync(96) + sendHistoricalData(22) (hrBroadcast=\(String(describing: snapshot.hrBroadcastEnabled)), lastTrim=\(snapshot.lastTrim))")
        transport?.send(.enterHighFreqSync, payload: [0x00], withResponse: true)
        transport?.send(.sendHistoricalData, payload: [0x00], withResponse: true)
        return true
    }

    /// Requests `GET_CLOCK (cmd 11)` explicitly when bonded and RTC validation is still pending.
    public func requestClockValidation() {
        guard handshakeStarted, !snapshot.clockValidated else { return }
        awaitingSetClockResponse = false
        transport?.send(.getClock, payload: [0x00], withResponse: true)
    }

    /// Resets stuck `isBackfilling` state after a wait timeout so subsequent syncs can retry cleanly.
    public func resetBackfillStateAfterTimeout() {
        guard snapshot.isBackfilling else { return }
        transport?.send(.abortHistoricalTransmits, payload: [0x00], withResponse: true)
        transport?.send(.exitHighFreqSync, payload: [0x00], withResponse: true)
        if !chunkFrames.isEmpty {
            onLog("Backfill timeout reset: sent abortHistoricalTransmits(20) + exitHighFreqSync(97) and discarded \(chunkFrames.count) uncommitted frames (persisted trim=\(snapshot.lastTrim))")
        } else {
            onLog("Backfill timeout reset: sent abortHistoricalTransmits(20) + exitHighFreqSync(97) and cleared stuck isBackfilling state")
        }
        currentWindowStats.completedCleanly = false
        lastWindowStats = currentWindowStats
        snapshot.isBackfilling = false
        chunkOpen = false
        burstExplicitlyStarted = false
        chunkCorrupted = false
        chunkFrames.removeAll(keepingCapacity: false)
        dataReassembler = Reassembler()
    }

    /// Safely aborts an in-flight backfill when iOS background execution time is about to expire.
    /// Sends `EXIT_HIGH_FREQ_SYNC(97)` and discards any partial chunk WITHOUT sending `cmd 23` ACK.
    public func abortBackfillForBackgroundExpiration() {
        guard snapshot.isBackfilling else { return }
        transport?.send(.abortHistoricalTransmits, payload: [0x00], withResponse: true)
        transport?.send(.exitHighFreqSync, payload: [0x00], withResponse: true)
        onLog("Backfill aborted for background expiration: sent abortHistoricalTransmits(20) + exitHighFreqSync(97) and discarded \(chunkFrames.count) uncommitted frames without ACK (persisted trim=\(snapshot.lastTrim))")
        currentWindowStats.completedCleanly = false
        lastWindowStats = currentWindowStats
        snapshot.isBackfilling = false
        chunkOpen = false
        burstExplicitlyStarted = false
        chunkCorrupted = false
        chunkFrames.removeAll(keepingCapacity: false)
        dataReassembler = Reassembler()
    }

    /// Sends `ABORT_HISTORICAL_TRANSMITS (cmd 20)` (safe, read-only stop of the active historical
    /// stream) and clears local chunk state WITHOUT touching `lastTrim`. Used as max-1 automatic
    /// recovery attempt before retrying `cmd 22`.
    public func sendAbortHistoricalTransmits() {
        if handshakeStarted {
            transport?.send(.abortHistoricalTransmits, payload: [0x00], withResponse: true)
        }
        onLog("Recovery: sent abortHistoricalTransmits(20) and cleared local chunk state (persisted trim=\(snapshot.lastTrim))")
        chunkOpen = false
        burstExplicitlyStarted = false
        chunkCorrupted = false
        chunkFrames.removeAll(keepingCapacity: false)
        dataReassembler = Reassembler()
    }

    /// Toggle standard BLE HR Broadcast (`0x180D` for external apps like Hevy).
    /// Confirmed asynchronously by events `BLE_HR_PROFILE_ENABLED(24)` / `BLE_HR_PROFILE_DISABLED(25)`.
    public func setHRBroadcast(_ enabled: Bool) {
        onLog("Sending TOGGLE_GENERIC_HR_PROFILE(14) = \(enabled ? "ON" : "OFF") (backfilling=\(snapshot.isBackfilling))")
        transport?.send(.toggleGenericHRProfile, payload: WhoopCommand.togglePayload(enabled), withResponse: true)
    }

    /// Request an immediate `GET_BATTERY_LEVEL` (`cmd 26`) reading from the strap when bonded.
    public func requestBatteryLevel() {
        guard handshakeStarted else { return }
        transport?.send(.getBatteryLevel, payload: [0x00], withResponse: true)
    }

    /// Re-enable proprietary realtime HR streaming (`cmd 3`) when bonded and idle
    /// (WHOOP 4.0 can pause `REALTIME_DATA` after historical backfill or background suspension).
    public func ensureRealtimeHRStream() {
        guard handshakeStarted, !snapshot.isBackfilling else { return }
        transport?.send(.toggleRealtimeHR, payload: WhoopCommand.togglePayload(true), withResponse: true)
    }

    /// Pause proprietary 1 Hz realtime HR streaming (`cmd 3` = `[0x00]`, `withResponse: true`)
    /// when the app enters background without active HR Broadcast (`0x180D`) or live workout.
    public func pauseRealtimeHRStream() {
        guard handshakeStarted else { return }
        transport?.send(.toggleRealtimeHR, payload: WhoopCommand.togglePayload(false), withResponse: true)
    }

    /// Handle standard BLE 0x2A37 HR notification (works even unbonded).
    /// Ignore `0 bpm` frames emitted when HR Broadcast (`0x180D`) is disabled or sensor is warming up.
    public func handleStandardHR(_ bytes: [UInt8]) {
        guard let parsed = StandardHeartRate.parse(bytes), parsed.hr > 0 else { return }
        snapshot.heartRate = parsed.hr
        if !parsed.rrMs.isEmpty {
            snapshot.latestRRMs = parsed.rrMs
        }
    }

    /// Handle standard BLE 0x2A19 battery level byte.
    /// WHOOP 4.0 frequently reports a dummy 100% on standard 0x2A19; only use it
    /// as a fallback when no proprietary `cmd 26` / `BATTERY_LEVEL` reading exists yet.
    public func handleStandardBattery(_ bytes: [UInt8]) {
        guard snapshot.batteryPercent == nil, let pct = bytes.first, pct < 100 else { return }
        snapshot.batteryPercent = Double(pct)
    }

    // MARK: - Custom WHOOP Characteristics

    /// Feed a raw BLE notification fragment from `dataNotifyChar` (61080005).
    public func handleDataFragment(_ fragment: [UInt8]) {
        let frames = dataReassembler.feed(fragment)
        for frame in frames {
            handleCompleteFrame(frame, fromDataChannel: true)
        }
    }

    /// Feed a complete frame from `cmdNotifyChar` (61080003) or `eventNotifyChar` (61080004).
    public func handleControlFrame(_ frame: [UInt8]) {
        handleCompleteFrame(frame, fromDataChannel: false)
    }

    /// Process one complete reassembled WHOOP frame.
    public func handleCompleteFrame(_ frame: [UInt8], fromDataChannel: Bool) {
        // Strict burst integrity guard on the data channel: ANY corrupted CRC during an open
        // historical burst poisons the entire burst so `cmd 23` ACK will be withheld.
        if fromDataChannel && !verifyFrame(frame).ok {
            if chunkOpen {
                chunkCorrupted = true
                onLog("WARNING: Invalid CRC on data channel during open burst — marking chunkCorrupted=true (ACK will be withheld)")
            }
            return
        }

        // Fast-path for HISTORICAL_DATA (type 47) on the data channel:
        // CRC is already verified above; avoid invoking the heavy diagnostic `parseFrame`.
        if fromDataChannel && frame.count >= 12 && frame[0] == 0xAA && frame[4] == 47 {
            if snapshot.isBackfilling && chunkOpen && !chunkCorrupted {
                chunkFrames.append(frame)
                onBackfillActivity?()
            }
            return
        }

        let parsed = parseFrame(frame)
        guard parsed.ok, parsed.crcOK == true else {
            if fromDataChannel && chunkOpen {
                chunkCorrupted = true
            }
            return
        }

        // 1. Historical metadata / data routing on data channel
        if fromDataChannel {
            switch classifyHistoricalMeta(parsed) {
            case .start:
                snapshot.isBackfilling = true
                chunkOpen = true
                burstExplicitlyStarted = true
                chunkCorrupted = false
                chunkFrames.removeAll(keepingCapacity: true)
                onBackfillActivity?()
                onLog("Historical chunk START received")
                return
            case .end(let unix, let trim):
                commitHistoricalChunk(unix: unix, trim: trim, endFrame: frame)
                return
            case .complete:
                transport?.send(.exitHighFreqSync, payload: [0x00], withResponse: true)
                currentWindowStats.completedCleanly = true
                lastWindowStats = currentWindowStats
                snapshot.isBackfilling = false
                chunkOpen = false
                burstExplicitlyStarted = false
                chunkCorrupted = false
                chunkFrames.removeAll(keepingCapacity: false)
                onLog("Historical backfill COMPLETE: sent exitHighFreqSync(97) (chunks=\(snapshot.chunksPersistedThisSession), histFrames=\(lastWindowStats.histFrameCount), maxTs=\(lastWindowStats.maxSampleTs.map(String.init) ?? "-"), trim=\(snapshot.lastTrim))")
                onBackfillComplete()
                return
            case .other:
                if snapshot.isBackfilling && chunkOpen && !chunkCorrupted && parsed.typeName == "HISTORICAL_DATA" {
                    chunkFrames.append(frame)
                    onBackfillActivity?()
                }
            }
        }

        // 2. Live telemetry, command responses, and strap events
        switch parsed.typeName {
        case "REALTIME_DATA":
            if let hr = parsed.parsed["heart_rate"]?.intValue {
                snapshot.heartRate = hr > 0 ? hr : nil
            }
            if let rr = parsed.parsed["rr_intervals"]?.intArrayValue, !rr.isEmpty {
                snapshot.latestRRMs = rr
            }

        case "COMMAND_RESPONSE":
            handleCommandResponse(parsed, rawFrame: frame)

        case "EVENT":
            handleEvent(parsed, rawFrame: frame)

        default:
            break
        }
    }

    // MARK: - Private Handlers

    private static func commandPayloadHex(from rawFrame: [UInt8]) -> String {
        guard rawFrame.count >= 11 else { return "" }
        let length = Int(rawFrame[1]) | (Int(rawFrame[2]) << 8)
        let payEnd = min(length, rawFrame.count - 4)
        guard payEnd > 7 else { return "" }
        return rawFrame[7..<payEnd].map { String(format: "%02x", $0) }.joined()
    }

    private func handleCommandResponse(_ parsed: ParsedFrame, rawFrame: [UInt8]) {
        var cmdNum: Int?
        if rawFrame.count > 6 {
            let num = Int(rawFrame[6])
            cmdNum = num
            onCommandResponse?(num, rawFrame)
            switch num {
            case 10:
                let payloadHex = Self.commandPayloadHex(from: rawFrame)
                onLog("CMD_RESP(cmd=10 SET_CLOCK, len=\(rawFrame.count), payload=\(payloadHex))")
            case 11:
                let payloadHex = Self.commandPayloadHex(from: rawFrame)
                let clockStr = parsed.parsed["clock"]?.intValue.map(String.init) ?? "-"
                onLog("CMD_RESP(cmd=11 GET_CLOCK, len=\(rawFrame.count), clock=\(clockStr), payload=\(payloadHex))")
            case 35:
                let payloadHex = Self.commandPayloadHex(from: rawFrame)
                onLog("CMD_RESP(cmd=35 GET_HELLO_HARVARD, len=\(rawFrame.count), payload=\(payloadHex))")
            case 20, 22, 96, 97:
                onLog("CMD_RESP(cmd=\(num), len=\(rawFrame.count))")
            default:
                break
            }
        }

        if cmdNum == Int(WhoopCommand.setClock.rawValue), awaitingSetClockResponse {
            awaitingSetClockResponse = false
            if let onSetClockAcknowledged {
                onSetClockAcknowledged()
            } else {
                transport?.send(.getClock, payload: [0x00], withResponse: true)
            }
        }

        if let fw = parsed.parsed["fw_harvard"]?.stringValue {
            snapshot.firmwareVersion = fw
            snapshot.boylstonVersion = parsed.parsed["fw_boylston"]?.stringValue
            persistCursor(firmware: fw)
            onLog("Firmware read: harvard=\(fw), boylston=\(snapshot.boylstonVersion ?? "-")")
        }

        if let pct = parsed.parsed["battery_pct"]?.doubleValue {
            snapshot.batteryPercent = pct
        }
        if let mv = parsed.parsed["battery_mV"]?.intValue {
            snapshot.batteryMillivolts = mv
        }

        if let deviceClock = parsed.parsed["clock"]?.intValue {
            handleClockReading(Int64(deviceClock))
        }
    }

    public static func isPlausibleClockEpoch(_ epoch: Int64) -> Bool {
        epoch >= minValidClockEpoch && epoch <= maxValidClockEpoch
    }

    /// Issue #1 guard with separated soft/hard drift thresholds:
    /// - Valid epoch (`2020–2100`) within soft threshold (`<= 10s`): validate immediately.
    /// - First invalid/drifted reading: send 9-byte `SET_CLOCK (10)` and wait for `COMMAND_RESPONSE(cmd=10)`
    ///   before re-reading `GET_CLOCK (11)` (never enqueue `GET_CLOCK` back-to-back with `SET_CLOCK`).
    /// - Post-`SET_CLOCK` reading: hard-block backfill ONLY if epoch is outside `2020–2100` (e.g. 0/1970/1971)
    ///   or drift exceeds `clockHardBlockDriftSeconds` (`300s`). Valid epochs with small residual drift
    ///   (`<= 300s`) emit a diagnostic warning (`onClockResidualDrift`) and allow backfill to proceed.
    private func handleClockReading(_ deviceClock: Int64) {
        let wallNow = Int64(nowProvider().rounded())
        let drift = abs(wallNow - deviceClock)
        let epochValid = Self.isPlausibleClockEpoch(deviceClock)

        if !epochValid || drift > clockDriftThresholdSeconds {
            if !clockCorrectionAttempted {
                snapshot.clockValidated = false
                clockCorrectionAttempted = true
                awaitingSetClockResponse = true
                onLog("RTC invalid/drifted (device=\(deviceClock), wall=\(wallNow), drift=\(drift)s, validRange=\(epochValid)) → sending SET_CLOCK(10) and awaiting cmd=10 response")
                let epoch = UInt32(max(0, wallNow))
                transport?.send(.setClock, payload: WhoopCommand.setClockPayload(epochSec: epoch), withResponse: true)
                onSetClockSent?()
                return
            }

            awaitingSetClockResponse = false
            if !epochValid || drift > clockHardBlockDriftSeconds {
                snapshot.clockValidated = false
                onLog("RTC still invalid after SET_CLOCK (device=\(deviceClock), wall=\(wallNow), drift=\(drift)s, validRange=\(epochValid), hardBlock>\(clockHardBlockDriftSeconds)s); backfill stays blocked")
                return
            }

            onLog("WARNING: RTC residual drift after SET_CLOCK (device=\(deviceClock), wall=\(wallNow), drift=\(drift)s <= \(clockHardBlockDriftSeconds)s) — proceeding with backfill")
            onClockResidualDrift?(deviceClock, wallNow, drift)
            let ref = ClockReference(deviceClock: deviceClock, wallClock: TimeInterval(wallNow))
            snapshot.clockRef = ref
            snapshot.clockValidated = true
            lastClockSyncAt = TimeInterval(wallNow)
            persistCursor(clockSyncAt: TimeInterval(wallNow))
            onClockValidated?()
            return
        }

        awaitingSetClockResponse = false
        let ref = ClockReference(deviceClock: deviceClock, wallClock: TimeInterval(wallNow))
        snapshot.clockRef = ref
        snapshot.clockValidated = true
        lastClockSyncAt = TimeInterval(wallNow)
        persistCursor(clockSyncAt: TimeInterval(wallNow))
        onLog("RTC validated (device=\(deviceClock), wall=\(wallNow), drift=\(drift)s)")
        onClockValidated?()
    }

    private func handleEvent(_ parsed: ParsedFrame, rawFrame: [UInt8]) {
        guard let ev = parsed.parsed["event"]?.stringValue else { return }
        snapshot.lastEvent = ev
        if let pct = parsed.parsed["battery_pct"]?.doubleValue {
            snapshot.batteryPercent = pct
        }
        if let mv = parsed.parsed["battery_mV"]?.intValue {
            snapshot.batteryMillivolts = mv
        }
        if let explicitCharging = parsed.isCharging {
            snapshot.isCharging = explicitCharging
        }
        if ev.hasPrefix("BLE_HR_PROFILE_ENABLED") {
            snapshot.hrBroadcastEnabled = true
            onLog("Event confirmed: HR Broadcast ON (\(ev))")
        } else if ev.hasPrefix("BLE_HR_PROFILE_DISABLED") {
            snapshot.hrBroadcastEnabled = false
            onLog("Event confirmed: HR Broadcast OFF (\(ev))")
        } else {
            onLog("Strap event: \(ev) (charging=\(snapshot.isCharging), hrBroadcast=\(String(describing: snapshot.hrBroadcastEnabled)))")
        }
    }

    /// Extracts the Unix epoch (`u32 LE` at frame offset `11..14`) from a verified `HISTORICAL_DATA` (type 47) frame.
    /// Wire layout: 7-byte header + 4-byte subheader -> `unix` at `frame[11..<15]`.
    /// Requires `length >= 15` (`frame.count >= 19`) so bytes `11..<15` are strictly inside `inner` and never overlap CRC32.
    public static func extractSampleTimestamp(from frame: [UInt8], now: TimeInterval) -> UInt32? {
        guard frame.count >= 19, frame[0] == 0xAA, frame[4] == 47 else { return nil }
        let length = Int(frame[1]) | (Int(frame[2]) << 8)
        guard length >= 15, length + 4 <= frame.count else { return nil }
        let ts = UInt32(frame[11])
            | (UInt32(frame[12]) << 8)
            | (UInt32(frame[13]) << 16)
            | (UInt32(frame[14]) << 24)
        guard BackfillWindowLoopPolicy.isPlausibleSampleTimestamp(ts, now: now) else {
            return nil
        }
        return ts
    }

    /// Atomic safe-trim commit (Issues #4/#6 + empty-valid-burst invariant):
    /// 1. Guard: only commit if actively backfilling, burst was explicitly opened by `HISTORY_START`,
    ///    zero CRC errors occurred during the open burst (`!chunkCorrupted`), and `endFrame.count >= 25`.
    /// 2. If `!chunkFrames.isEmpty`: persist `RawOutboxRecord` (`hist-...`) AND `lastTrim` in ONE SQLite transaction.
    ///    If `chunkFrames.isEmpty` (valid empty burst): advance `lastTrim` cursor ONLY (0 rows in `raw_outbox`).
    /// 3. ONLY THEN send `HISTORICAL_DATA_RESULT(23)` with `[0x01] + endData` (.withResponse).
    private func commitHistoricalChunk(unix: UInt32, trim: UInt32, endFrame: [UInt8]) {
        let canCommitBurst = !chunkFrames.isEmpty || burstExplicitlyStarted
        guard snapshot.isBackfilling && chunkOpen && !chunkCorrupted && canCommitBurst else {
            onLog("WARNING: Ignored HISTORY_END(trim=\(trim)) — invalid burst state (isBackfilling=\(snapshot.isBackfilling), chunkOpen=\(chunkOpen), explicitStart=\(burstExplicitlyStarted), corrupted=\(chunkCorrupted), frames=\(chunkFrames.count)); lastTrim unchanged and ACK withheld")
            if chunkCorrupted || !snapshot.isBackfilling {
                chunkOpen = false
            }
            burstExplicitlyStarted = false
            chunkCorrupted = false
            chunkFrames.removeAll(keepingCapacity: false)
            return
        }
        guard endFrame.count >= 29 else {
            onLog("WARNING: Ignored short HISTORY_END frame (\(endFrame.count) bytes < 29) — ACK withheld")
            burstExplicitlyStarted = false
            chunkCorrupted = false
            chunkFrames.removeAll(keepingCapacity: false)
            return
        }

        // Keep `chunkOpen = true` across consecutive data chunks in the same `cmd 22` window
        // (whether firmware repeats `HISTORY_START` per chunk or emits it once per window),
        // while requiring a fresh explicit `HISTORY_START` before accepting another empty burst.
        burstExplicitlyStarted = false
        chunkCorrupted = false
        onBackfillActivity?()

        let endData = Array(endFrame[17..<25])
        let wrapCount = UInt32(endData[4])
            | (UInt32(endData[5]) << 8)
            | (UInt32(endData[6]) << 16)
            | (UInt32(endData[7]) << 24)
        snapshot.lastWrapCount = wrapCount
        let frames = chunkFrames
        chunkFrames.removeAll(keepingCapacity: true)

        let wallNow = nowProvider()
        let cursor = BackfillCursorRecord(
            deviceId: deviceId,
            lastTrim: Int64(trim),
            lastClockSyncAt: lastClockSyncAt,
            lastFirmwareVersion: snapshot.firmwareVersion,
            updatedAt: wallNow
        )

        if frames.isEmpty {
            // Valid intact empty burst (HISTORY_START -> HISTORY_END with 0 type-47 frames and 0 CRC errors):
            // advance cursor without polluting raw_outbox and ACK with cmd 23 so the strap can emit HISTORY_COMPLETE.
            do {
                try store.enqueueRawBatchAndSaveCursor(nil, cursor: cursor)
                snapshot.lastTrim = Int64(trim)
            } catch {
                onLog("ERROR saving cursor for empty burst trim=\(trim): \(error.localizedDescription) — ACK withheld")
                return
            }
            transport?.send(.historicalDataResult, payload: [0x01] + endData, withResponse: true)
            onHistoricalChunkCommitted?(nil, nil, unix)
            onLog("Empty valid burst committed & ACKed: trim=\(trim), unix=\(unix) (0 frames, 0 raw_outbox rows)")
            return
        }

        let ref = snapshot.clockRef ?? ClockReference(deviceClock: Int64(wallNow), wallClock: wallNow)
        let framesB64 = frames.map { Data($0).base64EncodedString() }
        let batchId = Self.makeHistoricalBatchId(deviceId: deviceId, endData: endData, frames: frames)
        let record: RawOutboxRecord
        do {
            record = try RawOutboxRecord(
                batchId: batchId,
                deviceId: deviceId,
                deviceClockRef: ref.deviceClock,
                wallClockRef: ref.wallClock,
                framesB64: framesB64,
                firmwareVersion: snapshot.firmwareVersion,
                mac: nil,
                deviceName: deviceName,
                tzOffsetMin: tzOffsetProvider(),
                createdAt: wallNow
            )
        } catch {
            onLog("ERROR encoding raw batch \(batchId): \(error.localizedDescription) — ACK withheld")
            return
        }

        // Single atomic transaction: BOTH raw_outbox and backfill_cursors commit BEFORE ACK
        do {
            let inserted = try store.enqueueRawBatchAndSaveCursor(record, cursor: cursor)
            snapshot.lastTrim = Int64(trim)
            if inserted {
                snapshot.chunksPersistedThisSession += 1
            } else {
                onLog("Duplicate content-addressed chunk \(batchId): already in raw_outbox, skipping insert and ACKing cmd 23")
            }
        } catch {
            onLog("ERROR atomically committing chunk trim=\(trim): \(error.localizedDescription) — ACK withheld")
            return
        }

        var chunkMinTs: UInt32?
        var chunkMaxTs: UInt32?
        for frame in frames {
            if let ts = Self.extractSampleTimestamp(from: frame, now: wallNow) {
                chunkMinTs = chunkMinTs.map { min($0, ts) } ?? ts
                chunkMaxTs = chunkMaxTs.map { max($0, ts) } ?? ts
            }
        }
        currentWindowStats.chunksCommitted += 1
        currentWindowStats.histFrameCount += frames.count
        if let chunkMinTs {
            currentWindowStats.minSampleTs = currentWindowStats.minSampleTs.map { min($0, chunkMinTs) } ?? chunkMinTs
        }
        if let chunkMaxTs {
            currentWindowStats.maxSampleTs = currentWindowStats.maxSampleTs.map { max($0, chunkMaxTs) } ?? chunkMaxTs
            latestDownloadedSampleTs = latestDownloadedSampleTs.map { max($0, chunkMaxTs) } ?? chunkMaxTs
        }

        // Only now confirm trim to the strap
        transport?.send(.historicalDataResult, payload: [0x01] + endData, withResponse: true)
        onHistoricalChunkCommitted?(chunkMinTs, chunkMaxTs, unix)
        onLog("Chunk committed & ACKed: trim=\(trim), unix=\(unix), frames=\(frames.count), maxTs=\(chunkMaxTs.map(String.init) ?? "-"), hrBroadcast=\(String(describing: snapshot.hrBroadcastEnabled))")
    }

    private func persistCursor(clockSyncAt: TimeInterval? = nil, firmware: String? = nil) {
        var cursor = (try? store.cursor(for: deviceId)) ?? BackfillCursorRecord(deviceId: deviceId)
        if let clockSyncAt { cursor.lastClockSyncAt = clockSyncAt }
        if let firmware { cursor.lastFirmwareVersion = firmware }
        cursor.updatedAt = nowProvider()
        try? store.saveCursor(cursor)
    }

    /// Content-addressed historical batch id immune to 17-bit trim wrap-around.
    /// Combines all 8 bytes of `endData` (`trim_page` + `wrap_count`) with the first 8 hex
    /// chars of a canonical SHA-256 over the ordered frame sequence (u32 LE length + bytes).
    public static func makeHistoricalBatchId(
        deviceId: String,
        endData: [UInt8],
        frames: [[UInt8]]
    ) -> String {
        let endDataHex16 = endData.map { String(format: "%02x", $0) }.joined()
        var hasher = SHA256()
        for frame in frames {
            let count = UInt32(frame.count)
            let lengthBytes: [UInt8] = [
                UInt8(count & 0xFF),
                UInt8((count >> 8) & 0xFF),
                UInt8((count >> 16) & 0xFF),
                UInt8((count >> 24) & 0xFF),
            ]
            hasher.update(data: Data(lengthBytes))
            hasher.update(data: Data(frame))
        }
        let digest = hasher.finalize()
        let digestHex = digest.map { String(format: "%02x", $0) }.joined()
        let sha256_8 = String(digestHex.prefix(8))
        return "hist-\(deviceId)-\(endDataHex16)-\(sha256_8)"
    }
}
