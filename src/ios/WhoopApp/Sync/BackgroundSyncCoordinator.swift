import BackgroundTasks
import Foundation
import WhoopStore

/// Thread-safe single-shot wrapper ensuring `BGTask.setTaskCompleted(success:)` is called at most once.
private final class BGTaskCompletionGuard: @unchecked Sendable {
    private let lock = NSLock()
    private var completed = false
    private let task: BGTask

    init(task: BGTask) {
        self.task = task
    }

    var isCompleted: Bool {
        lock.lock()
        defer { lock.unlock() }
        return completed
    }

    func complete(success: Bool) {
        lock.lock()
        guard !completed else {
            lock.unlock()
            return
        }
        completed = true
        lock.unlock()
        task.setTaskCompleted(success: success)
    }
}

/// Free-signing background sync coordinator using `BGTaskScheduler` (`BGAppRefreshTask` /
/// `BGProcessingTask`) and `URLSessionConfiguration.background` with gzipped temp upload files
/// in `Caches/WhoopBgUploads/`.
///
/// Strictly coordinates with foreground `SyncEngine`:
/// - Foreground sync cancels/yields any active background upload to avoid duplicate races.
/// - Temp files in `Caches/WhoopBgUploads/` are always deleted on completion, error, expiration,
///   and at app launch (zero orphan files).
/// - Never touches foreground `isSyncing` UI state so Tailscale OFF / SideStore VPN switches
///   can never leave the UI stuck.
final class BackgroundSyncCoordinator: NSObject, @unchecked Sendable {
    static let shared = BackgroundSyncCoordinator()

    private static var bundleIdentifierPrefix: String {
        Bundle.main.bundleIdentifier ?? "com.example.openstrap"
    }

    static var refreshTaskIdentifier: String { "\(bundleIdentifierPrefix).refresh" }
    static var processingTaskIdentifier: String { "\(bundleIdentifierPrefix).sync" }
    static var bgSessionIdentifier: String { "\(bundleIdentifierPrefix).bg.upload" }
    static let bgUploadChunkSize = BackgroundOutboxPager.defaultChunkSize
    static let maxConsecutiveBackgroundPages = BackgroundOutboxPager.defaultMaxPages

    private let lock = NSLock()
    private var tasksRegistered = false
    private var foregroundSyncActive = false
    private var config: AppConfig?
    private var store: WhoopStore?
    private var deviceId: String = WhoopBLEManager.defaultDeviceId
    private var outboxSyncActor: OutboxSyncActor?
    private var flightRecorder: FlightRecorder?
    private var onBackgroundBatchSynced: (@Sendable (Date) -> Void)?
    private var onBackgroundBackfill: (@Sendable (String) async -> Void)?
    private var onAbortBackgroundBackfill: (@Sendable () -> Void)?
    private var backgroundSessionCompletionHandler: (() -> Void)?

    private struct ActiveUpload {
        let fileURL: URL
        let batchIds: [String]
        let pageIndex: Int
        let completionGuard: BGTaskCompletionGuard?
        var responseData: Data
    }

    private var activeUploads: [Int: ActiveUpload] = [:]
    private lazy var bgSession: URLSession = {
        let cfg = URLSessionConfiguration.background(withIdentifier: Self.bgSessionIdentifier)
        cfg.isDiscretionary = false
        cfg.sessionSendsLaunchEvents = true
        cfg.waitsForConnectivity = true
        cfg.timeoutIntervalForRequest = 30
        // 1 hour resource window so `waitsForConnectivity = true` survives slow Tailscale wakes
        // and SideStore's ~65s VPN switch at 05:30 without dropping background uploads.
        cfg.timeoutIntervalForResource = 3600
        return URLSession(configuration: cfg, delegate: self, delegateQueue: nil)
    }()

    private override init() {
        super.init()
    }

    /// Configures dependencies, cleans up any orphan temp files from previous launches,
    /// and registers `BGTaskScheduler` handlers (idempotent).
    func configure(
        config: AppConfig,
        store: WhoopStore,
        deviceId: String = WhoopBLEManager.defaultDeviceId,
        outboxSyncActor: OutboxSyncActor? = nil,
        flightRecorder: FlightRecorder? = nil,
        onBackgroundBatchSynced: @escaping @Sendable (Date) -> Void = { _ in },
        onBackgroundBackfill: (@Sendable (String) async -> Void)? = nil,
        onAbortBackgroundBackfill: (@Sendable () -> Void)? = nil
    ) {
        lock.lock()
        self.config = config
        self.store = store
        self.deviceId = deviceId
        self.outboxSyncActor = outboxSyncActor
        self.flightRecorder = flightRecorder
        self.onBackgroundBatchSynced = onBackgroundBatchSynced
        self.onBackgroundBackfill = onBackgroundBackfill
        self.onAbortBackgroundBackfill = onAbortBackgroundBackfill
        lock.unlock()

        cleanupOrphanUploadFiles()
        registerTasksIfNeeded()
    }

    /// Idempotently registers `BGTaskScheduler` handlers. Safe to call from
    /// `UIApplicationDelegate.application(_:didFinishLaunchingWithOptions:)`.
    func registerTasksIfNeeded() {
        lock.lock()
        let shouldRegister = !tasksRegistered
        tasksRegistered = true
        lock.unlock()

        if shouldRegister {
            registerBackgroundTasks()
        }
    }

    /// Captures the iOS completion handler for background `URLSession` relaunches.
    func handleBackgroundURLSessionEvents(
        identifier: String,
        completionHandler: @escaping () -> Void
    ) {
        guard identifier == Self.bgSessionIdentifier else {
            completionHandler()
            return
        }
        lock.lock()
        backgroundSessionCompletionHandler = completionHandler
        lock.unlock()
        // Touch lazy session so delegate events are delivered.
        _ = bgSession
    }

    /// Called by `WhoopBLEManager` right when a foreground sync starts.
    /// Cancels any active background upload and yields to foreground `SyncEngine`.
    func beginForegroundSync() {
        lock.lock()
        foregroundSyncActive = true
        let pendingTasks = activeUploads
        activeUploads.removeAll()
        lock.unlock()

        if !pendingTasks.isEmpty {
            bgSession.getAllTasks { tasks in
                for task in tasks {
                    task.cancel()
                }
            }
            for (_, upload) in pendingTasks {
                Self.removeFileQuietly(upload.fileURL)
                upload.completionGuard?.complete(success: true)
            }
        }
    }

    /// Called by `WhoopBLEManager` when a foreground sync finishes.
    func endForegroundSync() {
        lock.lock()
        foregroundSyncActive = false
        lock.unlock()
    }

    /// Always schedules next `BGAppRefreshTask` AND overnight `BGProcessingTask`
    /// (`requiresExternalPower = true`, `requiresNetworkConnectivity = true`),
    /// even when `raw_outbox` is currently empty so overnight BLE backfill + flush runs while plugged in.
    func scheduleNextTasks(hasPendingOutbox: Bool) {
        let refreshReq = BGAppRefreshTaskRequest(identifier: Self.refreshTaskIdentifier)
        refreshReq.earliestBeginDate = Date(timeIntervalSinceNow: 15 * 60)
        try? BGTaskScheduler.shared.submit(refreshReq)

        let procReq = BGProcessingTaskRequest(identifier: Self.processingTaskIdentifier)
        procReq.requiresNetworkConnectivity = true
        procReq.requiresExternalPower = true
        procReq.earliestBeginDate = Date(timeIntervalSinceNow: hasPendingOutbox ? 5 * 60 : 15 * 60)
        try? BGTaskScheduler.shared.submit(procReq)
    }

    /// Enqueues a single gzipped `URLSessionConfiguration.background` upload for ready `raw_outbox`
    /// batches (chaining subsequent pages on 2xx completion). Safe to invoke from `BGTask`,
    /// expiration handlers, or `bluetooth-central` wakes.
    @discardableResult
    func enqueueBackgroundUpload() -> Bool {
        enqueueBackgroundUpload(completionGuard: nil, pageIndex: 1)
    }

    /// Removes all stale temp upload files in `Caches/WhoopBgUploads/` and applies background-safe file protection.
    func cleanupOrphanUploadFiles() {
        guard let dir = Self.uploadsDirectoryURL() else { return }
        let fm = FileManager.default
        try? fm.createDirectory(at: dir, withIntermediateDirectories: true)
        WhoopStore.applyBackgroundSafeFileProtection(toPath: dir.path)
        guard let entries = try? fm.contentsOfDirectory(at: dir, includingPropertiesForKeys: nil) else {
            return
        }
        for url in entries {
            try? fm.removeItem(at: url)
        }
    }

    // MARK: - BGTaskScheduler Registration & Execution

    private func registerBackgroundTasks() {
        BGTaskScheduler.shared.register(
            forTaskWithIdentifier: Self.refreshTaskIdentifier,
            using: nil
        ) { [weak self] task in
            guard let self, let refreshTask = task as? BGAppRefreshTask else {
                task.setTaskCompleted(success: false)
                return
            }
            self.handleRefreshTask(refreshTask)
        }

        BGTaskScheduler.shared.register(
            forTaskWithIdentifier: Self.processingTaskIdentifier,
            using: nil
        ) { [weak self] task in
            guard let self, let procTask = task as? BGProcessingTask else {
                task.setTaskCompleted(success: false)
                return
            }
            self.handleProcessingTask(procTask)
        }
    }

    private func handleRefreshTask(_ task: BGAppRefreshTask) {
        lock.lock()
        let isForegroundBusy = foregroundSyncActive
        let currentConfig = config
        let currentStore = store
        let actor = outboxSyncActor
        let recorder = flightRecorder
        let backfillClosure = onBackgroundBackfill
        let abortClosure = onAbortBackgroundBackfill
        lock.unlock()

        let hasPending = ((try? currentStore?.pendingRawBatchCount()) ?? 0) > 0
        scheduleNextTasks(hasPendingOutbox: hasPending)

        guard !isForegroundBusy, currentConfig != nil, currentStore != nil else {
            task.setTaskCompleted(success: true)
            return
        }

        let completionGuard = BGTaskCompletionGuard(task: task)

        let worker = Task { [weak self] in
            guard let self else {
                completionGuard.complete(success: false)
                return
            }

            if !Task.isCancelled, !self.isForegroundSyncActive() {
                await backfillClosure?("BGAppRefreshTask")
            }

            guard !Task.isCancelled, !completionGuard.isCompleted else {
                completionGuard.complete(success: false)
                return
            }

            if self.isForegroundSyncActive() {
                completionGuard.complete(success: true)
                return
            }

            let enqueueOwned: @Sendable () async -> Void = { [weak self] in
                guard let self else {
                    completionGuard.complete(success: false)
                    return
                }
                if let actor {
                    // Explicitly skip the 2.0s foreground fast gate in background mode.
                    _ = await OutboxOwnershipCoordinator.evaluateFastGate(
                        mode: .background,
                        networkSatisfied: actor.reachability.currentPath.isSatisfied
                    ) {
                        (false, nil, nil)
                    }
                }
                guard !Task.isCancelled, !completionGuard.isCompleted else {
                    completionGuard.complete(success: false)
                    return
                }
                if self.isForegroundSyncActive() {
                    completionGuard.complete(success: true)
                    return
                }
                _ = self.enqueueBackgroundUpload(completionGuard: completionGuard)
            }

            if let actor {
                await actor.ownership.runExclusive(owner: .background) {
                    await enqueueOwned()
                }
            } else {
                await enqueueOwned()
            }
        }

        task.expirationHandler = { [weak self] in
            worker.cancel()
            abortClosure?()
            if let recorder {
                Task { await recorder.flushNow() }
            }
            // Hand off any already-persisted chunks to out-of-process URLSession.background
            self?.enqueueBackgroundUpload(completionGuard: nil)
            completionGuard.complete(success: false)
        }
    }

    private func handleProcessingTask(_ task: BGProcessingTask) {
        lock.lock()
        let isForegroundBusy = foregroundSyncActive
        let currentConfig = config
        let currentStore = store
        let currentDeviceId = deviceId
        let actor = outboxSyncActor
        let recorder = flightRecorder
        let syncedCallback = onBackgroundBatchSynced
        let backfillClosure = onBackgroundBackfill
        let abortClosure = onAbortBackgroundBackfill
        lock.unlock()

        let hasPending = ((try? currentStore?.pendingRawBatchCount()) ?? 0) > 0
        scheduleNextTasks(hasPendingOutbox: hasPending)

        guard !isForegroundBusy, let currentConfig, let currentStore else {
            task.setTaskCompleted(success: true)
            return
        }

        let completionGuard = BGTaskCompletionGuard(task: task)

        let worker = Task { [weak self] in
            guard let self else {
                completionGuard.complete(success: false)
                return
            }

            // 1. Bounded BLE backfill (inactivity watchdog) before flushing outbox
            if !Task.isCancelled, !self.isForegroundSyncActive() {
                await backfillClosure?("BGProcessingTask")
            }

            guard !Task.isCancelled, !completionGuard.isCompleted else {
                completionGuard.complete(success: false)
                return
            }

            if self.isForegroundSyncActive() {
                completionGuard.complete(success: true)
                return
            }

            // 2. Single-owner background flush of raw_outbox + pedometer_outbox (+ workouts/deletions).
            //    Skips the 2.0s foreground fast gate so slow Tailscale wakes from standby are never cut.
            //    Backend `/v1/ingest/raw-bulk` auto-recomputes after 8s debounce.
            let flushOwned: @Sendable () async -> Bool = { [weak self] in
                guard let self else { return false }
                if let actor {
                    _ = await OutboxOwnershipCoordinator.evaluateFastGate(
                        mode: .background,
                        networkSatisfied: actor.reachability.currentPath.isSatisfied
                    ) {
                        (false, nil, nil)
                    }
                }
                guard !Task.isCancelled, !completionGuard.isCompleted else {
                    return false
                }
                if self.isForegroundSyncActive() {
                    return true
                }

                let client = BackendClient(config: currentConfig)
                let syncEngine = SyncEngine(client: client, store: currentStore)
                let outbox = await syncEngine.flushOutboxAndPedometer(
                    deviceId: currentDeviceId,
                    batchLimit: SyncEngine.defaultBulkChunkSize,
                    includeSecondaryOutbox: true
                )

                if let uploadedAt = outbox.rawUploadSucceededAt {
                    syncedCallback?(uploadedAt)
                }

                let remainingRaw = (try? currentStore.pendingRawBatchCount()) ?? 0
                if remainingRaw > 0, !self.isForegroundSyncActive() {
                    // Fallback handoff to URLSession.background if any batches remain queued
                    self.enqueueBackgroundUpload(completionGuard: nil)
                }

                return !outbox.backendUnreachable && !outbox.wasCancelled
            }

            let succeeded: Bool
            if let actor {
                succeeded = await actor.ownership.runExclusive(owner: .background) {
                    await flushOwned()
                }
            } else {
                succeeded = await flushOwned()
            }

            if let recorder {
                await recorder.flushNow()
            }
            completionGuard.complete(success: succeeded)
        }

        task.expirationHandler = { [weak self] in
            worker.cancel()
            abortClosure?()
            if let recorder {
                Task { await recorder.flushNow() }
            }
            // Hand off already-persisted chunks to out-of-process URLSession.background
            self?.enqueueBackgroundUpload(completionGuard: nil)
            completionGuard.complete(success: false)
        }
    }

    @discardableResult
    private func enqueueBackgroundUpload(
        completionGuard: BGTaskCompletionGuard?,
        pageIndex: Int = 1
    ) -> Bool {
        lock.lock()
        let isForegroundBusy = foregroundSyncActive
        let currentConfig = config
        let currentStore = store
        lock.unlock()

        guard !isForegroundBusy, let currentConfig, let currentStore else {
            completionGuard?.complete(success: true)
            return false
        }
        guard pageIndex <= Self.maxConsecutiveBackgroundPages else {
            completionGuard?.complete(success: true)
            return false
        }

        let pending = (try? currentStore.pendingRawBatches(limit: Self.bgUploadChunkSize)) ?? []
        guard !pending.isEmpty else {
            completionGuard?.complete(success: true)
            return false
        }

        let tzOffsetMin = TimeZone.current.secondsFromGMT() / 60
        var payloads: [RawBatchIngestPayload] = []
        payloads.reserveCapacity(pending.count)
        var decodeFailures: [RawBulkClassification.Failure] = []

        for batch in pending {
            guard let frames = try? batch.decodedFramesB64() else {
                decodeFailures.append(.init(batchId: batch.batchId, error: "Background decode failure"))
                continue
            }
            payloads.append(
                RawBatchIngestPayload(
                    batchId: batch.batchId,
                    deviceId: batch.deviceId,
                    deviceClockRef: batch.deviceClockRef,
                    wallClockRef: BackendClient.iso8601UTC(batch.wallClockRef),
                    framesB64: frames,
                    firmwareVersion: batch.firmwareVersion,
                    mac: batch.mac,
                    deviceName: batch.deviceName,
                    tzOffsetMin: batch.tzOffsetMin ?? tzOffsetMin
                )
            )
        }

        if !decodeFailures.isEmpty {
            try? currentStore.markRawBatchesFailed(decodeFailures)
        }

        guard !payloads.isEmpty else {
            completionGuard?.complete(success: true)
            return false
        }

        let client = BackendClient(config: currentConfig)
        guard let url = client.makeURL(path: "/v1/ingest/raw-bulk"),
              let encoded = try? JSONEncoder().encode(RawBulkIngestRequest(batches: payloads)),
              let uploadDir = Self.uploadsDirectoryURL() else {
            completionGuard?.complete(success: false)
            return false
        }

        let (wireData, isGzipped) = GzipCompressor.compressIfBeneficial(encoded)
        let ext = isGzipped ? "json.gz" : "json"
        let fileURL = uploadDir.appendingPathComponent("bulk-\(UUID().uuidString.lowercased()).\(ext)")

        do {
            try FileManager.default.createDirectory(at: uploadDir, withIntermediateDirectories: true)
            WhoopStore.applyBackgroundSafeFileProtection(toPath: uploadDir.path)
            try wireData.write(to: fileURL, options: .atomic)
            WhoopStore.applyBackgroundSafeFileProtection(toPath: fileURL.path)
        } catch {
            Self.removeFileQuietly(fileURL)
            completionGuard?.complete(success: false)
            return false
        }

        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue("Bearer \(currentConfig.apiToken)", forHTTPHeaderField: "Authorization")
        if isGzipped {
            request.setValue("gzip", forHTTPHeaderField: "Content-Encoding")
        }

        let uploadTask = bgSession.uploadTask(with: request, fromFile: fileURL)
        let taskId = uploadTask.taskIdentifier
        let batchIds = payloads.map(\.batchId)

        lock.lock()
        if foregroundSyncActive {
            lock.unlock()
            uploadTask.cancel()
            Self.removeFileQuietly(fileURL)
            completionGuard?.complete(success: true)
            return false
        }
        activeUploads[taskId] = ActiveUpload(
            fileURL: fileURL,
            batchIds: batchIds,
            pageIndex: pageIndex,
            completionGuard: completionGuard,
            responseData: Data()
        )
        lock.unlock()

        uploadTask.resume()
        return true
    }

    private func isForegroundSyncActive() -> Bool {
        lock.lock()
        defer { lock.unlock() }
        return foregroundSyncActive
    }

    private static func uploadsDirectoryURL() -> URL? {
        guard let caches = FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask).first else {
            return nil
        }
        return caches.appendingPathComponent("WhoopBgUploads", isDirectory: true)
    }

    private static func removeFileQuietly(_ url: URL) {
        try? FileManager.default.removeItem(at: url)
    }
}

// MARK: - URLSessionDataDelegate

extension BackgroundSyncCoordinator: URLSessionDataDelegate {
    func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive data: Data) {
        lock.lock()
        if var upload = activeUploads[dataTask.taskIdentifier] {
            upload.responseData.append(data)
            activeUploads[dataTask.taskIdentifier] = upload
        }
        lock.unlock()
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
        lock.lock()
        let upload = activeUploads.removeValue(forKey: task.taskIdentifier)
        let currentStore = store
        let callback = onBackgroundBatchSynced
        let fgActive = foregroundSyncActive
        lock.unlock()

        guard let upload else { return }
        defer { Self.removeFileQuietly(upload.fileURL) }

        guard let currentStore else {
            upload.completionGuard?.complete(success: false)
            return
        }

        let httpCode = (task.response as? HTTPURLResponse)?.statusCode
        let decodedOutcomes: [RawBulkBatchOutcome]? = {
            guard error == nil,
                  let code = httpCode,
                  (200...299).contains(code),
                  let bulkResponse = try? JSONDecoder().decode(RawBulkIngestResponse.self, from: upload.responseData) else {
                return nil
            }
            return bulkResponse.results.map {
                RawBulkBatchOutcome(batchId: $0.batchId, status: $0.status, error: $0.error)
            }
        }()

        let now = Date()
        let decision = BackgroundOutboxPager.applyPageOutcome(
            store: currentStore,
            httpStatusCode: httpCode,
            hasTransportError: error != nil,
            outcomes: decodedOutcomes,
            currentPage: upload.pageIndex,
            maxPages: Self.maxConsecutiveBackgroundPages,
            isForegroundSyncActive: fgActive,
            now: now
        )

        if decision.syncedCount > 0 {
            callback?(now)
        }

        if decision.shouldEnqueueNextPage {
            let chained = enqueueBackgroundUpload(
                completionGuard: upload.completionGuard,
                pageIndex: decision.nextPageIndex
            )
            if !chained {
                upload.completionGuard?.complete(success: decision.succeeded)
            }
            return
        }

        upload.completionGuard?.complete(success: decision.succeeded)
    }

    func urlSessionDidFinishEvents(forBackgroundURLSession session: URLSession) {
        lock.lock()
        let handler = backgroundSessionCompletionHandler
        backgroundSessionCompletionHandler = nil
        lock.unlock()

        guard let handler else { return }
        DispatchQueue.main.async {
            handler()
        }
    }
}
