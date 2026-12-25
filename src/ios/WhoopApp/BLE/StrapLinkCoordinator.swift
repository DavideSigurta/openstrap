import CoreBluetooth
import Foundation
import WhoopProtocol
import WhoopStore

/// Ring 1 — Polso ↔ SQLite iPhone coordinator.
///
/// Owns:
/// - Strict FIFO `GattCommandQueue` (`.withResponse` ONLY, `4.5s` safety timeout, zero `.withoutResponse` bypass)
/// - Conservative 2-threshold backfill watchdog (`7.0s` startup pre-first-signal, `13.5s` inter-chunk, `1.0s` polling)
/// - `onCommandResponse` (`cmd 20`, `22`, `96`, `97`) observation recorded on `FlightRecorder`
/// - Max-1 automatic `cmd 20` recovery per sync cycle (plus explicit manual `forceAbortFirst` recovery)
/// - Multi-window `cmd 22` catch-up loop governed by `BackfillWindowLoopPolicy`
/// - Throttled `catchUpProgressLabel` updates (`>= 1.0s`, revealed after `>= 3.5s`, always cleared on exit)
@MainActor
final class StrapLinkCoordinator {
    static let gattSafetyTimeoutSec: TimeInterval = 4.5
    static let backfillInitialTimeoutSec: TimeInterval = 7.0
    static let backfillInterChunkTimeoutSec: TimeInterval = 13.5
    static let backfillWatchdogPollNs: UInt64 = 1_000_000_000
    static let clockValidationRetryTimeoutNs: UInt64 = 4_000_000_000
    static let appOpenBackfillThrottleSec: TimeInterval = 120
    static let manualAbortSettleNs: UInt64 = 250_000_000
    static let autoRecoverySettleNs: UInt64 = 300_000_000
    static let catchUpRevealDelaySec: TimeInterval = 3.5
    static let catchUpLabelThrottleSec: TimeInterval = 1.0

    private let flightRecorder: FlightRecorder
    private let onLog: (String) -> Void
    private let onQueueDepthChanged: (Int) -> Void
    private let onCatchUpLabelChanged: (String?) -> Void
    private let stateSnapshotProvider: () -> FlightStateSnapshot

    /// Callback wired by `WhoopBLEManager` to write `.withResponse` to `cmdWriteChar` (`61080002`).
    /// Returns `true` when the write was dispatched to an active peripheral; `false` otherwise.
    var onDispatchGattWrite: ((Data) -> Bool)?

    private var gattQueue: GattCommandQueue!
    private var seq: UInt8 = 0

    // MARK: - Backfill & Clock Wait State
    private(set) var isRunningMultiWindowBackfill: Bool = false
    private(set) var lastBackfillCompletedAt: Date?

    private var lastBackfillActivityAt: Date = .distantPast
    private var hasReceivedBackfillActivityInWindow: Bool = false
    private var windowTimedOut: Bool = false
    private var windowWriteError: Bool = false
    private var backfillWaiters: [UUID: CheckedContinuation<Void, Never>] = [:]
    private var backfillWaitTimeoutTask: Task<Void, Never>?
    private weak var activeWaitEngine: WhoopSessionEngine?
    private var activeWaitSnapshotHandler: ((SessionSnapshot) -> Void)?

    private var clockValidationWaiters: [UUID: CheckedContinuation<Void, Never>] = [:]
    private var clockValidationTimeoutTask: Task<Void, Never>?

    // MARK: - Catch-Up Label State
    private var catchUpStartedAt: Date?
    private var catchUpFirstSampleTs: UInt32?
    private var catchUpLatestSampleTs: UInt32?
    private var lastCatchUpLabelUpdateAt: Date = .distantPast

    var gattQueueDepth: Int { gattQueue.totalQueueDepth }
    var hasPendingBackfillWaiters: Bool { !backfillWaiters.isEmpty }
    var hasPendingClockWaiters: Bool { !clockValidationWaiters.isEmpty }

    init(
        flightRecorder: FlightRecorder,
        onLog: @escaping (String) -> Void,
        onQueueDepthChanged: @escaping (Int) -> Void,
        onCatchUpLabelChanged: @escaping (String?) -> Void,
        stateSnapshotProvider: @escaping () -> FlightStateSnapshot
    ) {
        self.flightRecorder = flightRecorder
        self.onLog = onLog
        self.onQueueDepthChanged = onQueueDepthChanged
        self.onCatchUpLabelChanged = onCatchUpLabelChanged
        self.stateSnapshotProvider = stateSnapshotProvider

        self.gattQueue = GattCommandQueue(
            safetyTimeoutSec: Self.gattSafetyTimeoutSec,
            onDispatch: { [weak self] item in
                guard let self else { return }
                let dispatched = self.onDispatchGattWrite?(item.data) ?? false
                if !dispatched {
                    self.gattQueue.reset()
                }
                self.notifyQueueDepth()
            },
            onSafetyTimeout: { [weak self] item in
                guard let self else { return }
                let pending = self.gattQueue.pendingCount
                self.onLog("WARNING: GATT write safety timeout (\(Self.gattSafetyTimeoutSec)s) on \(item.label) (pending=\(pending)) — advancing FIFO")
                self.recordFlightEvent(
                    level: .warn,
                    event: "gatt_write_safety_timeout",
                    detail: "label=\(item.label), pending=\(pending)"
                )
                // GattCommandQueue advances immediately after onSafetyTimeout returns.
                Task { @MainActor [weak self] in
                    self?.notifyQueueDepth()
                }
            }
        )
    }

    // MARK: - Strict FIFO GATT Command Queue

    /// Enqueues a WHOOP command frame through the strict FIFO `.withResponse` queue.
    func enqueueCommand(_ command: WhoopCommand, payload: [UInt8]) {
        seq = seq &+ 1
        let data = Data(command.frame(seq: seq, payload: payload))
        gattQueue.enqueue(data, label: "cmd(\(command.rawValue))")
        notifyQueueDepth()
    }

    /// Enqueues an explicit pre-built frame (e.g. `getHelloHarvard` during initial bonding).
    func enqueueRawFrame(_ data: Data, label: String) {
        gattQueue.enqueue(data, label: label)
        notifyQueueDepth()
    }

    /// Must be called from `peripheral(_:didWriteValueFor:error:)` for `cmdWriteChar` (`61080002`).
    func handleWriteCompleted(error: Error?) {
        gattQueue.handleWriteCompleted(error: error)
        notifyQueueDepth()
    }

    /// Clears all pending GATT writes and safety timers (on disconnect / state reset).
    func resetGattQueue() {
        gattQueue.reset()
        notifyQueueDepth()
    }

    private func notifyQueueDepth() {
        onQueueDepthChanged(gattQueue.totalQueueDepth)
    }

    // MARK: - Session Engine Event Hooks

    /// Records `COMMAND_RESPONSE` frames for historical/sync control commands (`20`, `22`, `96`, `97`)
    /// on `FlightRecorder` without falsely treating command ACKs as historical data activity.
    func handleCommandResponse(cmdNum: Int, rawFrame: [UInt8]) {
        guard cmdNum == 20 || cmdNum == 22 || cmdNum == 96 || cmdNum == 97 else { return }
        recordFlightEvent(
            level: .info,
            event: "ble_cmd_response",
            detail: "cmd=\(cmdNum), len=\(rawFrame.count)"
        )
    }

    func recordBackfillActivity() {
        hasReceivedBackfillActivityInWindow = true
        lastBackfillActivityAt = Date()
    }

    func handleBackfillCompleteSignal() {
        hasReceivedBackfillActivityInWindow = true
        lastBackfillCompletedAt = Date()
        finishPendingBackfillWait()
    }

    func markWindowWriteErrorAndFinishWait() {
        windowWriteError = true
        finishPendingBackfillWait()
    }

    func finishPendingClockValidationWait() {
        clockValidationTimeoutTask?.cancel()
        clockValidationTimeoutTask = nil
        guard !clockValidationWaiters.isEmpty else { return }
        let waiters = Array(clockValidationWaiters.values)
        clockValidationWaiters.removeAll(keepingCapacity: false)
        for continuation in waiters {
            continuation.resume()
        }
    }

    func finishPendingBackfillWait() {
        backfillWaitTimeoutTask?.cancel()
        backfillWaitTimeoutTask = nil
        activeWaitEngine = nil
        activeWaitSnapshotHandler = nil
        guard !backfillWaiters.isEmpty else { return }
        let waiters = Array(backfillWaiters.values)
        backfillWaiters.removeAll(keepingCapacity: false)
        for continuation in waiters {
            continuation.resume()
        }
    }

    // MARK: - Catch-Up Progress Label

    func beginCatchUpProgressSession() {
        catchUpStartedAt = Date()
        catchUpFirstSampleTs = nil
        catchUpLatestSampleTs = nil
        lastCatchUpLabelUpdateAt = .distantPast
        onCatchUpLabelChanged(nil)
    }

    func clearCatchUpProgress() {
        catchUpStartedAt = nil
        catchUpFirstSampleTs = nil
        catchUpLatestSampleTs = nil
        lastCatchUpLabelUpdateAt = .distantPast
        onCatchUpLabelChanged(nil)
    }

    func handleHistoricalChunkCommitted(
        minSampleTs: UInt32?,
        maxSampleTs: UInt32?,
        endUnix: UInt32,
        onWristSampleDate: (Date) -> Void
    ) {
        let nowDate = Date()
        let nowEpoch = nowDate.timeIntervalSince1970
        let fallbackUnix: UInt32? = BackfillWindowLoopPolicy.isPlausibleSampleTimestamp(endUnix, now: nowEpoch)
            ? endUnix
            : nil
        let effectiveMin = minSampleTs ?? maxSampleTs ?? fallbackUnix
        let effectiveMax = maxSampleTs ?? minSampleTs ?? fallbackUnix

        if let maxTs = maxSampleTs {
            onWristSampleDate(Date(timeIntervalSince1970: TimeInterval(maxTs)))
        }

        if catchUpStartedAt == nil {
            catchUpStartedAt = nowDate
        }
        if catchUpFirstSampleTs == nil, let effectiveMin {
            catchUpFirstSampleTs = effectiveMin
        }
        if let effectiveMax {
            catchUpLatestSampleTs = catchUpLatestSampleTs.map { max($0, effectiveMax) } ?? effectiveMax
        }

        guard let startedAt = catchUpStartedAt,
              nowDate.timeIntervalSince(startedAt) >= Self.catchUpRevealDelaySec,
              nowDate.timeIntervalSince(lastCatchUpLabelUpdateAt) >= Self.catchUpLabelThrottleSec,
              let firstTs = catchUpFirstSampleTs,
              let latestTs = catchUpLatestSampleTs else {
            return
        }

        lastCatchUpLabelUpdateAt = nowDate
        let startStr = Self.clockTimeFormatter.string(from: Date(timeIntervalSince1970: TimeInterval(firstTs)))
        let endStr = Self.clockTimeFormatter.string(from: Date(timeIntervalSince1970: TimeInterval(latestTs)))
        onCatchUpLabelChanged("Recupero dal polso: \(startStr) → \(endStr)")
    }

    // MARK: - Ring 1 Multi-Window Strap Pull

    /// Executes a complete, offline-safe Ring 1 pull from the WHOOP 4.0 strap into local SQLite.
    ///
    /// - `forceAbortFirst == true`: immediately sends `cmd 20` (`sendAbortHistoricalTransmits`)
    ///   and waits ~250ms before window 1 of `cmd 22` (used by `"Sblocca e riprova fascia"`).
    /// - Otherwise, if window 1 hits the 7.0s startup watchdog with `started == false`, performs
    ///   at most ONE automatic `cmd 20` recovery + 300ms settle and retries window 1 once.
    func pullFromStrap(
        engine: WhoopSessionEngine,
        maxWindows: Int,
        context: String,
        forceAbortFirst: Bool = false,
        respectAppOpenThrottle: Bool = false,
        isConnected: () -> Bool,
        isBonded: () -> Bool,
        shouldKeepRealtimeHR: () -> Bool,
        onSnapshotChanged: @escaping (SessionSnapshot) -> Void,
        onWristSampleDate: (Date) -> Void
    ) async -> StrapPullOutcome {
        guard !Task.isCancelled else { return .cancelled }
        guard isConnected(), isBonded() else { return .notConnected }

        let clockValid = await ensureClockValidated(
            engine: engine,
            context: context,
            isConnected: isConnected,
            isBonded: isBonded,
            onSnapshotChanged: onSnapshotChanged
        )
        if Task.isCancelled { return .cancelled }
        guard isConnected(), isBonded() else { return .notConnected }
        guard clockValid else {
            recordFlightEvent(
                level: .warn,
                event: "ble_clock_not_validated",
                detail: "context=\(context)"
            )
            return .clockNotValidated
        }

        if respectAppOpenThrottle && !forceAbortFirst && !engine.snapshot.isBackfilling {
            if let lastCompleted = lastBackfillCompletedAt,
               Date().timeIntervalSince(lastCompleted) < Self.appOpenBackfillThrottleSec {
                onLog("Backfill (\(context)) saltato (throttle \(Int(Self.appOpenBackfillThrottleSec))s)")
                return .skippedThrottled
            }
        }

        let clampedMax = max(1, maxWindows)
        isRunningMultiWindowBackfill = true
        beginCatchUpProgressSession()
        defer {
            isRunningMultiWindowBackfill = false
            clearCatchUpProgress()
            if isBonded(), !engine.snapshot.isBackfilling, shouldKeepRealtimeHR() {
                engine.ensureRealtimeHRStream()
            }
        }

        var recoveryAttemptedThisCycle = false

        if forceAbortFirst {
            recoveryAttemptedThisCycle = true
            onLog("Recovery manuale (\(context)): invio cmd 20 (abortHistoricalTransmits) prima della finestra 1")
            recordFlightEvent(
                level: .info,
                event: "ble_manual_strap_recovery_abort",
                detail: "context=\(context)"
            )
            engine.sendAbortHistoricalTransmits()
            onSnapshotChanged(engine.snapshot)
            do {
                try await Task.sleep(nanoseconds: Self.manualAbortSettleNs)
            } catch {
                return .cancelled
            }
            guard !Task.isCancelled else { return .cancelled }
            guard isConnected(), isBonded() else { return .notConnected }
        }

        var completedWindows = 0
        var totalChunks = 0
        var totalFrames = 0
        var overallMaxSampleTs: UInt32? = nil
        var previousWindowMaxTs: UInt32? = nil

        while completedWindows < clampedMax {
            if Task.isCancelled {
                return .cancelled
            }
            guard isConnected(), isBonded() else {
                if totalChunks > 0 || totalFrames > 0 {
                    return .downloaded(
                        chunks: totalChunks,
                        frames: totalFrames,
                        maxSampleTs: overallMaxSampleTs.map { Date(timeIntervalSince1970: TimeInterval($0)) }
                    )
                }
                return .notConnected
            }
            guard engine.snapshot.clockValidated else {
                return .clockNotValidated
            }

            let shouldWait: Bool
            lastBackfillActivityAt = Date()
            hasReceivedBackfillActivityInWindow = false
            windowTimedOut = false
            windowWriteError = false

            if completedWindows == 0 && engine.snapshot.isBackfilling {
                shouldWait = true
            } else {
                let started = engine.requestBackfill()
                shouldWait = started || engine.snapshot.isBackfilling
            }
            onSnapshotChanged(engine.snapshot)
            guard shouldWait else { break }

            onLog("Backfill (\(context)) finestra \(completedWindows + 1)/\(clampedMax): in attesa...")
            await waitForBackfillCompletion(engine: engine, onSnapshotChanged: onSnapshotChanged)
            onSnapshotChanged(engine.snapshot)

            if Task.isCancelled {
                return .cancelled
            }

            if !isConnected() || !isBonded() {
                if totalChunks > 0 || totalFrames > 0 {
                    return .downloaded(
                        chunks: totalChunks,
                        frames: totalFrames,
                        maxSampleTs: overallMaxSampleTs.map { Date(timeIntervalSince1970: TimeInterval($0)) }
                    )
                }
                return .notConnected
            }

            if windowTimedOut {
                let started = hasReceivedBackfillActivityInWindow
                if completedWindows == 0 && !started && !recoveryAttemptedThisCycle {
                    recoveryAttemptedThisCycle = true
                    onLog("Backfill (\(context)) watchdog pre-signal: tentativo recovery automatico (1/1) con cmd 20...")
                    recordFlightEvent(
                        level: .warn,
                        event: "ble_watchdog_auto_recovery",
                        detail: "context=\(context), window=1, started=false"
                    )
                    engine.sendAbortHistoricalTransmits()
                    onSnapshotChanged(engine.snapshot)
                    do {
                        try await Task.sleep(nanoseconds: Self.autoRecoverySettleNs)
                    } catch {
                        return .cancelled
                    }
                    guard !Task.isCancelled else { return .cancelled }
                    guard isConnected(), isBonded() else { return .notConnected }
                    continue
                }

                recordFlightEvent(
                    level: .error,
                    event: "ble_backfill_failed_watchdog",
                    detail: "context=\(context), window=\(completedWindows + 1), started=\(started), recoveryAttempted=\(recoveryAttemptedThisCycle)"
                )
                return .failedWatchdog(
                    started: started,
                    recoveryAttempted: recoveryAttemptedThisCycle
                )
            }

            if windowWriteError {
                let started = hasReceivedBackfillActivityInWindow
                recordFlightEvent(
                    level: .error,
                    event: "ble_backfill_write_error",
                    detail: "context=\(context), window=\(completedWindows + 1), started=\(started)"
                )
                if totalChunks > 0 || totalFrames > 0 {
                    return .downloaded(
                        chunks: totalChunks,
                        frames: totalFrames,
                        maxSampleTs: overallMaxSampleTs.map { Date(timeIntervalSince1970: TimeInterval($0)) }
                    )
                }
                return .failedWatchdog(
                    started: started,
                    recoveryAttempted: recoveryAttemptedThisCycle
                )
            }

            let stats = engine.lastWindowStats
            completedWindows += 1
            totalChunks += stats.chunksCommitted
            totalFrames += stats.histFrameCount

            if stats.completedCleanly {
                lastBackfillCompletedAt = Date()
            }
            if let downloadedMax = stats.maxSampleTs {
                overallMaxSampleTs = overallMaxSampleTs.map { max($0, downloadedMax) } ?? downloadedMax
                onWristSampleDate(Date(timeIntervalSince1970: TimeInterval(downloadedMax)))
            }

            let shouldContinue = BackfillWindowLoopPolicy.shouldContinueNextWindow(
                windowStats: stats,
                previousWindowMaxSampleTs: previousWindowMaxTs,
                completedWindows: completedWindows,
                maxWindows: clampedMax,
                now: Date().timeIntervalSince1970
            )
            if shouldContinue {
                previousWindowMaxTs = stats.maxSampleTs
                onLog("Backfill (\(context)): finestra \(completedWindows) completata (\(stats.histFrameCount) frame, maxTs=\(stats.maxSampleTs ?? 0)) → rilancio cmd 22...")
            } else {
                break
            }
        }

        if totalChunks > 0 || totalFrames > 0 {
            let maxDate = overallMaxSampleTs.map { Date(timeIntervalSince1970: TimeInterval($0)) }
            recordFlightEvent(
                level: .info,
                event: "ble_backfill_downloaded",
                detail: "context=\(context), windows=\(completedWindows), chunks=\(totalChunks), frames=\(totalFrames)"
            )
            return .downloaded(chunks: totalChunks, frames: totalFrames, maxSampleTs: maxDate)
        }

        let wristDate = engine.latestDownloadedSampleTs.map { Date(timeIntervalSince1970: TimeInterval($0)) }
        recordFlightEvent(
            level: .info,
            event: "ble_backfill_up_to_date",
            detail: "context=\(context), windows=\(completedWindows)"
        )
        return .upToDate(wristTs: wristDate)
    }

    // MARK: - Clock Validation & Watchdog Waiters

    private func ensureClockValidated(
        engine: WhoopSessionEngine,
        context: String,
        isConnected: () -> Bool,
        isBonded: () -> Bool,
        onSnapshotChanged: (SessionSnapshot) -> Void
    ) async -> Bool {
        guard isConnected(), isBonded() else { return false }
        if engine.snapshot.clockValidated { return true }
        onLog("\(context): clock non validato → retry GET_CLOCK(11)...")
        engine.requestClockValidation()
        await waitForClockValidation(engine: engine)
        onSnapshotChanged(engine.snapshot)
        guard isConnected(), isBonded(), engine.snapshot.clockValidated else {
            onLog("\(context): clock ancora non validato dopo attesa, salto lettura fascia")
            return false
        }
        return true
    }

    private func waitForClockValidation(engine: WhoopSessionEngine) async {
        if engine.snapshot.clockValidated { return }
        let waiterId = UUID()
        await withTaskCancellationHandler {
            await withCheckedContinuation { (continuation: CheckedContinuation<Void, Never>) in
                if Task.isCancelled || engine.snapshot.clockValidated {
                    continuation.resume()
                    return
                }
                self.clockValidationWaiters[waiterId] = continuation
                if self.clockValidationTimeoutTask == nil {
                    self.clockValidationTimeoutTask = Task { @MainActor [weak self] in
                        do {
                            try await Task.sleep(nanoseconds: Self.clockValidationRetryTimeoutNs)
                        } catch {
                            return
                        }
                        guard let self, !self.clockValidationWaiters.isEmpty else { return }
                        self.finishPendingClockValidationWait()
                    }
                }
            }
        } onCancel: {
            Task { @MainActor [weak self] in
                guard let self else { return }
                if let cont = self.clockValidationWaiters.removeValue(forKey: waiterId) {
                    cont.resume()
                }
                if self.clockValidationWaiters.isEmpty {
                    self.clockValidationTimeoutTask?.cancel()
                    self.clockValidationTimeoutTask = nil
                }
            }
        }
    }

    private func waitForBackfillCompletion(
        engine: WhoopSessionEngine,
        onSnapshotChanged: @escaping (SessionSnapshot) -> Void
    ) async {
        lastBackfillActivityAt = Date()
        activeWaitEngine = engine
        activeWaitSnapshotHandler = onSnapshotChanged
        let waiterId = UUID()
        await withTaskCancellationHandler {
            await withCheckedContinuation { (continuation: CheckedContinuation<Void, Never>) in
                if Task.isCancelled || !engine.snapshot.isBackfilling {
                    if Task.isCancelled && engine.snapshot.isBackfilling {
                        engine.abortBackfillForBackgroundExpiration()
                        onSnapshotChanged(engine.snapshot)
                    }
                    self.activeWaitEngine = nil
                    self.activeWaitSnapshotHandler = nil
                    continuation.resume()
                    return
                }
                self.backfillWaiters[waiterId] = continuation
                self.ensureBackfillWatchdogRunning()
            }
        } onCancel: {
            Task { @MainActor [weak self] in
                guard let self else { return }
                if let eng = self.activeWaitEngine, eng.snapshot.isBackfilling {
                    eng.abortBackfillForBackgroundExpiration()
                    self.activeWaitSnapshotHandler?(eng.snapshot)
                }
                if let cont = self.backfillWaiters.removeValue(forKey: waiterId) {
                    cont.resume()
                }
                if self.backfillWaiters.isEmpty {
                    self.backfillWaitTimeoutTask?.cancel()
                    self.backfillWaitTimeoutTask = nil
                    self.activeWaitEngine = nil
                    self.activeWaitSnapshotHandler = nil
                }
            }
        }
    }

    private func ensureBackfillWatchdogRunning() {
        guard backfillWaitTimeoutTask == nil else { return }
        backfillWaitTimeoutTask = Task { @MainActor [weak self] in
            while !Task.isCancelled {
                do {
                    try await Task.sleep(nanoseconds: Self.backfillWatchdogPollNs)
                } catch {
                    return
                }
                guard let self, !self.backfillWaiters.isEmpty else { return }
                let idleSec = Date().timeIntervalSince(self.lastBackfillActivityAt)
                let threshold = self.hasReceivedBackfillActivityInWindow
                    ? Self.backfillInterChunkTimeoutSec
                    : Self.backfillInitialTimeoutSec
                if idleSec >= threshold {
                    let started = self.hasReceivedBackfillActivityInWindow
                    self.windowTimedOut = true
                    self.onLog(
                        String(
                            format: "Backfill watchdog (%.1fs idle >= %.1fs, started=%@): invio cmd 20 + cmd 97 e reset stato",
                            idleSec,
                            threshold,
                            started ? "yes" : "no"
                        )
                    )
                    self.recordFlightEvent(
                        level: .warn,
                        event: "ble_backfill_watchdog_timeout",
                        detail: String(
                            format: "idle=%.1fs, threshold=%.1fs, started=%@",
                            idleSec,
                            threshold,
                            started ? "true" : "false"
                        )
                    )
                    if let eng = self.activeWaitEngine {
                        eng.resetBackfillStateAfterTimeout()
                        self.activeWaitSnapshotHandler?(eng.snapshot)
                    }
                    self.finishPendingBackfillWait()
                    return
                }
            }
        }
    }

    // MARK: - Helpers

    private func recordFlightEvent(level: FlightLevel, event: String, detail: String? = nil) {
        let snapshot = stateSnapshotProvider()
        let recorder = flightRecorder
        Task {
            await recorder.record(
                ring: .ble,
                level: level,
                event: event,
                detail: detail,
                snapshot: snapshot
            )
        }
    }

    private static let clockTimeFormatter: DateFormatter = {
        let formatter = DateFormatter()
        formatter.calendar = Calendar(identifier: .gregorian)
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.dateFormat = "HH:mm"
        return formatter
    }()
}
