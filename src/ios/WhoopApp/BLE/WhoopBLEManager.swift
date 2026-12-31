import CoreBluetooth
import Foundation
import UIKit
import WhoopProtocol
import WhoopStore

/// Human-friendly sync state shown in the consumer Home dashboard.
enum SyncStatusPhase: Equatable, Sendable {
    case idle
    case readingStrap(received: Int)
    case uploading(uploaded: Int, total: Int)
    case recomputing
    case offlineSavedOnPhone(pending: Int)

    var isTransient: Bool {
        switch self {
        case .readingStrap, .uploading, .recomputing:
            return true
        case .idle, .offlineSavedOnPhone:
            return false
        }
    }
}

/// Entry points that can trigger the unified sync pipeline.
enum SyncTrigger: Equatable, Sendable {
    case appOpen
    case pullToRefresh
    case manualButton
    case diagnostics
    case backfillFinished

    var priority: Int {
        switch self {
        case .manualButton: return 5
        case .diagnostics: return 4
        case .pullToRefresh: return 3
        case .backfillFinished: return 2
        case .appOpen: return 1
        }
    }
}

/// Isolated high-frequency BLE & sync-progress telemetry store.
/// Views that only display daily cached metrics/baselines observe `WhoopBLEManager`
/// and are never invalidated by 0.5–1s BLE notifications or sync progress ticks.
@MainActor
final class LiveTelemetryStore: ObservableObject {
    @Published var bluetoothStateText: String = String(localized: "Initializing...")
    @Published var connectionStateText: String = String(localized: "Disconnected")
    @Published var isConnected: Bool = false
    @Published var isBonded: Bool = false
    @Published var isScanning: Bool = false
    @Published var peripheralName: String? = nil
    @Published var snapshot: SessionSnapshot = SessionSnapshot()
    @Published var pendingOutboxCount: Int = 0
    @Published var failedOutboxCount: Int = 0
    @Published var isSyncing: Bool = false
    @Published var syncStatusPhase: SyncStatusPhase = .idle
    @Published var catchUpProgressLabel: String? = nil
    @Published var lastSyncMessage: String? = nil
    @Published var logs: [String] = []

    // 3-Ring pipeline observability (updated only on ring transitions, zero WhoopBLEManager invalidation).
    @Published var chainSnapshot: PipelineChainSnapshot = PipelineChainSnapshot(
        strap: StrapRingState(
            severity: .warning,
            summary: String(localized: "Strap disconnected"),
            detail: nil,
            wristDataAt: nil,
            lastOutcome: .idle
        ),
        outbox: OutboxRingState(
            severity: .ok,
            summary: String(localized: "Queue empty"),
            detail: nil,
            pendingCount: 0,
            failedCount: 0,
            netPath: "unknown",
            backendReachable: nil,
            backendProbeMs: nil
        ),
        metrics: MetricsRingState(
            severity: .ok,
            summary: String(localized: "Local cache ready"),
            detail: nil,
            lastMetricsAt: nil,
            isRecomputing: false
        )
    )
    @Published var gattQueueDepth: Int = 0
    @Published var networkPathSummary: String = "unknown"
    @Published var backendProbeMs: Int? = nil

    func update<T: Equatable>(_ keyPath: ReferenceWritableKeyPath<LiveTelemetryStore, T>, to newValue: T) {
        if self[keyPath: keyPath] != newValue {
            self[keyPath: keyPath] = newValue
        }
    }

    func appendLog(_ line: String, maxEntries: Int = 40) {
        var next = logs
        next.insert(line, at: 0)
        if next.count > maxEntries {
            next.removeLast(next.count - maxEntries)
        }
        logs = next
    }
}

/// CoreBluetooth adapter for WHOOP 4.0 orchestrating the 3 decoupled pipeline rings:
/// - Ring 1 (`StrapLinkCoordinator`): Polso ↔ SQLite iPhone (strict FIFO `.withResponse` GATT queue,
///   2-threshold watchdog, max-1 automatic `cmd 20` recovery, multi-window catch-up)
/// - Ring 2 (`OutboxSyncActor`): SQLite iPhone → Backend (single-owner serializer, `< 2.0s` foreground
///   fast-gate, auto-flush on `NWPathMonitor` recovery)
/// - Ring 3 (`MetricsRefreshService`): Conditional `/v1/recompute` + parallel GET pulls
@MainActor
final class WhoopBLEManager: NSObject, ObservableObject, BLECommandTransport {
    // MARK: - Authoritative WHOOP 4.0 GATT UUIDs
    nonisolated static let customServiceUUID    = CBUUID(string: "61080001-8d6d-82b8-614a-1c8cb0f8dcc6")
    nonisolated static let cmdWriteCharUUID     = CBUUID(string: "61080002-8d6d-82b8-614a-1c8cb0f8dcc6")
    nonisolated static let cmdNotifyCharUUID    = CBUUID(string: "61080003-8d6d-82b8-614a-1c8cb0f8dcc6")
    nonisolated static let eventNotifyCharUUID  = CBUUID(string: "61080004-8d6d-82b8-614a-1c8cb0f8dcc6")
    nonisolated static let dataNotifyCharUUID   = CBUUID(string: "61080005-8d6d-82b8-614a-1c8cb0f8dcc6")
    nonisolated static let heartRateServiceUUID = CBUUID(string: "180D")
    nonisolated static let heartRateCharUUID    = CBUUID(string: "2A37")
    nonisolated static let batteryServiceUUID   = CBUUID(string: "180F")
    nonisolated static let batteryCharUUID      = CBUUID(string: "2A19")

    nonisolated static var restoreIdentifier: String {
        "\(Bundle.main.bundleIdentifier ?? "com.example.openstrap").ble.central"
    }
    static let savedPeripheralKey         = "whoop.savedPeripheralUUID"
    static let intentionalDisconnectKey   = "whoop.intentionalDisconnect"
    static let lastRawUploadAtKey         = "whoop.lastRawUploadAt"
    static let lastSyncCompletedAtKey     = "whoop.lastSyncCompletedAt"
    static let lastWristDataAtKey         = "whoop.lastWristDataAt"
    static let cachedBaselinesKey         = "whoop.cachedBaselines.v1"
    nonisolated static var defaultDeviceId: String { AppConfig.loadFromBundle().resolvedDeviceId }
    static let maxBackfillWindows: Int    = BackfillWindowLoopPolicy.defaultMaxWindows
    static let backgroundPiggybackBackfillIntervalSec: TimeInterval = 45 * 60
    static let bondSettlePollNs: UInt64   = 100_000_000
    static let bondSettleMaxPolls: Int    = 25
    static let batteryPollThrottleSec: TimeInterval = 300
    static let hotPathSnapshotThrottleSec: TimeInterval = 0.5

    // MARK: - Isolated High-Frequency Telemetry Store
    let telemetry = LiveTelemetryStore()

    // Forwarding accessors with equality guards — never trigger WhoopBLEManager.objectWillChange.
    private(set) var bluetoothStateText: String {
        get { telemetry.bluetoothStateText }
        set { telemetry.update(\.bluetoothStateText, to: newValue) }
    }
    private(set) var connectionStateText: String {
        get { telemetry.connectionStateText }
        set { telemetry.update(\.connectionStateText, to: newValue) }
    }
    private(set) var isConnected: Bool {
        get { telemetry.isConnected }
        set { telemetry.update(\.isConnected, to: newValue) }
    }
    private(set) var isBonded: Bool {
        get { telemetry.isBonded }
        set { telemetry.update(\.isBonded, to: newValue) }
    }
    private(set) var isScanning: Bool {
        get { telemetry.isScanning }
        set { telemetry.update(\.isScanning, to: newValue) }
    }
    private(set) var peripheralName: String? {
        get { telemetry.peripheralName }
        set { telemetry.update(\.peripheralName, to: newValue) }
    }
    private(set) var snapshot: SessionSnapshot {
        get { telemetry.snapshot }
        set { telemetry.update(\.snapshot, to: newValue) }
    }
    private(set) var pendingOutboxCount: Int {
        get { telemetry.pendingOutboxCount }
        set { telemetry.update(\.pendingOutboxCount, to: newValue) }
    }
    private(set) var failedOutboxCount: Int {
        get { telemetry.failedOutboxCount }
        set { telemetry.update(\.failedOutboxCount, to: newValue) }
    }
    private(set) var isSyncing: Bool {
        get { telemetry.isSyncing }
        set { telemetry.update(\.isSyncing, to: newValue) }
    }
    private(set) var syncStatusPhase: SyncStatusPhase {
        get { telemetry.syncStatusPhase }
        set { telemetry.update(\.syncStatusPhase, to: newValue) }
    }
    private(set) var lastSyncMessage: String? {
        get { telemetry.lastSyncMessage }
        set { telemetry.update(\.lastSyncMessage, to: newValue) }
    }
    private(set) var logs: [String] {
        get { telemetry.logs }
        set { telemetry.update(\.logs, to: newValue) }
    }

    // MARK: - Low-Frequency Published UI State (sync & manual actions only)
    @Published private(set) var cachedDays: [DailyMetricPayload] = []
    @Published private(set) var cachedBaselines: [BaselineItemPayload] = [] {
        didSet { rebuildBaselineIndex() }
    }
    @Published private(set) var recentWorkouts: [ManualWorkoutRecord] = []
    @Published private(set) var cachedProfile: CachedProfileRecord?
    @Published private(set) var lastRawUploadAt: Date?
    @Published private(set) var lastMetricsSyncAt: Date?
    @Published private(set) var lastSyncCompletedAt: Date?
    @Published private(set) var lastWristDataAt: Date?

    /// Returns `true` when an in-app live workout timer is active (`WorkoutSessionManager.isActive`).
    var isLiveWorkoutActiveProvider: (() -> Bool)?

    var activeDeviceId: String { resolvedDeviceId }
    var effectiveHrMax: Double { cachedProfile?.effectiveHrMax ?? CachedProfileRecord.defaultHrMax }
    var currentLastWrapCount: UInt32 { snapshot.lastWrapCount }

    private var shouldKeepRealtimeHRInBackground: Bool {
        let broadcastOn = (engine?.snapshot.hrBroadcastEnabled == true) || (snapshot.hrBroadcastEnabled == true)
        let workoutActive = isLiveWorkoutActiveProvider?() == true
        return broadcastOn || workoutActive
    }

    private var shouldKeepRealtimeHRStreamActive: Bool {
        UIApplication.shared.applicationState != .background || shouldKeepRealtimeHRInBackground
    }

    // MARK: - Core Components & 3-Ring Services
    let store: WhoopStore?
    let flightRecorder: FlightRecorder
    let reachabilityGate: NetworkReachabilityGate
    let outboxSyncActor: OutboxSyncActor
    let metricsRefreshService: MetricsRefreshService
    private var strapCoordinator: StrapLinkCoordinator!

    private var engine: WhoopSessionEngine?
    private let config: AppConfig
    private var resolvedDeviceId: String
    private var central: CBCentralManager!
    private var peripheral: CBPeripheral?
    private var restoredPeripheral: CBPeripheral?
    private var cmdWriteChar: CBCharacteristic?
    private static let requiredNotifyUUIDs: Set<CBUUID> = [
        cmdNotifyCharUUID,
        eventNotifyCharUUID,
        dataNotifyCharUUID,
    ]
    private var resolvedNotifyUUIDs: Set<CBUUID> = []
    private var enabledNotifyUUIDs: Set<CBUUID> = []
    private var helloHandshakeSent = false
    private var intentionalDisconnect: Bool
    private var lastBatteryPollAt: Date?
    private var lastHotPathSnapshotSyncAt: Date = .distantPast

    // Sync lifecycle & follow-up coalescing
    private var wakeAutoSyncTask: Task<Void, Never>?
    private var activeForegroundSyncWorker: Task<Void, Never>?
    private var foregroundSyncBgTaskId: UIBackgroundTaskIdentifier = .invalid
    private var isInStrapPullPhase = false
    private var isBackgroundBackfillActive = false
    private var backgroundPiggybackTask: Task<Void, Never>?
    private var backgroundPiggybackTaskId: UIBackgroundTaskIdentifier = .invalid
    private var lastCycleOffline = false
    private var needsFollowUpSync = false
    private var pendingFollowUpTrigger: SyncTrigger?
    private var pendingFollowUpForceRecovery = false
    private var pendingFollowUpSkipStrap = true

    // In-memory UI caches
    private var hrIntradayCache: [String: HrIntradayPayload] = [:]
    private var workoutSeriesCache: [String: WorkoutSeriesPayload] = [:]
    private var sleepDetailMemoryCache: [String: SleepDetailPayload] = [:]
    private var baselinesByMetric: [String: [BaselineItemPayload]] = [:]

    override init() {
        let loadedConfig = AppConfig.loadFromBundle()
        self.config = loadedConfig
        self.resolvedDeviceId = loadedConfig.resolvedDeviceId
        self.store = try? WhoopStore(path: WhoopStore.defaultDatabasePath())
        self.flightRecorder = FlightRecorder()
        self.reachabilityGate = NetworkReachabilityGate()
        self.outboxSyncActor = OutboxSyncActor(reachability: reachabilityGate)
        self.metricsRefreshService = MetricsRefreshService()
        self.intentionalDisconnect = UserDefaults.standard.bool(forKey: Self.intentionalDisconnectKey)

        let savedRawUploadTs = UserDefaults.standard.double(forKey: Self.lastRawUploadAtKey)
        self.lastRawUploadAt = savedRawUploadTs > 0 ? Date(timeIntervalSince1970: savedRawUploadTs) : nil
        let savedSyncCompletedTs = UserDefaults.standard.double(forKey: Self.lastSyncCompletedAtKey)
        self.lastSyncCompletedAt = savedSyncCompletedTs > 0 ? Date(timeIntervalSince1970: savedSyncCompletedTs) : nil
        let savedWristDataTs = UserDefaults.standard.double(forKey: Self.lastWristDataAtKey)
        self.lastWristDataAt = savedWristDataTs > 0 ? Date(timeIntervalSince1970: savedWristDataTs) : nil
        if let rawBaselines = UserDefaults.standard.data(forKey: Self.cachedBaselinesKey),
           let decodedBaselines = try? JSONDecoder().decode([BaselineItemPayload].self, from: rawBaselines) {
            self.cachedBaselines = decodedBaselines
        }
        super.init()

        rebuildBaselineIndex()

        // Wire Ring 1 (StrapLinkCoordinator)
        self.strapCoordinator = StrapLinkCoordinator(
            flightRecorder: flightRecorder,
            onLog: { [weak self] msg in
                self?.appendLog(msg)
            },
            onQueueDepthChanged: { [weak self] depth in
                self?.telemetry.update(\.gattQueueDepth, to: depth)
            },
            onCatchUpLabelChanged: { [weak self] label in
                self?.telemetry.update(\.catchUpProgressLabel, to: label)
            },
            stateSnapshotProvider: { [weak self] in
                self?.makeFlightStateSnapshot() ?? FlightStateSnapshot()
            }
        )
        self.strapCoordinator.onDispatchGattWrite = { [weak self] data in
            guard let self, let peripheral = self.peripheral, let cmdChar = self.cmdWriteChar else {
                self?.appendLog("GATT write ignorato: periferica o caratteristica non pronta")
                return false
            }
            peripheral.writeValue(data, for: cmdChar, type: .withResponse)
            return true
        }

        // Initial network path snapshot & auto-flush observer on network/tunnel recovery
        let initialPath = reachabilityGate.currentPath
        telemetry.update(\.networkPathSummary, to: initialPath.summary)
        updateChainSnapshot { chain in
            chain.strap.wristDataAt = self.lastWristDataAt
            chain.outbox.netPath = initialPath.summary
        }
        reachabilityGate.onPathBecameSatisfiedOrTunnelChanged = { [weak self] in
            Task { @MainActor [weak self] in
                self?.handleNetworkPathRestored()
            }
        }

        if let store {
            BackgroundSyncCoordinator.shared.configure(
                config: config,
                store: store,
                deviceId: resolvedDeviceId,
                outboxSyncActor: outboxSyncActor,
                flightRecorder: flightRecorder,
                onBackgroundBatchSynced: { [weak self] syncedAt in
                    Task { @MainActor in
                        self?.recordRawUploadTimestamp(syncedAt)
                        self?.refreshOutboxCounts()
                    }
                },
                onBackgroundBackfill: { [weak self] reason in
                    await self?.runBoundedBackgroundBackfill(reason: reason)
                },
                onAbortBackgroundBackfill: { [weak self] in
                    if Thread.isMainThread {
                        MainActor.assumeIsolated {
                            self?.abortBackfillForBackgroundExpiration()
                        }
                    } else {
                        Task { @MainActor [weak self] in
                            self?.abortBackfillForBackgroundExpiration()
                        }
                    }
                }
            )

            let eng = WhoopSessionEngine(
                deviceId: resolvedDeviceId,
                store: store,
                transport: nil,
                onLog: { [weak self] msg in
                    if Thread.isMainThread {
                        MainActor.assumeIsolated {
                            self?.appendLog(msg)
                        }
                    } else {
                        Task { @MainActor [weak self] in
                            self?.appendLog(msg)
                        }
                    }
                },
                onBackfillComplete: { [weak self] in
                    let complete = { @MainActor in
                        guard let self else { return }
                        self.strapCoordinator.handleBackfillCompleteSignal()
                        if !self.strapCoordinator.isRunningMultiWindowBackfill {
                            self.strapCoordinator.clearCatchUpProgress()
                            if self.shouldKeepRealtimeHRStreamActive {
                                self.engine?.ensureRealtimeHRStream()
                            }
                        }
                        if !self.isSyncing &&
                            !self.strapCoordinator.isRunningMultiWindowBackfill &&
                            !self.isBackgroundBackfillActive &&
                            UIApplication.shared.applicationState != .background {
                            Task { @MainActor [weak self] in
                                await self?.syncAll(trigger: .backfillFinished)
                            }
                        }
                    }
                    if Thread.isMainThread {
                        MainActor.assumeIsolated { complete() }
                    } else {
                        Task { @MainActor in complete() }
                    }
                }
            )
            eng.onClockValidated = { [weak self] in
                if Thread.isMainThread {
                    MainActor.assumeIsolated {
                        self?.handleClockValidated()
                    }
                } else {
                    Task { @MainActor [weak self] in
                        self?.handleClockValidated()
                    }
                }
            }
            eng.onBackfillActivity = { [weak self] in
                if Thread.isMainThread {
                    MainActor.assumeIsolated {
                        self?.strapCoordinator.recordBackfillActivity()
                    }
                } else {
                    Task { @MainActor [weak self] in
                        self?.strapCoordinator.recordBackfillActivity()
                    }
                }
            }
            eng.onHistoricalChunkCommitted = { [weak self] minTs, maxTs, endUnix in
                if Thread.isMainThread {
                    MainActor.assumeIsolated {
                        self?.handleHistoricalChunkCommitted(minSampleTs: minTs, maxSampleTs: maxTs, endUnix: endUnix)
                    }
                } else {
                    Task { @MainActor [weak self] in
                        self?.handleHistoricalChunkCommitted(minSampleTs: minTs, maxSampleTs: maxTs, endUnix: endUnix)
                    }
                }
            }
            eng.onCommandResponse = { [weak self] cmdNum, rawFrame in
                if Thread.isMainThread {
                    MainActor.assumeIsolated {
                        self?.strapCoordinator.handleCommandResponse(cmdNum: cmdNum, rawFrame: rawFrame)
                    }
                } else {
                    Task { @MainActor [weak self] in
                        self?.strapCoordinator.handleCommandResponse(cmdNum: cmdNum, rawFrame: rawFrame)
                    }
                }
            }
            eng.onSetClockSent = { [weak self, weak eng] in
                guard let eng else { return }
                let handle = { @MainActor in
                    guard let self else { return }
                    self.strapCoordinator.handleSetClockSent(
                        engine: eng,
                        isConnected: { [weak self] in self?.isConnected ?? false },
                        isBonded: { [weak self] in self?.isBonded ?? false }
                    )
                }
                if Thread.isMainThread {
                    MainActor.assumeIsolated { handle() }
                } else {
                    Task { @MainActor in handle() }
                }
            }
            eng.onSetClockAcknowledged = { [weak self, weak eng] in
                guard let eng else { return }
                let handle = { @MainActor in
                    guard let self else { return }
                    self.strapCoordinator.handleSetClockAcknowledged(
                        engine: eng,
                        isConnected: { [weak self] in self?.isConnected ?? false },
                        isBonded: { [weak self] in self?.isBonded ?? false }
                    )
                }
                if Thread.isMainThread {
                    MainActor.assumeIsolated { handle() }
                } else {
                    Task { @MainActor in handle() }
                }
            }
            eng.onClockResidualDrift = { [weak self] deviceClock, wallClock, driftSeconds in
                if Thread.isMainThread {
                    MainActor.assumeIsolated {
                        self?.strapCoordinator.handleClockResidualDrift(
                            deviceClock: deviceClock,
                            wallClock: wallClock,
                            driftSeconds: driftSeconds
                        )
                    }
                } else {
                    Task { @MainActor [weak self] in
                        self?.strapCoordinator.handleClockResidualDrift(
                            deviceClock: deviceClock,
                            wallClock: wallClock,
                            driftSeconds: driftSeconds
                        )
                    }
                }
            }
            eng.attachTransport(self)
            self.engine = eng
            self.snapshot = eng.snapshot
            refreshOutboxCounts()
            reloadLocalCache()
            updateChainSnapshot { chain in
                chain.metrics.lastMetricsAt = self.lastMetricsSyncAt
            }

            if pendingOutboxCount > 0 {
                syncStatusPhase = .offlineSavedOnPhone(pending: pendingOutboxCount)
                updateChainSnapshot { chain in
                    chain.outbox.severity = self.failedOutboxCount > 0 ? .error : .warning
                    chain.outbox.summary = "In coda su iPhone (\(self.pendingOutboxCount) batch)"
                }
                if UIApplication.shared.applicationState != .background {
                    Task { @MainActor [weak self] in
                        try? await Task.sleep(nanoseconds: 1_000_000_000)
                        guard let self, !Task.isCancelled else { return }
                        if self.pendingOutboxCount > 0,
                           !self.isSyncing,
                           UIApplication.shared.applicationState != .background {
                            await self.syncAll(trigger: .backfillFinished)
                        }
                    }
                }
            }
        } else {
            appendLog("ERROR: Could not open local WhoopStore SQLite database")
        }

        central = CBCentralManager(
            delegate: self,
            queue: .main,
            options: [CBCentralManagerOptionRestoreIdentifierKey: Self.restoreIdentifier]
        )
    }

    // MARK: - App Lifecycle & User Actions

    func registerBackgroundTasksIfNeeded() {
        BackgroundSyncCoordinator.shared.registerTasksIfNeeded()
    }

    func handleSceneBecameActive() {
        recordFlightEvent(ring: .lifecycle, level: .info, event: "scene_became_active")

        if backgroundPiggybackTask != nil {
            backgroundPiggybackTask?.cancel()
            backgroundPiggybackTask = nil
            isBackgroundBackfillActive = false
            endBackgroundPiggybackTask()
        }

        if !isConnected && !isScanning && !intentionalDisconnect && central.state == .poweredOn {
            scanAndConnect()
        }

        // Throttled GET_BATTERY_LEVEL (cmd 26, >= 5 min) and deterministic realtime HR re-enable (cmd 3).
        if isBonded {
            if !snapshot.isBackfilling {
                engine?.ensureRealtimeHRStream()
            }
            let batteryPollDue = lastBatteryPollAt.map {
                Date().timeIntervalSince($0) >= Self.batteryPollThrottleSec
            } ?? true
            if batteryPollDue {
                lastBatteryPollAt = Date()
                engine?.requestBatteryLevel()
            }
        }

        wakeAutoSyncTask?.cancel()
        wakeAutoSyncTask = Task { @MainActor [weak self] in
            guard let self, !Task.isCancelled else { return }
            await self.syncAll(trigger: .appOpen)
        }
    }

    func handleSceneEnteredBackground() {
        wakeAutoSyncTask?.cancel()
        wakeAutoSyncTask = nil

        // Pause 1 Hz proprietary `REALTIME_DATA` (`cmd 3` = `[0x00]`, `withResponse: true`) overnight
        // ONLY when neither Hevy HR Broadcast (`0x180D`) nor an in-app live workout is active.
        if isBonded {
            if !shouldKeepRealtimeHRInBackground {
                engine?.pauseRealtimeHRStream()
                appendLog("Background: realtime HR (cmd 3) messo in pausa (hrBroadcast=OFF, workout=idle)")
            } else {
                appendLog("Background: realtime HR (cmd 3) mantenuto attivo (hrBroadcast/workout attivo)")
            }
        }

        recordFlightEvent(ring: .lifecycle, level: .info, event: "scene_entered_background", immediateFlush: true)
        BackgroundSyncCoordinator.shared.scheduleNextTasks(hasPendingOutbox: pendingOutboxCount > 0)
    }

    func scanAndConnect() {
        setIntentionalDisconnect(false)
        guard central.state == .poweredOn else {
            appendLog("Bluetooth non pronto (\(bluetoothStateText))")
            return
        }
        guard !isConnected, !isScanning else { return }

        // 1. Try restoring or reconnecting previously paired peripheral UUID first
        if let saved = UserDefaults.standard.string(forKey: Self.savedPeripheralKey),
           let uuid = UUID(uuidString: saved),
           let known = central.retrievePeripherals(withIdentifiers: [uuid]).first {
            appendLog("Riconnessione al WHOOP salvato (\(known.name ?? saved.prefix(8).description))...")
            connect(to: known)
            return
        }

        // 2. Check already-connected peripherals exposing WHOOP or standard HR service
        let connected = central.retrieveConnectedPeripherals(withServices: [Self.customServiceUUID, Self.heartRateServiceUUID])
        if let match = connected.first(where: { Self.isTargetWhoop($0.name) }) ?? connected.first {
            appendLog("Trovato WHOOP già connesso a iOS: \(match.name ?? "WHOOP")")
            connect(to: match)
            return
        }

        // 3. Active BLE scan
        isScanning = true
        connectionStateText = String(localized: "Scanning for strap...")
        appendLog("BLE scan started...")
        central.scanForPeripherals(
            withServices: [Self.customServiceUUID, Self.heartRateServiceUUID],
            options: [CBCentralManagerScanOptionAllowDuplicatesKey: false]
        )
    }

    func disconnect() {
        setIntentionalDisconnect(true)
        isScanning = false
        central.stopScan()
        if let peripheral {
            central.cancelPeripheralConnection(peripheral)
        }
        connectionStateText = String(localized: "Disconnected")
    }

    func setHRBroadcast(_ enabled: Bool) {
        guard isBonded else {
            appendLog("HR Broadcast richiede connessione bonded attiva")
            return
        }
        engine?.setHRBroadcast(enabled)
        syncSnapshot()
    }

    func triggerBackfill() {
        guard isBonded else {
            appendLog("Backfill richiede connessione bonded attiva")
            return
        }
        Task { @MainActor [weak self] in
            await self?.syncAll(trigger: .manualButton)
        }
    }

    func backfillAndSyncNow() async {
        await syncAll(trigger: .manualButton)
    }

    func syncOutboxNow() async {
        await syncAll(trigger: .backfillFinished)
    }

    func refreshMetricsNow() async {
        await syncAll(trigger: .backfillFinished)
    }

    func deleteManualWorkout(workoutId: String) {
        guard let store else { return }
        do {
            try store.markManualWorkoutDeleted(workoutId: workoutId)
        } catch {
            appendLog("Errore eliminazione workout \(workoutId): \(error.localizedDescription)")
        }
        reloadLocalCache()

        if isSyncing {
            recordFollowUpTrigger(.backfillFinished, forceRecovery: false, skipStrapPull: true)
        } else {
            Task {
                await self.syncAll(trigger: .backfillFinished)
            }
        }
    }

    // MARK: - New Public Wave 2C Actions (Device / Diagnostics)

    /// Executes the context-aware action recommended by `telemetry.chainSnapshot.recommendedAction`:
    /// - `.syncNow`: full 3-ring sync (`.manualButton`)
    /// - `.recoverStrap`: full 3-ring sync with forced `cmd 20` abort before window 1
    /// - `.retryUpload`: Ring 2 + Ring 3 flush without waiting for the strap
    /// - `.working`: no-op
    func performContextualSyncAction() async {
        switch telemetry.chainSnapshot.recommendedAction {
        case .working:
            return
        case .syncNow:
            await syncAll(trigger: .manualButton, forceStrapRecovery: false)
        case .recoverStrap:
            await syncAll(trigger: .manualButton, forceStrapRecovery: true)
        case .retryUpload:
            await runSerializedSync(trigger: .manualButton, forceStrapRecovery: false, skipStrapPull: true)
        }
    }

    /// Releases genuinely quarantined `raw_outbox` batches and triggers a Ring 2 + Ring 3 flush.
    func retryFailedOutboxBatches() async {
        guard let store else { return }
        let retried = (try? store.retryFailedRawBatches()) ?? 0
        appendLog("Riprova batch in quarantena: \(retried) batch rimessi in coda")
        recordFlightEvent(
            ring: .outbox,
            level: .info,
            event: "outbox_retry_failed_batches",
            detail: "retried=\(retried)",
            immediateFlush: true
        )
        refreshOutboxCounts()
        updateChainSnapshot { chain in
            chain.outbox.pendingCount = self.pendingOutboxCount
            chain.outbox.failedCount = self.failedOutboxCount
            if self.failedOutboxCount == 0 && self.pendingOutboxCount > 0 {
                chain.outbox.severity = .warning
                chain.outbox.summary = "Pronti \(self.pendingOutboxCount) batch per il reinvio"
            }
        }
        await runSerializedSync(trigger: .manualButton, forceStrapRecovery: false, skipStrapPull: true)
    }

    /// Returns the most recent persisted FlightRecorder events (newest first) for the Diagnostics UI.
    func recentFlightEvents(limit: Int = 80) async -> [FlightEventRecord] {
        await flightRecorder.recentEvents(limit: limit)
    }

    /// Exports up to `limit` FlightRecorder events as chronological JSONL into a temporary file
    /// ready for SwiftUI `ShareLink`.
    func exportFlightRecorderJSONL(limit: Int = 1000) async -> URL? {
        let data = await flightRecorder.exportJSONL(limit: limit)
        let url = FileManager.default.temporaryDirectory
            .appendingPathComponent("whoop-flight-recorder.jsonl")
        do {
            try data.write(to: url, options: .atomic)
            return url
        } catch {
            appendLog("Errore export FlightRecorder JSONL: \(error.localizedDescription)")
            return nil
        }
    }

    // MARK: - Consumer-Facing Sync Status Helpers

    /// Active phase label shown in Home and DeviceControlSheet while a sync is running.
    var activeSyncPhaseLabel: String? {
        guard isSyncing || snapshot.isBackfilling else { return nil }
        switch syncStatusPhase {
        case .readingStrap:
            return telemetry.catchUpProgressLabel ?? "Lettura dalla fascia..."
        case .uploading:
            return "Invio dati..."
        case .recomputing:
            return "Aggiornamento metriche..."
        case .idle, .offlineSavedOnPhone:
            if snapshot.isBackfilling {
                return telemetry.catchUpProgressLabel ?? "Lettura dalla fascia..."
            }
            return "Invio dati..."
        }
    }

    /// One honest human-readable status/timestamp for consumer daily views, anchored to `lastWristDataAt`.
    var humanSyncStatusText: String {
        if let active = activeSyncPhaseLabel {
            return active
        }
        let pending: Int
        if case .offlineSavedOnPhone(let phasePending) = syncStatusPhase {
            pending = max(phasePending, pendingOutboxCount)
        } else {
            pending = pendingOutboxCount
        }
        if pending > 0 {
            if lastWristDataAt != nil {
                return "Offline · \(Self.formatWristDataStatus(lastWristDataAt))"
            }
            return "Offline · dati salvati su iPhone"
        }
        return Self.formatWristDataStatus(lastWristDataAt)
    }

    /// Formats `lastWristDataAt` honestly as `"Dati polso: HH:mm"` (today), `"Dati polso: dd/MM HH:mm"` (older day),
    /// or `"Dati polso: —"` when no wrist HR timestamp is known yet.
    static func formatWristDataStatus(_ date: Date?, now: Date = Date(), calendar: Calendar = .current) -> String {
        guard let date else { return "Dati polso: —" }
        if calendar.isDate(date, inSameDayAs: now) {
            return "Dati polso: \(clockTimeFormatter.string(from: date))"
        }
        return "Dati polso: \(dayMonthClockFormatter.string(from: date))"
    }

    private static let clockTimeFormatter: DateFormatter = {
        let formatter = DateFormatter()
        formatter.calendar = Calendar(identifier: .gregorian)
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.dateFormat = "HH:mm"
        return formatter
    }()

    private static let dayMonthClockFormatter: DateFormatter = {
        let formatter = DateFormatter()
        formatter.calendar = Calendar(identifier: .gregorian)
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.dateFormat = "dd/MM HH:mm"
        return formatter
    }()

    func reloadLocalCache() {
        guard let store else { return }
        recentWorkouts = (try? store.recentManualWorkouts(limit: 20)) ?? []

        let pendingDeletedIds = Set(
            ((try? store.pendingManualWorkoutDeletions(limit: 100)) ?? []).map(\.workoutId)
        )
        let records = (try? store.cachedDailyMetrics(deviceId: activeDeviceId, limit: 14)) ?? []
        var payloads = records.compactMap { $0.decodedPayload() }
        if !pendingDeletedIds.isEmpty {
            payloads = payloads.map { day in
                var copy = day
                copy.workouts.removeAll { pendingDeletedIds.contains($0.workoutId) }
                return copy
            }
        }
        cachedDays = payloads
        hrIntradayCache.removeAll()
        sleepDetailMemoryCache.removeAll()
        cachedProfile = try? store.loadCachedProfile(deviceId: activeDeviceId)
        if lastMetricsSyncAt == nil, let latestUpdatedAt = records.map(\.updatedAt).max() {
            lastMetricsSyncAt = Date(timeIntervalSince1970: latestUpdatedAt)
        }
    }

    /// Loads cached 30-second sleep detail for offline viewing (O(1) memory cache backed by GRDB).
    func loadCachedSleepDetail(day: String) -> SleepDetailPayload? {
        if let cached = sleepDetailMemoryCache[day] {
            return cached
        }
        guard let store,
              let decoded = (try? store.loadCachedSleepDetail(deviceId: activeDeviceId, day: day))?.decodedPayload() else {
            return nil
        }
        sleepDetailMemoryCache[day] = decoded
        return decoded
    }

    /// Refreshes 30-second sleep detail from `/v1/sleep/detail`, persists into GRDB cache (latest 7 nights),
    /// and falls back cleanly to the cached copy when offline.
    func refreshSleepDetail(day: String) async -> SleepDetailPayload? {
        let client = BackendClient(config: config)
        do {
            let detail = try await client.fetchSleepDetail(deviceId: activeDeviceId, day: day)
            sleepDetailMemoryCache[day] = detail
            if let store,
               let record = try? CachedSleepDetailRecord(
                   deviceId: activeDeviceId,
                   day: day,
                   payload: detail,
                   updatedAt: Date().timeIntervalSince1970
               ) {
                try? store.saveCachedSleepDetail(record, keepLatest: 7)
            }
            return detail
        } catch {
            return loadCachedSleepDetail(day: day)
        }
    }

    /// Refreshes personal EWMA ± MAD baselines from `/v1/metrics/baselines` and caches them locally for offline use.
    @discardableResult
    func refreshBaselines(limit: Int = 30) async -> [BaselineItemPayload] {
        let client = BackendClient(config: config)
        do {
            let response = try await client.fetchBaselines(deviceId: activeDeviceId, limit: limit)
            cachedBaselines = response.items
            if let encoded = try? JSONEncoder().encode(response.items) {
                UserDefaults.standard.set(encoded, forKey: Self.cachedBaselinesKey)
            }
            return response.items
        } catch {
            return cachedBaselines
        }
    }

    /// Returns in-memory cached intraday HR for `day` if available.
    func cachedHrIntraday(day: String) -> HrIntradayPayload? {
        hrIntradayCache[day]
    }

    /// Fetches 24h intraday HR curve from `/v1/metrics/hr-intraday` with fast offline fallback.
    func fetchHrIntraday(day: String, bucketMin: Int = 5) async -> HrIntradayPayload? {
        let client = BackendClient(config: config)
        do {
            let payload = try await client.fetchHrIntraday(
                deviceId: activeDeviceId,
                day: day,
                bucketMin: bucketMin
            )
            hrIntradayCache[day] = payload
            return payload
        } catch {
            return hrIntradayCache[day]
        }
    }

    /// Returns in-memory cached 1Hz workout HR series if available.
    func cachedWorkoutSeries(workoutId: String) -> WorkoutSeriesPayload? {
        workoutSeriesCache[workoutId]
    }

    /// Fetches 1Hz workout HR waveform + enriched summary from `/v1/workouts/{id}/series`.
    func fetchWorkoutSeries(workoutId: String) async -> WorkoutSeriesPayload? {
        let client = BackendClient(config: config)
        do {
            let payload = try await client.fetchWorkoutSeries(
                workoutId: workoutId,
                deviceId: activeDeviceId
            )
            workoutSeriesCache[workoutId] = payload
            return payload
        } catch {
            return workoutSeriesCache[workoutId]
        }
    }

    private func rebuildBaselineIndex() {
        var grouped: [String: [BaselineItemPayload]] = [:]
        for item in cachedBaselines {
            grouped[item.metricId, default: []].append(item)
        }
        for key in grouped.keys {
            grouped[key]?.sort { $0.day > $1.day }
        }
        baselinesByMetric = grouped
    }

    /// Finds the personal baseline for `metricId` on `day` (or nearest prior cached day)
    /// using the pre-sorted `baselinesByMetric` index (zero allocations/sorting on `body`).
    func baseline(for metricId: String, day: String) -> BaselineItemPayload? {
        guard let sorted = baselinesByMetric[metricId], !sorted.isEmpty else {
            return nil
        }
        if let exactOrPrior = sorted.first(where: { $0.day <= day }) {
            return exactOrPrior
        }
        return sorted.first
    }

    /// Evaluates how many of the 4 core Health Monitor biometrics (RHR, HRV, Resp Rate, Skin Temp)
    /// are currently within the user's personal EWMA ± MAD range for `day`.
    func healthRangeSummary(for day: DailyMetricPayload) -> (inRange: Int, total: Int) {
        var inRange = 0
        var total = 0

        if let rhr = day.restingHr,
           let base = baseline(for: "rhr", day: day.day),
           base.confidence != "calibrating",
           let mean = base.ewmaMean {
            let sigma = max(1.5, base.madSigma ?? 1.5)
            total += 1
            if abs(rhr - mean) <= 1.5 * sigma {
                inRange += 1
            }
        }

        let lnVal: Double? = day.lnRmssd ?? day.avgHrv.flatMap { $0 > 0 ? log($0) : nil }
        if let lnVal,
           let base = baseline(for: "ln_rmssd", day: day.day),
           base.confidence != "calibrating",
           let mean = base.ewmaMean {
            let sigma = max(0.08, base.madSigma ?? 0.08)
            total += 1
            if abs(lnVal - mean) <= 1.5 * sigma {
                inRange += 1
            }
        }

        if let rr = day.respRateBpm,
           let base = baseline(for: "resp_rate", day: day.day),
           base.confidence != "calibrating",
           let mean = base.ewmaMean {
            let sigma = max(0.5, base.madSigma ?? 0.5)
            total += 1
            if abs(rr - mean) <= 1.5 * sigma {
                inRange += 1
            }
        }

        if let skinZ = day.skinTempDevZ {
            let base = baseline(for: "skin_temp", day: day.day)
            if base == nil || base?.confidence != "calibrating" {
                total += 1
                if abs(skinZ) <= 1.5 {
                    inRange += 1
                }
            }
        }

        return (inRange, total)
    }

    // MARK: - BLECommandTransport (Strict FIFO `.withResponse` via StrapLinkCoordinator)

    nonisolated func send(_ command: WhoopCommand, payload: [UInt8], withResponse: Bool) {
        // Ignore `withResponse: false` bypasses: ALL cmdWriteChar writes strictly pass through
        // `GattCommandQueue` with `.withResponse`.
        if Thread.isMainThread {
            MainActor.assumeIsolated {
                self.writeCommandOnMain(command, payload: payload)
            }
        } else {
            Task { @MainActor in
                self.writeCommandOnMain(command, payload: payload)
            }
        }
    }

    private func writeCommandOnMain(_ command: WhoopCommand, payload: [UInt8]) {
        guard peripheral != nil, cmdWriteChar != nil else {
            appendLog("send(cmd=\(command.rawValue)) ignorato: non connesso")
            return
        }
        strapCoordinator.enqueueCommand(command, payload: payload)
    }

    // MARK: - 3-Ring Unified Sync Pipeline

    /// Single serialized entry point for the 3-Ring iOS sync pipeline:
    /// - Ring 1 (`StrapLinkCoordinator`): Polso → SQLite iPhone (100% offline-safe)
    /// - Ring 2 (`OutboxSyncActor`): SQLite iPhone → Backend (single-owner, `< 2.0s` foreground fast-gate)
    /// - Ring 3 (`MetricsRefreshService`): Conditional `/v1/recompute` + parallel GET pulls
    ///
    /// Protected by a bounded `beginBackgroundTask` + deterministic cancellation cleanup so locking
    /// the screen mid-sync can NEVER leave `isSyncing` stuck at `true`, and always flushes
    /// `FlightRecorder` before ending the background task.
    func syncAll(trigger: SyncTrigger, forceStrapRecovery: Bool = false) async {
        await runSerializedSync(
            trigger: trigger,
            forceStrapRecovery: forceStrapRecovery,
            skipStrapPull: trigger == .backfillFinished
        )
    }

    private func runSerializedSync(
        trigger: SyncTrigger,
        forceStrapRecovery: Bool,
        skipStrapPull: Bool
    ) async {
        if isSyncing {
            recordFollowUpTrigger(
                trigger,
                forceRecovery: forceStrapRecovery,
                skipStrapPull: skipStrapPull
            )
            return
        }
        guard let store else { return }

        isSyncing = true
        var currentTrigger = trigger
        var currentForceRecovery = forceStrapRecovery
        var currentSkipStrap = skipStrapPull

        let bgId = UIApplication.shared.beginBackgroundTask(withName: "whoop.fg.sync") { [weak self] in
            let handleExpiry = { @MainActor in
                guard let self else { return }
                self.appendLog("Foreground sync background budget expiring → abort BLE backfill, flush FlightRecorder & cancel HTTP")
                self.recordFlightEvent(
                    ring: .lifecycle,
                    level: .warn,
                    event: "fg_sync_bg_task_expiring",
                    immediateFlush: true
                )
                self.abortBackfillForBackgroundExpiration()
                self.strapCoordinator.finishPendingClockValidationWait()
                self.activeForegroundSyncWorker?.cancel()
            }
            if Thread.isMainThread {
                MainActor.assumeIsolated { handleExpiry() }
            } else {
                Task { @MainActor in handleExpiry() }
            }
        }
        foregroundSyncBgTaskId = bgId

        let worker = Task { @MainActor [weak self] in
            guard let self else { return }
            repeat {
                if Task.isCancelled { break }
                self.needsFollowUpSync = false
                await self.runUnifiedSyncCycle(
                    trigger: currentTrigger,
                    forceStrapRecovery: currentForceRecovery,
                    skipStrapPull: currentSkipStrap,
                    store: store
                )
                if Task.isCancelled { break }
                if self.needsFollowUpSync {
                    currentTrigger = self.pendingFollowUpTrigger ?? currentTrigger
                    currentForceRecovery = self.pendingFollowUpForceRecovery
                    currentSkipStrap = self.pendingFollowUpSkipStrap
                    self.pendingFollowUpTrigger = nil
                    self.pendingFollowUpForceRecovery = false
                    self.pendingFollowUpSkipStrap = true
                }
            } while self.needsFollowUpSync && !Task.isCancelled
        }
        activeForegroundSyncWorker = worker
        await worker.value

        // Deterministic cleanup before ending the background task.
        activeForegroundSyncWorker?.cancel()
        activeForegroundSyncWorker = nil
        isInStrapPullPhase = false
        strapCoordinator.clearCatchUpProgress()
        strapCoordinator.finishPendingBackfillWait()
        strapCoordinator.finishPendingClockValidationWait()
        isSyncing = false

        refreshOutboxCounts()
        if UIApplication.shared.applicationState == .background && pendingOutboxCount > 0 {
            let actor = outboxSyncActor
            Task {
                await actor.enqueueBackgroundOutboxDrain(coordinator: BackgroundSyncCoordinator.shared)
            }
        }
        if syncStatusPhase.isTransient {
            if lastCycleOffline || pendingOutboxCount > 0 {
                syncStatusPhase = .offlineSavedOnPhone(pending: pendingOutboxCount)
            } else {
                syncStatusPhase = .idle
            }
        }
        needsFollowUpSync = false
        pendingFollowUpTrigger = nil
        pendingFollowUpForceRecovery = false
        pendingFollowUpSkipStrap = true

        // Flush buffered flight-recorder events to SQLite before releasing iOS background execution budget.
        await flightRecorder.flushNow()
        endForegroundSyncBackgroundTask()
    }

    private func endForegroundSyncBackgroundTask() {
        guard foregroundSyncBgTaskId != .invalid else { return }
        let id = foregroundSyncBgTaskId
        foregroundSyncBgTaskId = .invalid
        UIApplication.shared.endBackgroundTask(id)
    }

    private func runUnifiedSyncCycle(
        trigger: SyncTrigger,
        forceStrapRecovery: Bool,
        skipStrapPull: Bool,
        store: WhoopStore
    ) async {
        lastCycleOffline = false
        recordFlightEvent(
            ring: .lifecycle,
            level: .info,
            event: "sync_cycle_start",
            detail: "trigger=\(String(describing: trigger)), forceRecovery=\(forceStrapRecovery), skipStrap=\(skipStrapPull)"
        )

        // MARK: RING 1 — Polso ↔ SQLite iPhone (100% offline-safe)
        var strapOutcome: StrapPullOutcome = .idle
        if !skipStrapPull {
            isInStrapPullPhase = true
            strapOutcome = await runRing1StrapPull(
                trigger: trigger,
                forceStrapRecovery: forceStrapRecovery
            )
            isInStrapPullPhase = false
            applyStrapOutcomeToChain(strapOutcome)
        } else {
            refreshOutboxCounts()
        }

        if Task.isCancelled { return }

        let strapFailedWatchdog: Bool = {
            if case .failedWatchdog = strapOutcome { return true }
            return false
        }()

        // MARK: RING 2 — SQLite iPhone → Backend (Single-Owner + < 2.0s Fast-Gate)
        refreshOutboxCounts()
        let pathBeforeUpload = reachabilityGate.currentPath
        telemetry.update(\.networkPathSummary, to: pathBeforeUpload.summary)
        let initialOutboxCount = pendingOutboxCount

        updateChainSnapshot { chain in
            chain.outbox = OutboxRingState(
                severity: .working,
                summary: initialOutboxCount > 0 ? "Invio \(initialOutboxCount) batch al server…" : "Verifica connessione server…",
                detail: nil,
                pendingCount: initialOutboxCount,
                failedCount: self.failedOutboxCount,
                netPath: pathBeforeUpload.summary,
                backendReachable: chain.outbox.backendReachable,
                backendProbeMs: chain.outbox.backendProbeMs
            )
        }

        if initialOutboxCount > 0 {
            syncStatusPhase = .uploading(uploaded: 0, total: max(1, initialOutboxCount))
        } else {
            syncStatusPhase = .recomputing
        }

        let outboxOutcome = await outboxSyncActor.flushOutboxForeground(
            config: config,
            store: store,
            deviceId: activeDeviceId,
            onProgress: { [weak self] uploaded, remaining in
                await self?.handleOutboxProgress(uploaded: uploaded, remaining: remaining)
            }
        )

        let pathAfterUpload = reachabilityGate.currentPath
        telemetry.update(\.networkPathSummary, to: pathAfterUpload.summary)
        if let probeMs = outboxOutcome.probeLatencyMs {
            telemetry.update(\.backendProbeMs, to: probeMs)
        }

        refreshOutboxCounts()
        if let rawAt = outboxOutcome.rawUploadSucceededAt {
            recordRawUploadTimestamp(rawAt)
        }

        if outboxOutcome.wasCancelled || Task.isCancelled {
            restoreIdleRingStatesAfterCancel()
            return
        }

        // Fast offline exit (< 2.0s): never touch Ring 3 when Tailscale/Backend is unreachable.
        if outboxOutcome.backendUnreachable {
            lastCycleOffline = true
            let reason = outboxOutcome.offlineReason ?? outboxOutcome.lastError ?? String(localized: "Server unreachable")
            let offlineSummary = pendingOutboxCount > 0
                ? "Salvato su iPhone (offline)"
                : "Server non raggiungibile"

            updateChainSnapshot { chain in
                chain.outbox = OutboxRingState(
                    severity: self.failedOutboxCount > 0 ? .error : .warning,
                    summary: offlineSummary,
                    detail: reason,
                    pendingCount: self.pendingOutboxCount,
                    failedCount: self.failedOutboxCount,
                    netPath: pathAfterUpload.summary,
                    backendReachable: false,
                    backendProbeMs: outboxOutcome.probeLatencyMs
                )
                chain.metrics = MetricsRingState(
                    severity: .warning,
                    summary: "In attesa del server",
                    detail: reason,
                    lastMetricsAt: self.lastMetricsSyncAt,
                    isRecomputing: false
                )
            }

            syncStatusPhase = .offlineSavedOnPhone(pending: pendingOutboxCount)
            if strapFailedWatchdog {
                lastSyncMessage = "Fascia non risponde · \(offlineSummary)"
            } else if pendingOutboxCount > 0 {
                lastSyncMessage = "Salvato su iPhone (offline) · \(pendingOutboxCount) batch in coda"
            } else {
                lastSyncMessage = "Server non raggiungibile (\(reason))"
            }
            appendLog(lastSyncMessage ?? "Offline")
            recordFlightEvent(
                ring: .outbox,
                level: .info,
                event: "outbox_offline_fast_exit",
                detail: "reason=\(reason), pending=\(pendingOutboxCount), net=\(pathAfterUpload.summary)"
            )
            return
        }

        // Ring 2 succeeded (online).
        let outboxSeverity: RingSeverity = {
            if failedOutboxCount > 0 { return .error }
            if outboxOutcome.transientSkipped > 0 || pendingOutboxCount > 0 { return .warning }
            return .ok
        }()
        let outboxSummary: String = {
            if failedOutboxCount > 0 {
                return "\(failedOutboxCount) batch in quarantena"
            }
            if outboxOutcome.rawBatchesSynced > 0 {
                return "Inviati \(outboxOutcome.rawBatchesSynced) batch"
            }
            if outboxOutcome.workoutsSynced > 0 || outboxOutcome.workoutsDeleted > 0 {
                return "Workout sincronizzati"
            }
            return "Tutto inviato"
        }()

        updateChainSnapshot { chain in
            chain.outbox = OutboxRingState(
                severity: outboxSeverity,
                summary: outboxSummary,
                detail: outboxOutcome.lastError,
                pendingCount: self.pendingOutboxCount,
                failedCount: self.failedOutboxCount,
                netPath: pathAfterUpload.summary,
                backendReachable: true,
                backendProbeMs: outboxOutcome.probeLatencyMs ?? self.telemetry.backendProbeMs
            )
        }

        recordFlightEvent(
            ring: .outbox,
            level: outboxSeverity == .error ? .warn : .info,
            event: "outbox_flush_done",
            detail: "raw=\(outboxOutcome.rawBatchesSynced), hist=\(outboxOutcome.histBatchesSynced), wk=\(outboxOutcome.workoutsSynced), del=\(outboxOutcome.workoutsDeleted), pedoPos=\(outboxOutcome.pedometerPositiveStepsUpserted), failed=\(failedOutboxCount), probeMs=\(outboxOutcome.probeLatencyMs.map(String.init) ?? "-")"
        )

        // MARK: RING 3 — Conditional Recompute + Parallel GET Pulls
        let shouldRecompute =
            outboxOutcome.histBatchesSynced > 0 ||
            outboxOutcome.workoutsSynced > 0 ||
            outboxOutcome.workoutsDeleted > 0 ||
            outboxOutcome.pedometerPositiveStepsUpserted

        syncStatusPhase = .recomputing
        updateChainSnapshot { chain in
            chain.metrics = MetricsRingState(
                severity: .working,
                summary: shouldRecompute ? "Ricalcolo metriche…" : "Aggiornamento metriche…",
                detail: nil,
                lastMetricsAt: self.lastMetricsSyncAt,
                isRecomputing: shouldRecompute
            )
        }

        let metricsOutcome = await metricsRefreshService.refreshMetrics(
            config: config,
            store: store,
            deviceId: activeDeviceId,
            shouldRecompute: shouldRecompute,
            minWallClockRef: outboxOutcome.minWallClockRef,
            onRecomputing: { [weak self] in
                await MainActor.run {
                    self?.syncStatusPhase = .recomputing
                    self?.updateChainSnapshot { chain in
                        chain.metrics.isRecomputing = true
                        chain.metrics.summary = "Ricalcolo metriche…"
                    }
                }
            }
        )

        reloadLocalCache()

        if let metricsAt = metricsOutcome.metricsSyncedAt {
            lastMetricsSyncAt = metricsAt
        }
        if let wristAt = metricsOutcome.latestWristDataAt {
            recordWristDataTimestamp(wristAt, onlyIfNewer: pendingOutboxCount > 0)
        }

        if metricsOutcome.wasCancelled || Task.isCancelled {
            restoreIdleRingStatesAfterCancel()
            return
        }

        // Update Ring 3 state honestly (never touching Ring 1's error state if strap failed!)
        if metricsOutcome.backendUnreachable {
            lastCycleOffline = true
            updateChainSnapshot { chain in
                chain.metrics = MetricsRingState(
                    severity: .warning,
                    summary: "Server non raggiungibile",
                    detail: metricsOutcome.lastError,
                    lastMetricsAt: self.lastMetricsSyncAt,
                    isRecomputing: false
                )
            }
        } else if let err = metricsOutcome.lastError {
            updateChainSnapshot { chain in
                chain.metrics = MetricsRingState(
                    severity: .error,
                    summary: "Errore aggiornamento metriche",
                    detail: err,
                    lastMetricsAt: self.lastMetricsSyncAt,
                    isRecomputing: false
                )
            }
        } else {
            updateChainSnapshot { chain in
                chain.metrics = MetricsRingState(
                    severity: .ok,
                    summary: "Metriche aggiornate (\(metricsOutcome.metricsRefreshed)g)",
                    detail: nil,
                    lastMetricsAt: self.lastMetricsSyncAt,
                    isRecomputing: false
                )
                chain.strap.wristDataAt = self.lastWristDataAt
            }
        }

        recordFlightEvent(
            ring: .metrics,
            level: metricsOutcome.lastError == nil ? .info : .warn,
            event: "metrics_refresh_done",
            detail: "recompute=\(metricsOutcome.recomputeAttempted)/\(metricsOutcome.recomputeSucceeded), days=\(metricsOutcome.metricsRefreshed), unreachable=\(metricsOutcome.backendUnreachable)"
        )

        // Honest final sync message — NEVER claim "Sync OK" if strap watchdog failed!
        let totalFailed = outboxOutcome.failedCount + (metricsOutcome.lastError != nil ? 1 : 0)
        if strapFailedWatchdog {
            lastSyncMessage = "Fascia non risponde — tocca Sblocca e riprova"
            appendLog(lastSyncMessage ?? "Fascia non risponde")
        } else if metricsOutcome.backendUnreachable {
            lastSyncMessage = "Offline durante aggiornamento metriche"
            appendLog(lastSyncMessage ?? "Offline metriche")
        } else if totalFailed > 0 {
            let err = metricsOutcome.lastError ?? outboxOutcome.lastError ?? "-"
            lastSyncMessage = "Sync parziale (\(outboxOutcome.rawBatchesSynced) OK, \(totalFailed) err): \(err)"
            appendLog(lastSyncMessage ?? "Sync parziale")
        } else {
            let completedAt = Date()
            lastSyncCompletedAt = completedAt
            UserDefaults.standard.set(completedAt.timeIntervalSince1970, forKey: Self.lastSyncCompletedAtKey)
            lastSyncMessage = "Sync OK: \(outboxOutcome.rawBatchesSynced) batch raw, \(outboxOutcome.workoutsSynced) workout, \(outboxOutcome.workoutsDeleted) eliminati, \(metricsOutcome.metricsRefreshed) giorni"
            appendLog(lastSyncMessage ?? "Sync terminato")
        }

        if lastCycleOffline || pendingOutboxCount > 0 {
            syncStatusPhase = .offlineSavedOnPhone(pending: pendingOutboxCount)
        } else {
            syncStatusPhase = .idle
        }

        // Passive fail-silent FlightRecorder diagnostics upload (lowest priority, never affects sync state).
        if !metricsOutcome.backendUnreachable && !outboxOutcome.backendUnreachable && !Task.isCancelled {
            let cfg = config
            let recorder = flightRecorder
            let devId = activeDeviceId
            let actor = outboxSyncActor
            Task.detached(priority: .utility) {
                await actor.flushDiagnosticsSilently(
                    config: cfg,
                    flightRecorder: recorder,
                    deviceId: devId
                )
            }
        }
    }

    private func runRing1StrapPull(
        trigger: SyncTrigger,
        forceStrapRecovery: Bool
    ) async -> StrapPullOutcome {
        guard let engine else { return .notConnected }
        guard isConnected else { return .notConnected }

        if isConnected && !isBonded {
            var polls = 0
            while isConnected && !isBonded && polls < Self.bondSettleMaxPolls && !Task.isCancelled {
                polls += 1
                try? await Task.sleep(nanoseconds: Self.bondSettlePollNs)
            }
        }
        guard !Task.isCancelled else { return .cancelled }
        guard isConnected, isBonded else { return .notConnected }

        syncStatusPhase = .readingStrap(received: snapshot.chunksPersistedThisSession)
        updateChainSnapshot { chain in
            chain.strap = StrapRingState(
                severity: .working,
                summary: forceStrapRecovery ? "Sblocco e lettura fascia…" : "Lettura dalla fascia…",
                detail: nil,
                wristDataAt: self.lastWristDataAt,
                lastOutcome: chain.strap.lastOutcome
            )
        }

        let outcome = await strapCoordinator.pullFromStrap(
            engine: engine,
            maxWindows: Self.maxBackfillWindows,
            context: "fg-\(String(describing: trigger))",
            forceAbortFirst: forceStrapRecovery,
            respectAppOpenThrottle: (trigger == .appOpen && !forceStrapRecovery),
            isConnected: { [weak self] in self?.isConnected ?? false },
            isBonded: { [weak self] in self?.isBonded ?? false },
            shouldKeepRealtimeHR: { [weak self] in self?.shouldKeepRealtimeHRStreamActive ?? true },
            onSnapshotChanged: { [weak self] snap in
                self?.snapshot = snap
                if let self, self.isSyncing, self.isInStrapPullPhase {
                    self.syncStatusPhase = .readingStrap(received: snap.chunksPersistedThisSession)
                }
            },
            onWristSampleDate: { [weak self] date in
                self?.recordWristDataTimestamp(date, onlyIfNewer: true)
            }
        )

        refreshOutboxCounts()
        appendLog("syncAll: Ring 1 terminato (outcome=\(String(describing: outcome)), backfilling=\(snapshot.isBackfilling))")
        return outcome
    }

    private func applyStrapOutcomeToChain(_ outcome: StrapPullOutcome) {
        updateChainSnapshot { chain in
            switch outcome {
            case .upToDate(let wristTs):
                if let wristTs {
                    self.recordWristDataTimestamp(wristTs, onlyIfNewer: true)
                }
                chain.strap = StrapRingState(
                    severity: .ok,
                    summary: "Fascia aggiornata",
                    detail: nil,
                    wristDataAt: self.lastWristDataAt,
                    lastOutcome: outcome
                )
            case .downloaded(let chunks, let frames, let maxSampleTs):
                if let maxSampleTs {
                    self.recordWristDataTimestamp(maxSampleTs, onlyIfNewer: true)
                }
                chain.strap = StrapRingState(
                    severity: .ok,
                    summary: "Scaricati \(chunks) batch (\(frames) frame)",
                    detail: nil,
                    wristDataAt: self.lastWristDataAt,
                    lastOutcome: outcome
                )
            case .skippedThrottled:
                chain.strap = StrapRingState(
                    severity: .ok,
                    summary: "Fascia aggiornata di recente",
                    detail: nil,
                    wristDataAt: self.lastWristDataAt,
                    lastOutcome: outcome
                )
            case .notConnected:
                chain.strap = StrapRingState(
                    severity: .warning,
                    summary: "Fascia non connessa",
                    detail: "Avvicina la fascia o tocca Connetti",
                    wristDataAt: self.lastWristDataAt,
                    lastOutcome: outcome
                )
            case .clockNotValidated:
                chain.strap = StrapRingState(
                    severity: .warning,
                    summary: "Orologio fascia non validato",
                    detail: "In attesa di GET_CLOCK(11)",
                    wristDataAt: self.lastWristDataAt,
                    lastOutcome: outcome
                )
            case .failedWatchdog(let started, let recoveryAttempted):
                let detail = recoveryAttempted
                    ? "Fascia non risponde dopo reset automatico — tocca Sblocca e riprova"
                    : (started ? "Trasferimento interrotto (timeout)" : "Nessuna risposta dalla fascia")
                chain.strap = StrapRingState(
                    severity: .error,
                    summary: "Fascia non risponde",
                    detail: detail,
                    wristDataAt: self.lastWristDataAt,
                    lastOutcome: outcome
                )
            case .cancelled:
                chain.strap = StrapRingState(
                    severity: .warning,
                    summary: "Lettura fascia interrotta",
                    detail: nil,
                    wristDataAt: self.lastWristDataAt,
                    lastOutcome: outcome
                )
            case .idle:
                chain.strap.wristDataAt = self.lastWristDataAt
            }
        }
    }

    private func handleOutboxProgress(uploaded: Int, remaining: Int) {
        pendingOutboxCount = remaining
        let total = max(1, uploaded + remaining)
        syncStatusPhase = .uploading(uploaded: uploaded, total: total)
        updateChainSnapshot { chain in
            chain.outbox.pendingCount = remaining
            if chain.outbox.severity == .working {
                chain.outbox.summary = remaining > 0
                    ? "Invio dati (\(uploaded)/\(total))…"
                    : "Finalizzazione invio…"
            }
        }
    }

    private func restoreIdleRingStatesAfterCancel() {
        updateChainSnapshot { chain in
            if chain.strap.severity == .working {
                chain.strap.severity = self.isBonded ? .ok : .warning
                chain.strap.summary = self.isBonded ? "Lettura interrotta" : "Fascia non connessa"
            }
            if chain.outbox.severity == .working {
                chain.outbox.severity = self.pendingOutboxCount > 0 ? .warning : .ok
                chain.outbox.summary = self.pendingOutboxCount > 0
                    ? "In coda su iPhone (\(self.pendingOutboxCount) batch)"
                    : "Coda vuota"
                chain.outbox.pendingCount = self.pendingOutboxCount
                chain.outbox.failedCount = self.failedOutboxCount
            }
            if chain.metrics.severity == .working {
                chain.metrics.severity = .ok
                chain.metrics.isRecomputing = false
                chain.metrics.summary = "Cache locale pronta"
            }
        }
    }

    private func handleNetworkPathRestored() {
        let path = reachabilityGate.currentPath
        telemetry.update(\.networkPathSummary, to: path.summary)
        updateChainSnapshot { chain in
            chain.outbox.netPath = path.summary
        }

        refreshOutboxCounts()
        guard path.isSatisfied, pendingOutboxCount > 0, !isSyncing else { return }

        appendLog("Rete/tunnel ripristinato (\(path.summary)) con \(pendingOutboxCount) batch in coda → auto-flush Anello 2")
        recordFlightEvent(
            ring: .outbox,
            level: .info,
            event: "net_path_restored_auto_flush",
            detail: "net=\(path.summary), pending=\(pendingOutboxCount)"
        )

        if UIApplication.shared.applicationState != .background {
            Task { @MainActor [weak self] in
                await self?.runSerializedSync(
                    trigger: .backfillFinished,
                    forceStrapRecovery: false,
                    skipStrapPull: true
                )
            }
        } else {
            let actor = outboxSyncActor
            Task {
                await actor.enqueueBackgroundOutboxDrain(coordinator: BackgroundSyncCoordinator.shared)
            }
        }
    }

    // MARK: - Background Backfill & Expiration Safety

    func runBoundedBackgroundBackfill(reason: String) async {
        guard let engine,
              isConnected,
              isBonded,
              !snapshot.isBackfilling,
              !isSyncing else {
            return
        }

        let wasActive = isBackgroundBackfillActive
        isBackgroundBackfillActive = true
        defer { isBackgroundBackfillActive = wasActive }

        let maxWindows = (reason == "BGProcessingTask") ? Self.maxBackfillWindows : 1
        appendLog("Background backfill (\(reason), maxWindows=\(maxWindows)): avvio...")
        let outcome = await strapCoordinator.pullFromStrap(
            engine: engine,
            maxWindows: maxWindows,
            context: "bg-\(reason)",
            forceAbortFirst: false,
            respectAppOpenThrottle: false,
            isConnected: { [weak self] in self?.isConnected ?? false },
            isBonded: { [weak self] in self?.isBonded ?? false },
            shouldKeepRealtimeHR: { [weak self] in self?.shouldKeepRealtimeHRStreamActive ?? false },
            onSnapshotChanged: { [weak self] snap in
                self?.snapshot = snap
            },
            onWristSampleDate: { [weak self] date in
                self?.recordWristDataTimestamp(date, onlyIfNewer: true)
            }
        )
        applyStrapOutcomeToChain(outcome)
        refreshOutboxCounts()
        appendLog("Background backfill (\(reason)): terminato (outcome=\(String(describing: outcome)), pending=\(pendingOutboxCount))")
    }

    func abortBackfillForBackgroundExpiration() {
        engine?.abortBackfillForBackgroundExpiration()
        if let engine {
            snapshot = engine.snapshot
        }
        strapCoordinator.clearCatchUpProgress()
        strapCoordinator.finishPendingBackfillWait()
        refreshOutboxCounts()
    }

    private func maybeStartBackgroundPiggybackBackfill() {
        guard UIApplication.shared.applicationState == .background else { return }
        guard isConnected,
              isBonded,
              !snapshot.isBackfilling,
              !isSyncing,
              !isBackgroundBackfillActive,
              backgroundPiggybackTask == nil else {
            return
        }
        if let lastCompleted = strapCoordinator.lastBackfillCompletedAt,
           Date().timeIntervalSince(lastCompleted) < Self.backgroundPiggybackBackfillIntervalSec {
            return
        }

        let taskId = UIApplication.shared.beginBackgroundTask(withName: "whoop.bg.backfill") { [weak self] in
            let expire = { @MainActor in
                guard let self else { return }
                self.appendLog("Background piggyback expiring → abort backfill & enqueue URLSession upload")
                self.recordFlightEvent(
                    ring: .lifecycle,
                    level: .warn,
                    event: "bg_piggyback_expiring",
                    immediateFlush: true
                )
                self.abortBackfillForBackgroundExpiration()
                self.backgroundPiggybackTask?.cancel()
                self.backgroundPiggybackTask = nil
                self.isBackgroundBackfillActive = false
                BackgroundSyncCoordinator.shared.enqueueBackgroundUpload()
                self.endBackgroundPiggybackTask()
            }
            if Thread.isMainThread {
                MainActor.assumeIsolated { expire() }
            } else {
                Task { @MainActor in expire() }
            }
        }
        guard taskId != .invalid else { return }

        backgroundPiggybackTaskId = taskId
        isBackgroundBackfillActive = true
        backgroundPiggybackTask = Task { @MainActor [weak self] in
            guard let self else { return }
            defer {
                self.isBackgroundBackfillActive = false
                self.backgroundPiggybackTask = nil
                self.endBackgroundPiggybackTask()
            }

            await self.runBoundedBackgroundBackfill(reason: "bluetooth-central piggyback")
            guard !Task.isCancelled else { return }
            await self.outboxSyncActor.enqueueBackgroundOutboxDrain(coordinator: BackgroundSyncCoordinator.shared)
            await self.flightRecorder.flushNow()
        }
    }

    private func endBackgroundPiggybackTask() {
        guard backgroundPiggybackTaskId != .invalid else { return }
        let id = backgroundPiggybackTaskId
        backgroundPiggybackTaskId = .invalid
        UIApplication.shared.endBackgroundTask(id)
    }

    // MARK: - Follow-up & Event Helpers

    private func recordFollowUpTrigger(
        _ trigger: SyncTrigger,
        forceRecovery: Bool,
        skipStrapPull: Bool
    ) {
        needsFollowUpSync = true
        if forceRecovery {
            pendingFollowUpForceRecovery = true
        }
        if !skipStrapPull {
            pendingFollowUpSkipStrap = false
        }
        if let existing = pendingFollowUpTrigger {
            if trigger.priority > existing.priority {
                pendingFollowUpTrigger = trigger
            }
        } else {
            pendingFollowUpTrigger = trigger
        }
    }

    private func handleHistoricalChunkCommitted(minSampleTs: UInt32?, maxSampleTs: UInt32?, endUnix: UInt32) {
        strapCoordinator.handleHistoricalChunkCommitted(
            minSampleTs: minSampleTs,
            maxSampleTs: maxSampleTs,
            endUnix: endUnix
        ) { [weak self] date in
            self?.recordWristDataTimestamp(date, onlyIfNewer: true)
        }
    }

    private func recordRawUploadTimestamp(_ date: Date) {
        lastRawUploadAt = date
        UserDefaults.standard.set(date.timeIntervalSince1970, forKey: Self.lastRawUploadAtKey)
    }

    private func recordWristDataTimestamp(_ date: Date, onlyIfNewer: Bool) {
        let now = Date()
        guard date.timeIntervalSince1970 > TimeInterval(BackfillWindowLoopPolicy.minPlausibleSampleEpoch),
              date.timeIntervalSince1970 <= now.timeIntervalSince1970 + BackfillWindowLoopPolicy.maxFutureSkewSeconds else {
            return
        }
        if onlyIfNewer, let existing = lastWristDataAt, date <= existing {
            return
        }
        if lastWristDataAt != date {
            lastWristDataAt = date
            UserDefaults.standard.set(date.timeIntervalSince1970, forKey: Self.lastWristDataAtKey)
            updateChainSnapshot { chain in
                chain.strap.wristDataAt = date
            }
        }
    }

    private func handleClockValidated() {
        if let engine {
            snapshot = engine.snapshot
        }
        let wasWaitingForClock = strapCoordinator.hasPendingClockWaiters
        strapCoordinator.finishPendingClockValidationWait()
        updateStrapRingConnectedState()
        guard isBonded, snapshot.clockValidated, !wasWaitingForClock else { return }
        guard !(isSyncing && isInStrapPullPhase) else { return }
        guard UIApplication.shared.applicationState != .background else { return }
        Task { @MainActor [weak self] in
            await self?.syncAll(trigger: .appOpen)
        }
    }

    // MARK: - Helpers

    private func setIntentionalDisconnect(_ value: Bool) {
        intentionalDisconnect = value
        UserDefaults.standard.set(value, forKey: Self.intentionalDisconnectKey)
    }

    private func connect(to p: CBPeripheral) {
        isScanning = false
        central.stopScan()
        peripheral = p
        peripheralName = p.name
        p.delegate = self
        engine?.setDeviceName(p.name)
        connectionStateText = String(localized: "Connecting to \(p.name ?? "strap")...")
        central.connect(p, options: nil)
    }

    private static func isTargetWhoop(_ name: String?, configuredId: String = defaultDeviceId) -> Bool {
        guard let upper = name?.uppercased() else { return false }
        let normalizedId = configuredId.uppercased()
        if !normalizedId.isEmpty && normalizedId != AppConfig.defaultDeviceId && upper.contains(normalizedId) {
            return true
        }
        return upper.contains("WHOOP")
    }

    private func updateChainSnapshot(_ mutate: (inout PipelineChainSnapshot) -> Void) {
        var next = telemetry.chainSnapshot
        mutate(&next)
        telemetry.update(\.chainSnapshot, to: next)
    }

    private func updateStrapRingConnectedState() {
        updateChainSnapshot { chain in
            // Never overwrite an active watchdog error until the user or next sync resolves it.
            if case .failedWatchdog = chain.strap.lastOutcome, chain.strap.severity == .error {
                return
            }
            if !self.isConnected {
                chain.strap.severity = .warning
                chain.strap.summary = String(localized: "Strap disconnected")
                chain.strap.detail = nil
            } else if !self.isBonded {
                chain.strap.severity = .working
                chain.strap.summary = String(localized: "Pairing / Handshake…")
                chain.strap.detail = nil
            } else if !self.snapshot.clockValidated {
                chain.strap.severity = .warning
                chain.strap.summary = String(localized: "Validating clock…")
                chain.strap.detail = nil
            } else if chain.strap.severity != .working {
                chain.strap.severity = .ok
                chain.strap.summary = "Fascia connessa"
                chain.strap.detail = nil
            }
            chain.strap.wristDataAt = self.lastWristDataAt
        }
    }

    private func syncSnapshot(refreshOutbox: Bool = true) {
        if let engine {
            snapshot = engine.snapshot
        }
        lastHotPathSnapshotSyncAt = Date()
        if refreshOutbox {
            refreshOutboxCounts()
        }

        if snapshot.isBackfilling {
            if !isSyncing || strapCoordinator.hasPendingBackfillWaiters {
                syncStatusPhase = .readingStrap(received: snapshot.chunksPersistedThisSession)
            }
        } else if !isSyncing {
            if syncStatusPhase.isTransient {
                syncStatusPhase = pendingOutboxCount > 0
                    ? .offlineSavedOnPhone(pending: pendingOutboxCount)
                    : .idle
            } else if pendingOutboxCount > 0 {
                syncStatusPhase = .offlineSavedOnPhone(pending: pendingOutboxCount)
            }
        }
    }

    private func refreshOutboxCounts() {
        guard let store else { return }
        pendingOutboxCount = (try? store.pendingRawBatchCount()) ?? 0
        failedOutboxCount = (try? store.failedRawBatchCount()) ?? 0
        updateChainSnapshot { chain in
            chain.outbox.pendingCount = self.pendingOutboxCount
            chain.outbox.failedCount = self.failedOutboxCount
        }
    }

    private func appendLog(_ message: String) {
        let ts = Date().formatted(date: .omitted, time: .standard)
        telemetry.appendLog("[\(ts)] \(message)")
    }

    private func makeFlightStateSnapshot() -> FlightStateSnapshot {
        let bleState: String
        if isBonded {
            bleState = "bonded"
        } else if isConnected {
            bleState = "connected"
        } else if isScanning {
            bleState = "scanning"
        } else {
            bleState = "disconnected"
        }

        let appState: String
        switch UIApplication.shared.applicationState {
        case .active: appState = "active"
        case .inactive: appState = "inactive"
        case .background: appState = "background"
        @unknown default: appState = "unknown"
        }

        let rawBgRem = UIApplication.shared.backgroundTimeRemaining
        let bgRem: Double? = (rawBgRem.isFinite && rawBgRem < 10_000) ? rawBgRem : nil
        let wristLagSec = lastWristDataAt.map { max(0, Int(Date().timeIntervalSince($0))) }

        return FlightStateSnapshot(
            bleState: bleState,
            clockOk: snapshot.clockValidated,
            trimPage: snapshot.lastTrim,
            wrapCount: snapshot.lastWrapCount,
            wristLagSec: wristLagSec,
            gattQueueDepth: strapCoordinator?.gattQueueDepth ?? 0,
            outboxPending: pendingOutboxCount,
            outboxFailed: failedOutboxCount,
            appState: appState,
            bgTimeRemainingSec: bgRem,
            netPath: reachabilityGate.currentPath.summary,
            backendProbeMs: telemetry.backendProbeMs
        )
    }

    private func recordFlightEvent(
        ring: FlightRing,
        level: FlightLevel,
        event: String,
        detail: String? = nil,
        immediateFlush: Bool = false
    ) {
        let state = makeFlightStateSnapshot()
        let recorder = flightRecorder
        Task {
            await recorder.record(
                ring: ring,
                level: level,
                event: event,
                detail: detail,
                snapshot: state,
                immediateFlush: immediateFlush
            )
        }
    }
}

// MARK: - CBCentralManagerDelegate

extension WhoopBLEManager: CBCentralManagerDelegate {
    nonisolated func centralManager(_ central: CBCentralManager, willRestoreState dict: [String: Any]) {
        guard let peripherals = dict[CBCentralManagerRestoredStatePeripheralsKey] as? [CBPeripheral],
              let p = peripherals.first else { return }
        let apply = { @MainActor in
            self.restoredPeripheral = p
            self.peripheral = p
            self.peripheralName = p.name
            p.delegate = self
            self.engine?.setDeviceName(p.name)
            if p.state == .connected {
                self.isConnected = true
                self.connectionStateText = "Connesso (ripristinato)"
            }
            self.appendLog("State restoration: recuperato \(p.name ?? p.identifier.uuidString) (state=\(p.state.rawValue))")
            self.recordFlightEvent(ring: .ble, level: .info, event: "ble_state_restored", detail: "state=\(p.state.rawValue)")
        }
        if Thread.isMainThread {
            MainActor.assumeIsolated { apply() }
        } else {
            Task { @MainActor in apply() }
        }
    }

    nonisolated func centralManagerDidUpdateState(_ central: CBCentralManager) {
        let state = central.state
        let apply = { @MainActor in
            switch state {
            case .poweredOn:
                self.bluetoothStateText = "Attivo"
                if let restored = self.restoredPeripheral {
                    self.restoredPeripheral = nil
                    if restored.state == .connected {
                        self.resumeRestoredConnectedPeripheral(restored)
                    } else {
                        self.connect(to: restored)
                    }
                } else if !self.intentionalDisconnect, !self.isConnected, !self.isScanning {
                    self.scanAndConnect()
                }
            case .poweredOff:
                self.bluetoothStateText = "Spento"
                self.strapCoordinator.resetGattQueue()
                self.strapCoordinator.finishPendingClockValidationWait()
                self.strapCoordinator.finishPendingBackfillWait()
            case .unauthorized:
                self.bluetoothStateText = "Non autorizzato"
            case .unsupported:
                self.bluetoothStateText = "Non supportato"
            case .resetting:
                self.bluetoothStateText = "Reset..."
            case .unknown:
                self.bluetoothStateText = "Sconosciuto"
            @unknown default:
                self.bluetoothStateText = "Stato sconosciuto"
            }
        }
        if Thread.isMainThread {
            MainActor.assumeIsolated { apply() }
        } else {
            Task { @MainActor in apply() }
        }
    }

    private func resumeRestoredConnectedPeripheral(_ restored: CBPeripheral) {
        isConnected = true
        isBonded = false
        peripheral = restored
        peripheralName = restored.name
        restored.delegate = self
        engine?.setDeviceName(restored.name)
        cmdWriteChar = nil
        strapCoordinator.resetGattQueue()
        resolvedNotifyUUIDs.removeAll()
        enabledNotifyUUIDs.removeAll()
        helloHandshakeSent = false
        UserDefaults.standard.set(restored.identifier.uuidString, forKey: Self.savedPeripheralKey)

        guard let services = restored.services,
              let customService = services.first(where: { $0.uuid == Self.customServiceUUID }) else {
            connectionStateText = "Connesso — scoperta servizi..."
            appendLog("State restoration: periferica già connessa, avvio discoverServices")
            restored.discoverServices([Self.customServiceUUID, Self.heartRateServiceUUID, Self.batteryServiceUUID])
            return
        }

        appendLog("State restoration: periferica già connessa con servizi esistenti, ispezione caratteristiche")
        if let chars = customService.characteristics, !chars.isEmpty {
            processDiscoveredCharacteristics(chars, on: restored)
        } else {
            restored.discoverCharacteristics(
                [Self.cmdWriteCharUUID, Self.cmdNotifyCharUUID, Self.eventNotifyCharUUID, Self.dataNotifyCharUUID],
                for: customService
            )
        }

        for service in services {
            switch service.uuid {
            case Self.heartRateServiceUUID:
                if let chars = service.characteristics, !chars.isEmpty {
                    processDiscoveredCharacteristics(chars, on: restored)
                } else {
                    restored.discoverCharacteristics([Self.heartRateCharUUID], for: service)
                }
            case Self.batteryServiceUUID:
                if let chars = service.characteristics, !chars.isEmpty {
                    processDiscoveredCharacteristics(chars, on: restored)
                } else {
                    restored.discoverCharacteristics([Self.batteryCharUUID], for: service)
                }
            default:
                break
            }
        }
    }

    nonisolated func centralManager(
        _ central: CBCentralManager,
        didDiscover peripheral: CBPeripheral,
        advertisementData: [String: Any],
        rssi RSSI: NSNumber
    ) {
        let advName = (advertisementData[CBAdvertisementDataLocalNameKey] as? String) ?? peripheral.name
        Task { @MainActor in
            if Self.isTargetWhoop(advName) {
                self.appendLog("Scoperto \(advName ?? "WHOOP") (RSSI \(RSSI))")
                self.connect(to: peripheral)
            }
        }
    }

    nonisolated func centralManager(_ central: CBCentralManager, didConnect peripheral: CBPeripheral) {
        Task { @MainActor in
            self.isConnected = true
            self.isBonded = false
            self.cmdWriteChar = nil
            self.strapCoordinator.resetGattQueue()
            self.resolvedNotifyUUIDs.removeAll()
            self.enabledNotifyUUIDs.removeAll()
            self.helloHandshakeSent = false
            self.peripheralName = peripheral.name
            if self.config.strapDeviceId == AppConfig.defaultDeviceId,
               let discovered = AppConfig.persistDiscoveredSerial(from: peripheral.name) {
                self.resolvedDeviceId = discovered
            }
            self.connectionStateText = "Connesso — scoperta servizi..."
            self.updateStrapRingConnectedState()
            UserDefaults.standard.set(peripheral.identifier.uuidString, forKey: Self.savedPeripheralKey)
            self.appendLog("Connesso a \(peripheral.name ?? peripheral.identifier.uuidString)")
            self.recordFlightEvent(ring: .ble, level: .info, event: "ble_connected")
            peripheral.discoverServices([Self.customServiceUUID, Self.heartRateServiceUUID, Self.batteryServiceUUID])
        }
    }

    nonisolated func centralManager(_ central: CBCentralManager, didDisconnectPeripheral peripheral: CBPeripheral, error: Error?) {
        let errText = error?.localizedDescription
        Task { @MainActor in
            self.isConnected = false
            self.isBonded = false
            self.cmdWriteChar = nil
            self.strapCoordinator.resetGattQueue()
            self.resolvedNotifyUUIDs.removeAll()
            self.enabledNotifyUUIDs.removeAll()
            self.helloHandshakeSent = false
            self.engine?.onDisconnected()
            self.strapCoordinator.clearCatchUpProgress()
            self.strapCoordinator.finishPendingClockValidationWait()
            self.strapCoordinator.finishPendingBackfillWait()
            self.syncSnapshot()
            self.updateStrapRingConnectedState()
            self.connectionStateText = errText.map { "\(String(localized: "Disconnected")) (\($0))" } ?? String(localized: "Disconnected")
            self.appendLog("Disconnesso\(errText.map { ": \($0)" } ?? "")")
            self.recordFlightEvent(
                ring: .ble,
                level: errText == nil ? .info : .warn,
                event: "ble_disconnected",
                detail: errText
            )

            if !self.intentionalDisconnect, self.central.state == .poweredOn {
                self.appendLog("Auto-riconnessione schedulata...")
                self.central.connect(peripheral, options: nil)
            }
        }
    }
}

// MARK: - CBPeripheralDelegate

extension WhoopBLEManager: CBPeripheralDelegate {
    nonisolated func peripheral(_ peripheral: CBPeripheral, didDiscoverServices error: Error?) {
        guard error == nil, let services = peripheral.services else { return }
        for service in services {
            switch service.uuid {
            case Self.customServiceUUID:
                peripheral.discoverCharacteristics(
                    [Self.cmdWriteCharUUID, Self.cmdNotifyCharUUID, Self.eventNotifyCharUUID, Self.dataNotifyCharUUID],
                    for: service
                )
            case Self.heartRateServiceUUID:
                peripheral.discoverCharacteristics([Self.heartRateCharUUID], for: service)
            case Self.batteryServiceUUID:
                peripheral.discoverCharacteristics([Self.batteryCharUUID], for: service)
            default:
                break
            }
        }
    }

    nonisolated func peripheral(_ peripheral: CBPeripheral, didDiscoverCharacteristicsFor service: CBService, error: Error?) {
        guard error == nil, let chars = service.characteristics else { return }
        if Thread.isMainThread {
            MainActor.assumeIsolated {
                self.processDiscoveredCharacteristics(chars, on: peripheral)
            }
        } else {
            Task { @MainActor in
                self.processDiscoveredCharacteristics(chars, on: peripheral)
            }
        }
    }

    private func processDiscoveredCharacteristics(_ chars: [CBCharacteristic], on peripheral: CBPeripheral) {
        for ch in chars {
            switch ch.uuid {
            case Self.cmdWriteCharUUID:
                self.cmdWriteChar = ch
            case Self.cmdNotifyCharUUID, Self.eventNotifyCharUUID, Self.dataNotifyCharUUID:
                if ch.isNotifying {
                    self.resolvedNotifyUUIDs.insert(ch.uuid)
                    self.enabledNotifyUUIDs.insert(ch.uuid)
                } else {
                    peripheral.setNotifyValue(true, for: ch)
                }
            case Self.heartRateCharUUID:
                if !ch.isNotifying {
                    peripheral.setNotifyValue(true, for: ch)
                }
            case Self.batteryCharUUID:
                peripheral.readValue(for: ch)
                if !ch.isNotifying {
                    peripheral.setNotifyValue(true, for: ch)
                }
            default:
                break
            }
        }
        self.sendHelloHandshakeIfReady(peripheral: peripheral)
    }

    nonisolated func peripheral(_ peripheral: CBPeripheral, didUpdateNotificationStateFor characteristic: CBCharacteristic, error: Error?) {
        let uuid = characteristic.uuid
        let isNotifying = characteristic.isNotifying
        let errText = error?.localizedDescription
        Task { @MainActor in
            if let errText {
                self.appendLog("CCCD notify error su \(uuid.uuidString): \(errText)")
            }
            if Self.requiredNotifyUUIDs.contains(uuid) {
                self.resolvedNotifyUUIDs.insert(uuid)
                if errText == nil && isNotifying {
                    self.enabledNotifyUUIDs.insert(uuid)
                }
                self.sendHelloHandshakeIfReady(peripheral: peripheral)
            }
        }
    }

    private func sendHelloHandshakeIfReady(peripheral: CBPeripheral) {
        guard !helloHandshakeSent,
              cmdWriteChar != nil,
              Self.requiredNotifyUUIDs.isSubset(of: resolvedNotifyUUIDs) else {
            return
        }
        helloHandshakeSent = true
        if enabledNotifyUUIDs != Self.requiredNotifyUUIDs {
            appendLog("Avviso CCCD: solo \(enabledNotifyUUIDs.count)/3 notifiche attive — proseguo handshake")
        } else {
            appendLog("CCCD pronte (3/3) → invio getHelloHarvard")
        }
        // Enqueue through the strict FIFO GattCommandQueue (.withResponse, 10.0s extended safety timeout
        // for iOS SMP/encryption pairing, monotonic non-colliding seq) ONLY AFTER CCCD notifications are active.
        strapCoordinator.enqueueCommand(
            .getHelloHarvard,
            payload: [0x00],
            label: "getHelloHarvard",
            timeoutSec: StrapLinkCoordinator.helloHandshakeSafetyTimeoutSec
        )
        connectionStateText = "Pairing / Handshake..."
        updateStrapRingConnectedState()
    }

    nonisolated func peripheral(_ peripheral: CBPeripheral, didWriteValueFor characteristic: CBCharacteristic, error: Error?) {
        let errText = error?.localizedDescription
        let uuid = characteristic.uuid
        let handle = { @MainActor in
            if let errText {
                self.appendLog("Write error su \(uuid.uuidString): \(errText)")
                self.recordFlightEvent(
                    ring: .ble,
                    level: .warn,
                    event: "gatt_write_error",
                    detail: "char=\(uuid.uuidString), err=\(errText)"
                )
                if uuid == Self.cmdWriteCharUUID {
                    self.strapCoordinator.handleWriteCompleted(error: error)
                }
                if self.snapshot.isBackfilling {
                    self.engine?.abortBackfillForBackgroundExpiration()
                    if let engine = self.engine {
                        self.snapshot = engine.snapshot
                    }
                }
                self.strapCoordinator.clearCatchUpProgress()
                self.strapCoordinator.markWindowWriteErrorAndFinishWait()
                return
            }
            if uuid == Self.cmdWriteCharUUID {
                if !self.isBonded {
                    // Release the getHelloHarvard slot FIRST so engine.onBonded(...)
                    // dispatches its 6 handshake commands strictly in FIFO order.
                    self.strapCoordinator.handleWriteCompleted(error: nil)
                    self.isBonded = true
                    self.connectionStateText = "Connesso & Bonded"
                    self.updateStrapRingConnectedState()
                    self.recordFlightEvent(ring: .ble, level: .info, event: "ble_bonded")
                    self.engine?.onBonded(enableRealtimeHR: self.shouldKeepRealtimeHRStreamActive)
                    self.syncSnapshot()
                } else {
                    self.strapCoordinator.handleWriteCompleted(error: nil)
                }
            }
        }
        if Thread.isMainThread {
            MainActor.assumeIsolated { handle() }
        } else {
            Task { @MainActor in handle() }
        }
    }

    nonisolated func peripheral(_ peripheral: CBPeripheral, didUpdateValueFor characteristic: CBCharacteristic, error: Error?) {
        guard error == nil, let data = characteristic.value else { return }
        let bytes = [UInt8](data)
        let uuid = characteristic.uuid
        if Thread.isMainThread {
            MainActor.assumeIsolated {
                self.handleCharacteristicValueOnMain(uuid: uuid, bytes: bytes)
            }
        } else {
            Task { @MainActor in
                self.handleCharacteristicValueOnMain(uuid: uuid, bytes: bytes)
            }
        }
    }

    private func handleCharacteristicValueOnMain(uuid: CBUUID, bytes: [UInt8]) {
        guard let engine else { return }
        switch uuid {
        case Self.dataNotifyCharUUID:
            let prevChunks = engine.snapshot.chunksPersistedThisSession
            let prevBackfilling = engine.snapshot.isBackfilling
            let prevEvent = engine.snapshot.lastEvent
            let prevCharging = engine.snapshot.isCharging
            let prevBattery = engine.snapshot.batteryPercent

            engine.handleDataFragment(bytes)

            let next = engine.snapshot
            let persistedDelta = next.chunksPersistedThisSession - prevChunks
            if persistedDelta > 0 {
                self.pendingOutboxCount += persistedDelta
                self.updateChainSnapshot { chain in
                    chain.outbox.pendingCount = self.pendingOutboxCount
                }
            }
            let boundaryOrControlChanged =
                persistedDelta > 0 ||
                next.isBackfilling != prevBackfilling ||
                next.lastEvent != prevEvent ||
                next.isCharging != prevCharging ||
                next.batteryPercent != prevBattery

            if boundaryOrControlChanged {
                self.syncSnapshot(refreshOutbox: false)
            } else if Date().timeIntervalSince(self.lastHotPathSnapshotSyncAt) >= Self.hotPathSnapshotThrottleSec {
                // Hot path: update in-memory live telemetry without touching SQLite
                self.snapshot = next
                self.lastHotPathSnapshotSyncAt = Date()
            }

        case Self.cmdNotifyCharUUID, Self.eventNotifyCharUUID:
            engine.handleControlFrame(bytes)
            self.syncSnapshot(refreshOutbox: true)
            if uuid == Self.eventNotifyCharUUID {
                self.maybeStartBackgroundPiggybackBackfill()
            }

        case Self.heartRateCharUUID:
            engine.handleStandardHR(bytes)
            if Date().timeIntervalSince(self.lastHotPathSnapshotSyncAt) >= Self.hotPathSnapshotThrottleSec {
                self.snapshot = engine.snapshot
                self.lastHotPathSnapshotSyncAt = Date()
            }

        case Self.batteryCharUUID:
            engine.handleStandardBattery(bytes)
            self.snapshot = engine.snapshot

        default:
            break
        }
    }
}
