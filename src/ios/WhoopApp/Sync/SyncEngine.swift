import Foundation
import WhoopStore

struct SyncSummary: Sendable {
    let rawBatchesSynced: Int
    let histBatchesSynced: Int
    let workoutsSynced: Int
    let workoutsDeleted: Int
    let metricsRefreshed: Int
    let failedCount: Int
    let lastError: String?
    let backendUnreachable: Bool
    let minWallClockRef: TimeInterval?
    let recomputeSucceeded: Bool
    let rawUploadSucceededAt: Date?
    let metricsSyncedAt: Date?
    let latestWristDataAt: Date?
    let wasCancelled: Bool
}

/// Rich result for the Ring 2 outbox-only drain (raw + secondary local outboxes).
struct OutboxFlushResult: Sendable {
    let rawBatchesSynced: Int
    let histBatchesSynced: Int
    let transientSkipped: Int
    let workoutsSynced: Int
    let workoutsDeleted: Int
    let pedometerBucketsSynced: Int
    let pedometerPositiveStepsUpserted: Bool
    let failedCount: Int
    let backendUnreachable: Bool
    let minWallClockRef: TimeInterval?
    let rawUploadSucceededAt: Date?
    let lastError: String?
    let wasCancelled: Bool
}

/// Opportunistic outbox drainer: uploads all pending raw BLE batches in gzipped `raw-bulk` chunks
/// (30 batches/request), manual workouts, and workout deletion tombstones to the self-hosted backend
/// when Tailscale is reachable, runs a single anti-stale recompute once the queue hits 0,
/// and refreshes cached daily metrics.
final class SyncEngine: Sendable {
    static let defaultBulkChunkSize = 30

    private let client: BackendClient
    private let store: WhoopStore
    private let pedometerManager: PedometerManager

    init(
        client: BackendClient,
        store: WhoopStore,
        pedometerManager: PedometerManager = PedometerManager()
    ) {
        self.client = client
        self.store = store
        self.pedometerManager = pedometerManager
    }

    func syncPending(
        deviceId: String,
        batchLimit: Int = SyncEngine.defaultBulkChunkSize,
        forceMetricsPull: Bool = true,
        allowRecomputeAndPull: Bool = true,
        forceRecompute: Bool = false,
        extraMinWallClockRef: TimeInterval? = nil,
        outboxOnly: Bool = false,
        onProgress: (@Sendable (_ uploadedRaw: Int, _ remainingRaw: Int, _ isRecomputing: Bool) async -> Void)? = nil
    ) async -> SyncSummary {
        let effectiveMinRef = [extraMinWallClockRef].compactMap { $0 }.min()

        let outbox = await flushOutboxAndPedometer(
            deviceId: deviceId,
            batchLimit: batchLimit,
            includeSecondaryOutbox: allowRecomputeAndPull || outboxOnly,
            onProgress: onProgress
        )

        // Pre-drain during active BLE backfill only uploads ready raw_outbox batches.
        // `outboxOnly` is used by the unified sync Phase 2 to drain every local outbox
        // (raw-bulk, manual workouts, deletions, pedometer) before Phase 3 recompute/pull.
        guard allowRecomputeAndPull || outboxOnly, !outbox.wasCancelled else {
            return SyncSummary(
                rawBatchesSynced: outbox.rawBatchesSynced,
                histBatchesSynced: outbox.histBatchesSynced,
                workoutsSynced: outbox.workoutsSynced,
                workoutsDeleted: outbox.workoutsDeleted,
                metricsRefreshed: 0,
                failedCount: outbox.failedCount,
                lastError: outbox.lastError,
                backendUnreachable: outbox.backendUnreachable,
                minWallClockRef: outbox.minWallClockRef,
                recomputeSucceeded: false,
                rawUploadSucceededAt: outbox.rawUploadSucceededAt,
                metricsSyncedAt: nil,
                latestWristDataAt: nil,
                wasCancelled: outbox.wasCancelled
            )
        }

        if outboxOnly {
            return SyncSummary(
                rawBatchesSynced: outbox.rawBatchesSynced,
                histBatchesSynced: outbox.histBatchesSynced,
                workoutsSynced: outbox.workoutsSynced,
                workoutsDeleted: outbox.workoutsDeleted,
                metricsRefreshed: 0,
                failedCount: outbox.failedCount,
                lastError: outbox.lastError,
                backendUnreachable: outbox.backendUnreachable,
                minWallClockRef: outbox.minWallClockRef,
                recomputeSucceeded: false,
                rawUploadSucceededAt: outbox.rawUploadSucceededAt,
                metricsSyncedAt: nil,
                latestWristDataAt: nil,
                wasCancelled: outbox.wasCancelled
            )
        }

        if outbox.backendUnreachable {
            return SyncSummary(
                rawBatchesSynced: outbox.rawBatchesSynced,
                histBatchesSynced: outbox.histBatchesSynced,
                workoutsSynced: outbox.workoutsSynced,
                workoutsDeleted: outbox.workoutsDeleted,
                metricsRefreshed: 0,
                failedCount: outbox.failedCount,
                lastError: outbox.lastError,
                backendUnreachable: true,
                minWallClockRef: outbox.minWallClockRef,
                recomputeSucceeded: false,
                rawUploadSucceededAt: outbox.rawUploadSucceededAt,
                metricsSyncedAt: nil,
                latestWristDataAt: nil,
                wasCancelled: outbox.wasCancelled
            )
        }

        // Single anti-stale recompute ONLY when historical `hist-%` batches were synced
        // (including pre-drain via `forceRecompute`), or workouts/positive pedometer steps mutated.
        // Zero calls to `/v1/recompute` when nothing changed!
        let needsRecompute =
            outbox.histBatchesSynced >= 1 ||
            outbox.workoutsSynced >= 1 ||
            outbox.workoutsDeleted >= 1 ||
            outbox.pedometerPositiveStepsUpserted ||
            forceRecompute

        let uploadedRaw = outbox.rawBatchesSynced
        let (metricsOutcome, metricsFailedCount) = await performMetricsRecomputeAndPull(
            deviceId: deviceId,
            shouldRecompute: needsRecompute,
            minWallClockRef: [outbox.minWallClockRef, effectiveMinRef].compactMap { $0 }.min(),
            forceMetricsPull: forceMetricsPull,
            onRecomputing: {
                let remaining = (try? self.store.pendingRawBatchCount()) ?? 0
                await onProgress?(uploadedRaw, remaining, true)
            }
        )

        return SyncSummary(
            rawBatchesSynced: outbox.rawBatchesSynced,
            histBatchesSynced: outbox.histBatchesSynced,
            workoutsSynced: outbox.workoutsSynced,
            workoutsDeleted: outbox.workoutsDeleted,
            metricsRefreshed: metricsOutcome.metricsRefreshed,
            failedCount: outbox.failedCount + metricsFailedCount,
            lastError: metricsOutcome.lastError ?? outbox.lastError,
            backendUnreachable: outbox.backendUnreachable || metricsOutcome.backendUnreachable,
            minWallClockRef: outbox.minWallClockRef,
            recomputeSucceeded: metricsOutcome.recomputeSucceeded,
            rawUploadSucceededAt: outbox.rawUploadSucceededAt,
            metricsSyncedAt: metricsOutcome.metricsSyncedAt,
            latestWristDataAt: metricsOutcome.latestWristDataAt,
            wasCancelled: outbox.wasCancelled || metricsOutcome.wasCancelled
        )
    }

    // MARK: - Ring 2: Outbox-only drain (raw + workouts + deletions + pedometer)

    func flushOutboxAndPedometer(
        deviceId: String,
        batchLimit: Int = SyncEngine.defaultBulkChunkSize,
        includeSecondaryOutbox: Bool = true,
        onProgress: (@Sendable (_ uploadedRaw: Int, _ remainingRaw: Int, _ isRecomputing: Bool) async -> Void)? = nil
    ) async -> OutboxFlushResult {
        let currentTzOffsetMin = TimeZone.current.secondsFromGMT() / 60
        let bulkChunkSize = min(max(1, batchLimit), 50)
        let maxPages = 500

        var uploadedRawCount = 0
        var uploadedHistRawCount = 0
        var transientSkipped = 0
        var uploadedWorkoutCount = 0
        var deletedWorkoutCount = 0
        var pedometerBucketsSynced = 0
        var pedometerPositiveStepsSynced = false
        var failed = 0
        var lastError: String?
        var minWallClockRef: TimeInterval?
        var backendUnreachable = false
        var rawUploadSucceededAt: Date?
        var wasCancelled = false

        // 1. Drain ALL pending raw BLE batches in gzipped `raw-bulk` chunks (default 30/request)
        var pageCount = 0
        var previousFirstBatchId: String?

        while pageCount < maxPages, !backendUnreachable, !wasCancelled {
            if Task.isCancelled {
                wasCancelled = true
                break
            }

            let pendingBatches = (try? store.pendingRawBatches(limit: bulkChunkSize)) ?? []
            guard let firstBatchId = pendingBatches.first?.batchId else {
                break
            }
            if firstBatchId == previousFirstBatchId {
                // Defensive anti-loop guard if the queue head failed to advance
                break
            }
            previousFirstBatchId = firstBatchId
            pageCount += 1

            if pageCount == 1 {
                let initialRemaining = (try? store.pendingRawBatchCount()) ?? pendingBatches.count
                await onProgress?(0, initialRemaining, false)
            }

            var payloads: [RawBatchIngestPayload] = []
            payloads.reserveCapacity(pendingBatches.count)
            var wallClockByBatchId: [String: TimeInterval] = [:]
            var localDecodeFailures: [RawBulkClassification.Failure] = []

            for batch in pendingBatches {
                guard let frames = try? batch.decodedFramesB64() else {
                    let msg = "Failed to decode local frames for \(batch.batchId)"
                    localDecodeFailures.append(.init(batchId: batch.batchId, error: msg))
                    failed += 1
                    lastError = msg
                    continue
                }
                wallClockByBatchId[batch.batchId] = batch.wallClockRef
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
                        tzOffsetMin: batch.tzOffsetMin ?? currentTzOffsetMin
                    )
                )
            }

            if !localDecodeFailures.isEmpty {
                try? store.markRawBatchesFailed(localDecodeFailures)
            }

            guard !payloads.isEmpty else { continue }

            let result = await client.ingestRawBulk(batches: payloads)
            if result.isCancelled || Task.isCancelled {
                wasCancelled = true
                break
            }

            if result.ok, let bulkResponse = result.payload {
                let outcomes = bulkResponse.results.map {
                    RawBulkBatchOutcome(batchId: $0.batchId, status: $0.status, error: $0.error)
                }
                let classified = RawBulkResultClassifier.classify(outcomes)

                let now = Date()
                if !classified.syncedBatchIds.isEmpty {
                    try? store.markRawBatchesSynced(batchIds: classified.syncedBatchIds, at: now)
                    uploadedRawCount += classified.syncedBatchIds.count
                    let histIds = classified.syncedBatchIds.filter { $0.hasPrefix("hist-") }
                    uploadedHistRawCount += histIds.count
                    rawUploadSucceededAt = now
                    for id in histIds {
                        if let ref = wallClockByBatchId[id] {
                            minWallClockRef = minWallClockRef.map { min($0, ref) } ?? ref
                        }
                    }
                }

                // Transient errors stay queued for automatic retry; never mark them failed.
                if !classified.transientBatchIds.isEmpty {
                    transientSkipped += classified.transientBatchIds.count
                    lastError = "Transient backend error for \(classified.transientBatchIds.count) batch(es); kept queued"
                }

                if !classified.failedBatches.isEmpty {
                    try? store.markRawBatchesFailed(classified.failedBatches, at: now.timeIntervalSince1970)
                    failed += classified.failedBatches.count
                    lastError = classified.failedBatches.last?.error
                }

                let remaining = (try? store.pendingRawBatchCount()) ?? 0
                await onProgress?(uploadedRawCount, remaining, false)

                if classified.syncedBatchIds.isEmpty && classified.failedBatches.isEmpty {
                    // Server returned 200 with only transient/empty results — stop to avoid tight loop
                    break
                }
            } else {
                // Transport, auth (401), rate-limit (429), 5xx, or envelope-level error:
                // keep queued and stop draining for now without poisoning valid batches.
                failed += 1
                lastError = result.errorMessage
                backendUnreachable = true
                break
            }
        }

        guard includeSecondaryOutbox else {
            return OutboxFlushResult(
                rawBatchesSynced: uploadedRawCount,
                histBatchesSynced: uploadedHistRawCount,
                transientSkipped: transientSkipped,
                workoutsSynced: 0,
                workoutsDeleted: 0,
                pedometerBucketsSynced: 0,
                pedometerPositiveStepsUpserted: false,
                failedCount: failed,
                backendUnreachable: backendUnreachable,
                minWallClockRef: minWallClockRef,
                rawUploadSucceededAt: rawUploadSucceededAt,
                lastError: lastError,
                wasCancelled: wasCancelled
            )
        }

        // 2. Drain pending manual workouts
        if !backendUnreachable && !wasCancelled {
            let pendingWorkouts = (try? store.pendingManualWorkouts(limit: 100)) ?? []
            for workout in pendingWorkouts {
                if Task.isCancelled {
                    wasCancelled = true
                    break
                }
                let tags = (try? workout.decodedTags()) ?? []
                let payload = ManualWorkoutPayload(
                    workoutId: workout.workoutId,
                    deviceId: workout.deviceId,
                    category: workout.category,
                    startTs: BackendClient.iso8601UTC(workout.startTs),
                    endTs: BackendClient.iso8601UTC(workout.endTs),
                    srpe: workout.srpe,
                    tags: tags,
                    notes: workout.notes,
                    hrmaxUsed: workout.hrmaxUsed,
                    tzOffsetMin: workout.tzOffsetMin ?? currentTzOffsetMin,
                    recoveryProtocol: workout.recoveryProtocol,
                    activeDurationS: workout.activeDurationS
                )
                let result = await client.upsertManualWorkout(payload)
                if result.isCancelled || Task.isCancelled {
                    wasCancelled = true
                    break
                }
                if result.ok {
                    try? store.markManualWorkoutSynced(workoutId: workout.workoutId)
                    uploadedWorkoutCount += 1
                } else if let code = result.statusCode, [400, 409, 422].contains(code) {
                    try? store.markManualWorkoutFailed(
                        workoutId: workout.workoutId,
                        error: result.errorMessage ?? "HTTP \(code)"
                    )
                    failed += 1
                    lastError = result.errorMessage
                } else {
                    failed += 1
                    lastError = result.errorMessage
                    backendUnreachable = true
                    break
                }
            }
        }

        // 3. Drain pending manual workout deletion tombstones
        if !backendUnreachable && !wasCancelled {
            let pendingDeletions = (try? store.pendingManualWorkoutDeletions(limit: 100)) ?? []
            for workout in pendingDeletions {
                if Task.isCancelled {
                    wasCancelled = true
                    break
                }
                do {
                    _ = try await client.deleteManualWorkout(workoutId: workout.workoutId)
                    try? store.completeManualWorkoutDeletion(workoutId: workout.workoutId)
                    deletedWorkoutCount += 1
                } catch is CancellationError {
                    wasCancelled = true
                    break
                } catch let BackendError.httpError(code, message) {
                    if code == 404 {
                        try? store.completeManualWorkoutDeletion(workoutId: workout.workoutId)
                        deletedWorkoutCount += 1
                    } else if [400, 422].contains(code) {
                        try? store.markManualWorkoutDeletionFailed(
                            workoutId: workout.workoutId,
                            error: message
                        )
                        failed += 1
                        lastError = message
                    } else {
                        failed += 1
                        lastError = message
                        backendUnreachable = true
                        break
                    }
                } catch {
                    failed += 1
                    lastError = error.localizedDescription
                    backendUnreachable = true
                    break
                }
            }
        }

        // 3b. Collect latest CoreMotion pedometer buckets and drain `pedometer_outbox`
        //     (runs at most once per sync cycle; unchanged synced buckets are deduplicated in WhoopStore).
        if !wasCancelled {
            _ = await pedometerManager.collectNewBuckets(deviceId: deviceId, store: store)
        }
        if !backendUnreachable && !wasCancelled {
            let pendingBuckets = (try? store.pendingPedometerBuckets(deviceId: deviceId, limit: 500)) ?? []
            if !pendingBuckets.isEmpty {
                let hasPositiveSteps = pendingBuckets.contains { $0.steps > 0 }
                let wireBuckets = pendingBuckets.map { bucket in
                    PedometerBucketPayload(
                        startTs: BackendClient.iso8601UTC(TimeInterval(bucket.startTs)),
                        endTs: BackendClient.iso8601UTC(TimeInterval(bucket.endTs)),
                        steps: bucket.steps,
                        distanceM: bucket.distanceM,
                        source: bucket.source
                    )
                }
                let result = await client.ingestPedometer(
                    deviceId: deviceId,
                    buckets: wireBuckets,
                    tzOffsetMin: currentTzOffsetMin
                )
                if result.isCancelled || Task.isCancelled {
                    wasCancelled = true
                } else if result.ok {
                    let keys = pendingBuckets.map { ($0.deviceId, $0.startTs, $0.source) }
                    try? store.markPedometerBucketsSynced(keys: keys)
                    pedometerBucketsSynced += pendingBuckets.count
                    if hasPositiveSteps && (result.payload?.upserted ?? 0) > 0 {
                        pedometerPositiveStepsSynced = true
                    }
                } else if let code = result.statusCode, [400, 422].contains(code) {
                    let keys = pendingBuckets.map { ($0.deviceId, $0.startTs, $0.source) }
                    try? store.markPedometerBucketsFailed(
                        keys: keys,
                        error: result.errorMessage ?? "HTTP \(code)"
                    )
                }
                // Network / 5xx errors leave buckets queued silently for next sync
            }
        }

        return OutboxFlushResult(
            rawBatchesSynced: uploadedRawCount,
            histBatchesSynced: uploadedHistRawCount,
            transientSkipped: transientSkipped,
            workoutsSynced: uploadedWorkoutCount,
            workoutsDeleted: deletedWorkoutCount,
            pedometerBucketsSynced: pedometerBucketsSynced,
            pedometerPositiveStepsUpserted: pedometerPositiveStepsSynced,
            failedCount: failed,
            backendUnreachable: backendUnreachable,
            minWallClockRef: minWallClockRef,
            rawUploadSucceededAt: rawUploadSucceededAt,
            lastError: lastError,
            wasCancelled: wasCancelled
        )
    }

    // MARK: - Ring 3: Conditional recompute + parallel GET pulls

    func recomputeAndPullMetrics(
        deviceId: String,
        shouldRecompute: Bool,
        minWallClockRef: TimeInterval?,
        forceMetricsPull: Bool = true,
        onRecomputing: (@Sendable () async -> Void)? = nil
    ) async -> MetricsRefreshOutcome {
        let (outcome, _) = await performMetricsRecomputeAndPull(
            deviceId: deviceId,
            shouldRecompute: shouldRecompute,
            minWallClockRef: minWallClockRef,
            forceMetricsPull: forceMetricsPull,
            onRecomputing: onRecomputing
        )
        return outcome
    }

    private func performMetricsRecomputeAndPull(
        deviceId: String,
        shouldRecompute: Bool,
        minWallClockRef: TimeInterval?,
        forceMetricsPull: Bool,
        onRecomputing: (@Sendable () async -> Void)?
    ) async -> (MetricsRefreshOutcome, Int) {
        let currentTzOffsetMin = TimeZone.current.secondsFromGMT() / 60

        var recomputeAttempted = false
        var recomputeSucceeded = false
        var metricsRefreshed = 0
        var failed = 0
        var lastError: String?
        var backendUnreachable = false
        var metricsSyncedAt: Date?
        var latestWristDataAt: Date?
        var wasCancelled = false

        if shouldRecompute && !wasCancelled {
            recomputeAttempted = true
            await onRecomputing?()

            let (startDay, todayDay) = Self.recomputeDayWindow(
                minWallClockRef: minWallClockRef,
                now: Date()
            )
            do {
                _ = try await client.recomputeMetrics(
                    deviceId: deviceId,
                    startDay: startDay,
                    endDay: todayDay,
                    tzOffsetMin: currentTzOffsetMin
                )
                recomputeSucceeded = true
            } catch is CancellationError {
                wasCancelled = true
            } catch let BackendError.httpError(code, message) {
                failed += 1
                lastError = message
                if code == 401 || code >= 500 {
                    backendUnreachable = true
                }
            } catch {
                failed += 1
                lastError = error.localizedDescription
                backendUnreachable = true
            }
        }

        // 5. Parallel GET pulls: daily metrics, profile, workouts, devices (`latest_hr_ts`),
        //    followed by incremental sleep detail pull (newest night + uncached nights only).
        var pulledDays: [DailyMetricPayload] = []
        if !backendUnreachable && !wasCancelled,
           (forceMetricsPull || shouldRecompute) {
            async let dailyTask = fetchDailyMetricsResult(deviceId: deviceId)
            async let profileTask = fetchProfileOptional(deviceId: deviceId)
            async let workoutsTask = fetchWorkoutsOptional(deviceId: deviceId)
            async let devicesWristTask = fetchLatestWristTimestampOptional(deviceId: deviceId)

            let (dailyOutcome, profileOpt, workoutsOpt, wristDateOpt) = await (
                dailyTask,
                profileTask,
                workoutsTask,
                devicesWristTask
            )

            switch dailyOutcome {
            case .success(let response):
                try? store.saveCachedDailyMetrics(response.items)
                pulledDays = response.items
                metricsRefreshed = response.items.count
                metricsSyncedAt = Date()
            case .cancelled:
                wasCancelled = true
            case .httpFailure(let code, let message):
                failed += 1
                lastError = message
                if code == 401 || code >= 500 {
                    backendUnreachable = true
                }
            case .transportFailure(let message):
                failed += 1
                lastError = message
                backendUnreachable = true
            }

            if let wristDateOpt {
                latestWristDataAt = wristDateOpt
            }

            if !backendUnreachable && !wasCancelled {
                if let profile = profileOpt {
                    saveFetchedProfile(profile, latestDays: pulledDays)
                }
                if let workouts = workoutsOpt {
                    mergeFetchedWorkouts(workouts, deviceId: deviceId)
                }
                await pullRecentSleepDetails(deviceId: deviceId, latestDays: pulledDays)
            }
        }

        return (
            MetricsRefreshOutcome(
                recomputeAttempted: recomputeAttempted,
                recomputeSucceeded: recomputeSucceeded,
                metricsRefreshed: metricsRefreshed,
                metricsSyncedAt: metricsSyncedAt,
                latestWristDataAt: latestWristDataAt,
                backendUnreachable: backendUnreachable,
                lastError: lastError,
                wasCancelled: wasCancelled
            ),
            failed
        )
    }

    private static func recomputeDayWindow(
        minWallClockRef: TimeInterval?,
        now: Date
    ) -> (startDay: String, endDay: String) {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = .current

        let todayStart = calendar.startOfDay(for: now)
        let twoDaysAgo = calendar.date(byAdding: .day, value: -2, to: todayStart) ?? todayStart

        let startDate: Date
        if let minWallClockRef {
            let minBatchDayStart = calendar.startOfDay(for: Date(timeIntervalSince1970: minWallClockRef))
            let minBatchMinusOne = calendar.date(byAdding: .day, value: -1, to: minBatchDayStart) ?? minBatchDayStart
            startDate = min(minBatchMinusOne, twoDaysAgo)
        } else {
            startDate = twoDaysAgo
        }

        let formatter = DateFormatter()
        formatter.calendar = calendar
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.timeZone = calendar.timeZone
        formatter.dateFormat = "yyyy-MM-dd"

        return (formatter.string(from: startDate), formatter.string(from: todayStart))
    }

    // MARK: - Parallel Secondary Pulls (Offline-Safe)

    private enum DailyMetricsPullOutcome: Sendable {
        case success(DailyMetricsListResponse)
        case cancelled
        case httpFailure(Int, String)
        case transportFailure(String)
    }

    private func fetchDailyMetricsResult(deviceId: String) async -> DailyMetricsPullOutcome {
        do {
            let res = try await client.fetchDailyMetrics(deviceId: deviceId, limit: 14)
            return .success(res)
        } catch is CancellationError {
            return .cancelled
        } catch let BackendError.httpError(code, message) {
            return .httpFailure(code, message)
        } catch {
            return .transportFailure(error.localizedDescription)
        }
    }

    private func fetchProfileOptional(deviceId: String) async -> UserProfileResponse? {
        try? await client.fetchProfile(deviceId: deviceId)
    }

    private func fetchWorkoutsOptional(deviceId: String) async -> WorkoutsListResponse? {
        try? await client.fetchWorkouts(deviceId: deviceId, limit: 50)
    }

    private func fetchLatestWristTimestampOptional(deviceId: String) async -> Date? {
        guard let response = try? await client.fetchDevices() else { return nil }
        let matched = response.items.first(where: { $0.deviceId.caseInsensitiveCompare(deviceId) == .orderedSame })
            ?? response.items.first
        guard let tsString = matched?.latestHrTs,
              let epoch = BackendClient.parseISO8601(tsString) else {
            return nil
        }
        return Date(timeIntervalSince1970: epoch)
    }

    private func saveFetchedProfile(_ profile: UserProfileResponse, latestDays: [DailyMetricPayload]) {
        let derivedHrMax = Self.deriveHrMax(
            birthDate: profile.birthDate,
            latestDays: latestDays
        )
        let record = CachedProfileRecord(
            deviceId: profile.deviceId,
            hrmaxUsed: derivedHrMax,
            hrmaxOverride: profile.hrmaxOverride,
            sleepTargetMin: profile.sleepTargetMin,
            updatedAt: Date().timeIntervalSince1970
        )
        try? store.saveCachedProfile(record)
    }

    private func mergeFetchedWorkouts(_ response: WorkoutsListResponse, deviceId: String) {
        let nowTs = Date().timeIntervalSince1970
        let mapped: [ManualWorkoutRecord] = response.items.compactMap { item in
            guard let startTs = BackendClient.parseISO8601(item.startTs),
                  let endTs = BackendClient.parseISO8601(item.endTs) else {
                return nil
            }
            return try? ManualWorkoutRecord(
                workoutId: item.workoutId,
                deviceId: deviceId,
                category: WorkoutCategory(rawOrLegacy: item.category).rawValue,
                startTs: startTs,
                endTs: endTs,
                srpe: item.srpe,
                tags: item.tags,
                notes: item.notes,
                hrmaxUsed: item.hrmaxUsed,
                createdAt: startTs,
                syncedAt: nowTs,
                tzOffsetMin: item.tzOffsetMin,
                recoveryProtocol: item.recoveryProtocol,
                activeDurationS: item.activeDurationS,
                caloriesKcal: item.caloriesKcal,
                avgHr: item.avgHr,
                strain: item.strain
            )
        }
        _ = try? store.mergeRemoteWorkouts(mapped, syncedAt: nowTs)
    }

    /// Refreshes 30s sleep detail ONLY for the newest night (`candidateDays.first`)
    /// plus any among the latest 5 nights not yet cached in local GRDB.
    private func pullRecentSleepDetails(deviceId: String, latestDays: [DailyMetricPayload]) async {
        let candidateDays: [String]
        if !latestDays.isEmpty {
            candidateDays = latestDays
                .filter { ($0.totalSleepMin ?? 0) > 0 || !$0.sleepSessions.isEmpty }
                .prefix(5)
                .map(\.day)
        } else {
            let cached = (try? store.cachedDailyMetrics(deviceId: deviceId, limit: 5)) ?? []
            candidateDays = cached.map(\.day)
        }

        guard let newestDay = candidateDays.first else { return }
        let daysToFetch = candidateDays.filter { day in
            if day == newestDay { return true }
            return (try? store.hasCachedSleepDetail(deviceId: deviceId, day: day)) != true
        }

        for day in daysToFetch {
            if Task.isCancelled { break }
            do {
                let detail = try await client.fetchSleepDetail(deviceId: deviceId, day: day)
                let record = try CachedSleepDetailRecord(
                    deviceId: deviceId,
                    day: day,
                    payload: detail,
                    updatedAt: Date().timeIntervalSince1970
                )
                try store.saveCachedSleepDetail(record, keepLatest: 7)
            } catch {
                // 404 (no sleep session for that night) or offline error: continue gracefully
            }
        }
    }

    private static func deriveHrMax(birthDate: String?, latestDays: [DailyMetricPayload]) -> Double? {
        // Prefer server-reported hrmaxUsed from recent workouts if present
        for day in latestDays {
            if let used = day.workouts.compactMap(\.hrmaxUsed).first, used >= 120 && used <= 230 {
                return used
            }
        }
        // Fallback: Tanaka formula (208 - 0.7 * age) from profile birth_date
        guard let birthDate else { return nil }
        let formatter = DateFormatter()
        formatter.calendar = Calendar(identifier: .gregorian)
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.dateFormat = "yyyy-MM-dd"
        guard let dob = formatter.date(from: birthDate) else { return nil }
        let years = Calendar(identifier: .gregorian).dateComponents([.year], from: dob, to: Date()).year ?? 0
        guard years >= 10 && years <= 100 else { return nil }
        return (208.0 - 0.7 * Double(years)).rounded()
    }
}
