import Foundation
import GRDB

/// Local SQLite (GRDB) store for offline-first BLE raw capture, backfill watermarks,
/// manual workouts, and cached server-computed metrics.
public final class WhoopStore: Sendable {
    private let dbQueue: DatabaseQueue

    /// Open a persistent on-disk SQLite database at `path` (creating parent dirs if needed).
    public init(path: String) throws {
        let url = URL(fileURLWithPath: path)
        let dirURL = url.deletingLastPathComponent()
        try FileManager.default.createDirectory(
            at: dirURL,
            withIntermediateDirectories: true
        )
        Self.applyBackgroundSafeFileProtection(toPath: dirURL.path)
        var config = Configuration()
        config.prepareDatabase { db in
            try db.execute(sql: "PRAGMA journal_mode = WAL;")
            try db.execute(sql: "PRAGMA synchronous = NORMAL;")
        }
        self.dbQueue = try DatabaseQueue(path: path, configuration: config)
        Self.applyBackgroundSafeFileProtection(toDatabasePath: path)
        try Self.migrator.migrate(dbQueue)
        _ = try? self.repairFalseQuarantinedBatches()
        Self.applyBackgroundSafeFileProtection(toDatabasePath: path)
    }

    /// Open an ephemeral in-memory SQLite database (for unit tests).
    public init(inMemory: Bool = true) throws {
        precondition(inMemory, "Use init(path:) for on-disk databases")
        self.dbQueue = try DatabaseQueue()
        try Self.migrator.migrate(dbQueue)
        _ = try? self.repairFalseQuarantinedBatches()
    }

    /// Default App Support database path inside the iOS sandbox.
    public static func defaultDatabasePath() throws -> String {
        let support = try FileManager.default.url(
            for: .applicationSupportDirectory,
            in: .userDomainMask,
            appropriateFor: nil,
            create: true
        )
        applyBackgroundSafeFileProtection(toPath: support.path)
        return support.appendingPathComponent("whoop_local.sqlite").path
    }

    /// Sets `FileProtectionType.completeUntilFirstUserAuthentication` on iOS so overnight
    /// `bluetooth-central`, `BGAppRefreshTask`, and `BGProcessingTask` wakes can safely read/write
    /// SQLite + WAL while the iPhone screen is locked.
    public static func applyBackgroundSafeFileProtection(toPath path: String) {
        #if os(iOS)
        try? FileManager.default.setAttributes(
            [.protectionKey: FileProtectionType.completeUntilFirstUserAuthentication],
            ofItemAtPath: path
        )
        #endif
    }

    public static func applyBackgroundSafeFileProtection(toDatabasePath dbPath: String) {
        #if os(iOS)
        for candidate in [dbPath, dbPath + "-wal", dbPath + "-shm"] where FileManager.default.fileExists(atPath: candidate) {
            applyBackgroundSafeFileProtection(toPath: candidate)
        }
        #endif
    }

    private static var migrator: DatabaseMigrator {
        var migrator = DatabaseMigrator()

        migrator.registerMigration("v1_initial") { db in
            try db.create(table: "raw_outbox") { t in
                t.column("batchId", .text).primaryKey()
                t.column("deviceId", .text).notNull()
                t.column("deviceClockRef", .integer).notNull()
                t.column("wallClockRef", .double).notNull()
                t.column("framesB64JSON", .text).notNull()
                t.column("packetCount", .integer).notNull()
                t.column("firmwareVersion", .text)
                t.column("mac", .text)
                t.column("deviceName", .text)
                t.column("createdAt", .double).notNull()
                t.column("syncedAt", .double)
            }
            try db.create(index: "raw_outbox_pending_idx", on: "raw_outbox", columns: ["syncedAt", "createdAt"])

            try db.create(table: "backfill_cursors") { t in
                t.column("deviceId", .text).primaryKey()
                t.column("lastTrim", .integer).notNull().defaults(to: 0)
                t.column("lastClockSyncAt", .double)
                t.column("lastFirmwareVersion", .text)
                t.column("updatedAt", .double).notNull()
            }

            try db.create(table: "manual_workouts") { t in
                t.column("workoutId", .text).primaryKey()
                t.column("deviceId", .text).notNull()
                t.column("category", .text).notNull()
                t.column("startTs", .double).notNull()
                t.column("endTs", .double).notNull()
                t.column("srpe", .integer)
                t.column("tagsJSON", .text).notNull().defaults(to: "[]")
                t.column("notes", .text)
                t.column("hrmaxUsed", .double)
                t.column("createdAt", .double).notNull()
                t.column("syncedAt", .double)
            }
            try db.create(index: "manual_workouts_pending_idx", on: "manual_workouts", columns: ["syncedAt", "startTs"])

            try db.create(table: "cached_daily_metrics") { t in
                t.column("deviceId", .text).notNull()
                t.column("day", .text).notNull()
                t.column("formulaVersion", .text).notNull()
                t.column("payloadJSON", .text).notNull()
                t.column("updatedAt", .double).notNull()
                t.primaryKey(["deviceId", "day"])
            }
        }

        migrator.registerMigration("v2_outbox_poison_guard") { db in
            try db.alter(table: "raw_outbox") { t in
                t.add(column: "failedAt", .double)
                t.add(column: "lastError", .text)
            }
            try db.alter(table: "manual_workouts") { t in
                t.add(column: "failedAt", .double)
                t.add(column: "lastError", .text)
            }
        }

        migrator.registerMigration("v3_wave_a_metrics_and_deletions") { db in
            try db.alter(table: "raw_outbox") { t in
                t.add(column: "tzOffsetMin", .integer)
            }
            try db.alter(table: "manual_workouts") { t in
                t.add(column: "tzOffsetMin", .integer)
                t.add(column: "recoveryProtocol", .text).notNull().defaults(to: "unknown")
                t.add(column: "activeDurationS", .integer)
                t.add(column: "deletedAt", .double)
                t.add(column: "deleteSyncedAt", .double)
            }
            try db.alter(table: "cached_daily_metrics") { t in
                t.add(column: "recovery", .double)
                t.add(column: "recoveryBand", .text)
                t.add(column: "calibrating", .integer).notNull().defaults(to: 0)
                t.add(column: "provisional", .integer).notNull().defaults(to: 0)
                t.add(column: "confidence", .text)
                t.add(column: "sleepPerformancePct", .double)
                t.add(column: "totalSleepMin", .double)
                t.add(column: "sleepTargetMin", .integer)
                t.add(column: "restingHr", .double)
                t.add(column: "avgHrv", .double)
                t.add(column: "strain", .double)
                t.add(column: "hybridLoad", .double)
                t.add(column: "wornPct", .double)
            }
        }

        migrator.registerMigration("v4_pedometer_and_bulk_sync") { db in
            try db.create(table: "pedometer_outbox") { t in
                t.column("deviceId", .text).notNull()
                t.column("startTs", .integer).notNull()
                t.column("endTs", .integer).notNull()
                t.column("steps", .integer).notNull()
                t.column("distanceM", .double)
                t.column("source", .text).notNull().defaults(to: "iphone_coremotion")
                t.column("createdAt", .double).notNull()
                t.column("syncedAt", .double)
                t.column("failedAt", .double)
                t.column("lastError", .text)
                t.primaryKey(["deviceId", "startTs", "source"])
            }
            try db.create(
                index: "pedometer_outbox_pending_idx",
                on: "pedometer_outbox",
                columns: ["syncedAt", "failedAt", "startTs"]
            )
            try db.create(
                index: "raw_outbox_pending_failed_idx",
                on: "raw_outbox",
                columns: ["syncedAt", "failedAt", "createdAt"]
            )
        }

        migrator.registerMigration("v5_profile_and_sleep_cache") { db in
            try db.create(table: "cached_profile") { t in
                t.column("deviceId", .text).primaryKey()
                t.column("hrmaxUsed", .double)
                t.column("hrmaxOverride", .double)
                t.column("sleepTargetMin", .integer)
                t.column("updatedAt", .double).notNull()
            }

            try db.create(table: "cached_sleep_details") { t in
                t.column("deviceId", .text).notNull()
                t.column("day", .text).notNull()
                t.column("payloadJson", .text).notNull()
                t.column("updatedAt", .double).notNull()
                t.primaryKey(["deviceId", "day"])
            }

            try db.create(table: "deleted_workouts") { t in
                t.column("workoutId", .text).primaryKey()
                t.column("deletedAt", .double).notNull()
            }

            try db.alter(table: "manual_workouts") { t in
                t.add(column: "caloriesKcal", .double)
                t.add(column: "avgHr", .double)
                t.add(column: "strain", .double)
            }
        }

        return migrator
    }

    // MARK: - Raw Outbox (Idempotent)

    /// Enqueue a raw BLE batch idempotently. Returns `true` if newly inserted, `false` if `batchId` already existed.
    @discardableResult
    public func enqueueRawBatch(_ record: RawOutboxRecord) throws -> Bool {
        try dbQueue.write { db in
            let existed = try RawOutboxRecord.exists(db, key: record.batchId)
            if existed { return false }
            try record.insert(db)
            return true
        }
    }

    /// Enqueue a raw BLE batch and update the backfill cursor atomically in a single SQLite write transaction.
    /// Returns `true` if the batch was newly inserted, `false` if `batchId` already existed.
    @discardableResult
    public func enqueueRawBatchAndSaveCursor(
        _ batch: RawOutboxRecord,
        cursor: BackfillCursorRecord
    ) throws -> Bool {
        try enqueueRawBatchAndSaveCursor(Optional(batch), cursor: cursor)
    }

    /// Optional-batch atomic variant used when a historical chunk commits with zero data frames
    /// but still advances `lastTrim`.
    @discardableResult
    public func enqueueRawBatchAndSaveCursor(
        _ batch: RawOutboxRecord?,
        cursor: BackfillCursorRecord
    ) throws -> Bool {
        try dbQueue.write { db in
            var inserted = false
            if let batch {
                let existed = try RawOutboxRecord.exists(db, key: batch.batchId)
                if !existed {
                    try batch.insert(db)
                    inserted = true
                }
            }
            try cursor.save(db)
            return inserted
        }
    }

    public func pendingRawBatches(limit: Int = 50) throws -> [RawOutboxRecord] {
        try dbQueue.read { db in
            try RawOutboxRecord
                .filter(Column("syncedAt") == nil && Column("failedAt") == nil)
                .order(Column("createdAt").asc)
                .limit(limit)
                .fetchAll(db)
        }
    }

    public func pendingRawBatchCount() throws -> Int {
        try dbQueue.read { db in
            try RawOutboxRecord
                .filter(Column("syncedAt") == nil && Column("failedAt") == nil)
                .fetchCount(db)
        }
    }

    public func failedRawBatchCount() throws -> Int {
        try dbQueue.read { db in
            try Int.fetchOne(
                db,
                sql: "SELECT COUNT(*) FROM raw_outbox WHERE failedAt IS NOT NULL AND syncedAt IS NULL"
            ) ?? 0
        }
    }

    public func markRawBatchSynced(batchId: String, at timestamp: TimeInterval = Date().timeIntervalSince1970) throws {
        try markRawBatchesSynced(batchIds: [batchId], at: timestamp)
    }

    /// Marks multiple raw batches synced in a single GRDB write transaction.
    public func markRawBatchesSynced(batchIds: [String], at date: Date) throws {
        try markRawBatchesSynced(batchIds: batchIds, at: date.timeIntervalSince1970)
    }

    /// Marks multiple raw batches synced in a single GRDB write transaction.
    public func markRawBatchesSynced(batchIds: [String], at timestamp: TimeInterval = Date().timeIntervalSince1970) throws {
        guard !batchIds.isEmpty else { return }
        try dbQueue.write { db in
            // Chunk to stay well under SQLite's SQLITE_MAX_VARIABLE_NUMBER limit.
            let chunkSize = 400
            var idx = 0
            while idx < batchIds.count {
                let slice = Array(batchIds[idx..<min(idx + chunkSize, batchIds.count)])
                try RawOutboxRecord
                    .filter(slice.contains(Column("batchId")))
                    .updateAll(
                        db,
                        Column("syncedAt").set(to: timestamp),
                        Column("lastError").set(to: nil)
                    )
                idx += chunkSize
            }
        }
    }

    public func markRawBatchFailed(batchId: String, error: String, at timestamp: TimeInterval = Date().timeIntervalSince1970) throws {
        try markRawBatchesFailed([RawBulkClassification.Failure(batchId: batchId, error: error)], at: timestamp)
    }

    /// Quarantines multiple permanently rejected batches in a single GRDB write transaction.
    public func markRawBatchesFailed(
        _ failures: [RawBulkClassification.Failure],
        at timestamp: TimeInterval = Date().timeIntervalSince1970
    ) throws {
        guard !failures.isEmpty else { return }
        try dbQueue.write { db in
            for failure in failures {
                try db.execute(
                    sql: "UPDATE raw_outbox SET failedAt = ?, lastError = ? WHERE batchId = ? AND syncedAt IS NULL",
                    arguments: [timestamp, failure.error, failure.batchId]
                )
            }
        }
    }

    /// Repairs legacy false-quarantine rows: a batch that already has `syncedAt` can never be
    /// legitimately failed, so clear `failedAt`/`lastError`. Runs automatically in `init`.
    @discardableResult
    public func repairFalseQuarantinedBatches() throws -> Int {
        try dbQueue.write { db in
            try db.execute(
                sql: "UPDATE raw_outbox SET failedAt = NULL, lastError = NULL WHERE syncedAt IS NOT NULL AND failedAt IS NOT NULL"
            )
            return db.changesCount
        }
    }

    /// Clears quarantine on genuinely failed unsynced batches so they are retried
    /// ("Riprova batch in errore" diagnostic action).
    @discardableResult
    public func retryFailedRawBatches() throws -> Int {
        try dbQueue.write { db in
            try db.execute(
                sql: "UPDATE raw_outbox SET failedAt = NULL, lastError = NULL WHERE syncedAt IS NULL AND failedAt IS NOT NULL"
            )
            return db.changesCount
        }
    }

    @discardableResult
    public func pruneSyncedRawBatches(olderThan cutoff: TimeInterval) throws -> Int {
        try dbQueue.write { db in
            try RawOutboxRecord
                .filter(Column("syncedAt") != nil && Column("syncedAt") < cutoff)
                .deleteAll(db)
        }
    }

    // MARK: - Backfill Cursors

    public func cursor(for deviceId: String) throws -> BackfillCursorRecord? {
        try dbQueue.read { db in
            try BackfillCursorRecord.fetchOne(db, key: deviceId)
        }
    }

    public func saveCursor(_ cursor: BackfillCursorRecord) throws {
        try dbQueue.write { db in
            try cursor.save(db)
        }
    }

    // MARK: - Manual Workouts

    public func upsertManualWorkout(_ workout: ManualWorkoutRecord) throws {
        try dbQueue.write { db in
            try workout.save(db)
        }
    }

    public func pendingManualWorkouts(limit: Int = 50) throws -> [ManualWorkoutRecord] {
        try dbQueue.read { db in
            try ManualWorkoutRecord
                .filter(Column("syncedAt") == nil && Column("failedAt") == nil && Column("deletedAt") == nil)
                .order(Column("startTs").asc)
                .limit(limit)
                .fetchAll(db)
        }
    }

    public func recentManualWorkouts(limit: Int = 20) throws -> [ManualWorkoutRecord] {
        try dbQueue.read { db in
            try ManualWorkoutRecord
                .filter(Column("deletedAt") == nil)
                .order(Column("startTs").desc)
                .limit(limit)
                .fetchAll(db)
        }
    }

    public func markManualWorkoutSynced(workoutId: String, at timestamp: TimeInterval = Date().timeIntervalSince1970) throws {
        try dbQueue.write { db in
            try db.execute(
                sql: "UPDATE manual_workouts SET syncedAt = ?, lastError = NULL WHERE workoutId = ?",
                arguments: [timestamp, workoutId]
            )
        }
    }

    public func markManualWorkoutFailed(workoutId: String, error: String, at timestamp: TimeInterval = Date().timeIntervalSince1970) throws {
        try dbQueue.write { db in
            try db.execute(
                sql: "UPDATE manual_workouts SET failedAt = ?, lastError = ? WHERE workoutId = ?",
                arguments: [timestamp, error, workoutId]
            )
        }
    }

    /// Marks a manual workout as deleted offline-safely.
    /// Records a tombstone in `deleted_workouts` so remote `/v1/workouts` read-sync never resurrects it.
    /// Unsynced rows are deleted immediately; synced rows remain marked in `manual_workouts` until
    /// `completeManualWorkoutDeletion(workoutId:)` runs after server confirmation.
    public func markManualWorkoutDeleted(workoutId: String, at timestamp: TimeInterval = Date().timeIntervalSince1970) throws {
        try dbQueue.write { db in
            try DeletedWorkoutTombstoneRecord(workoutId: workoutId, deletedAt: timestamp).save(db)
            guard let existing = try ManualWorkoutRecord.fetchOne(db, key: workoutId) else { return }
            if existing.syncedAt == nil {
                try db.execute(
                    sql: "DELETE FROM manual_workouts WHERE workoutId = ?",
                    arguments: [workoutId]
                )
            } else {
                try db.execute(
                    sql: "UPDATE manual_workouts SET deletedAt = ?, deleteSyncedAt = NULL, failedAt = NULL, lastError = NULL WHERE workoutId = ?",
                    arguments: [timestamp, workoutId]
                )
            }
        }
    }

    /// Explicitly records a deleted workout tombstone (prevents remote `/v1/workouts` resurrection).
    public func recordDeletedWorkoutTombstone(workoutId: String, at timestamp: TimeInterval = Date().timeIntervalSince1970) throws {
        try dbQueue.write { db in
            try DeletedWorkoutTombstoneRecord(workoutId: workoutId, deletedAt: timestamp).save(db)
        }
    }

    /// Merges remote workouts pulled from `GET /v1/workouts` into local `manual_workouts`.
    /// Strict precedence:
    /// 1. NEVER resurrect any `workoutId` present in `deleted_workouts` tombstones or with `deletedAt != nil`.
    /// 2. NEVER overwrite a local workout with `syncedAt == nil` (pending local outbox).
    /// 3. Upsert all other remote workouts (including Web App creations/edits).
    @discardableResult
    public func mergeRemoteWorkouts(_ remote: [ManualWorkoutRecord], syncedAt defaultSyncedAt: TimeInterval = Date().timeIntervalSince1970) throws -> Int {
        guard !remote.isEmpty else { return 0 }
        return try dbQueue.write { db in
            let tombstoneIds = Set(
                try String.fetchAll(db, sql: "SELECT workoutId FROM deleted_workouts")
            )
            var upserted = 0
            for item in remote {
                if tombstoneIds.contains(item.workoutId) {
                    continue
                }
                if let existing = try ManualWorkoutRecord.fetchOne(db, key: item.workoutId) {
                    if existing.deletedAt != nil {
                        continue
                    }
                    if existing.syncedAt == nil {
                        continue
                    }
                }
                var toSave = item
                if toSave.syncedAt == nil {
                    toSave.syncedAt = defaultSyncedAt
                }
                toSave.deletedAt = nil
                toSave.deleteSyncedAt = nil
                toSave.failedAt = nil
                toSave.lastError = nil
                try toSave.save(db)
                upserted += 1
            }
            return upserted
        }
    }

    public func pendingManualWorkoutDeletions(limit: Int = 50) throws -> [ManualWorkoutRecord] {
        try dbQueue.read { db in
            try ManualWorkoutRecord
                .filter(Column("deletedAt") != nil && Column("deleteSyncedAt") == nil && Column("failedAt") == nil)
                .order(Column("deletedAt").asc)
                .limit(limit)
                .fetchAll(db)
        }
    }

    public func completeManualWorkoutDeletion(workoutId: String) throws {
        try dbQueue.write { db in
            try db.execute(
                sql: "DELETE FROM manual_workouts WHERE workoutId = ?",
                arguments: [workoutId]
            )
        }
    }

    public func markManualWorkoutDeletionFailed(workoutId: String, error: String, at timestamp: TimeInterval = Date().timeIntervalSince1970) throws {
        try dbQueue.write { db in
            try db.execute(
                sql: "UPDATE manual_workouts SET failedAt = ?, lastError = ? WHERE workoutId = ?",
                arguments: [timestamp, error, workoutId]
            )
        }
    }

    // MARK: - Cached Daily Metrics

    public func saveCachedDailyMetric(_ metric: CachedDailyMetricRecord) throws {
        try dbQueue.write { db in
            try metric.save(db)
        }
    }

    public func saveCachedDailyMetrics(_ payloads: [DailyMetricPayload], updatedAt: TimeInterval = Date().timeIntervalSince1970) throws {
        guard !payloads.isEmpty else { return }
        let records = try payloads.map { try CachedDailyMetricRecord(from: $0, updatedAt: updatedAt) }
        try dbQueue.write { db in
            for record in records {
                try record.save(db)
            }
        }
    }

    public func cachedDailyMetrics(deviceId: String, limit: Int = 14) throws -> [CachedDailyMetricRecord] {
        try dbQueue.read { db in
            try CachedDailyMetricRecord
                .filter(Column("deviceId") == deviceId)
                .order(Column("day").desc)
                .limit(limit)
                .fetchAll(db)
        }
    }

    public func cachedDailyMetric(deviceId: String, day: String) throws -> CachedDailyMetricRecord? {
        try dbQueue.read { db in
            try CachedDailyMetricRecord
                .filter(Column("deviceId") == deviceId && Column("day") == day)
                .fetchOne(db)
        }
    }

    public func latestCachedDailyMetric(deviceId: String) throws -> CachedDailyMetricRecord? {
        try dbQueue.read { db in
            try CachedDailyMetricRecord
                .filter(Column("deviceId") == deviceId)
                .order(Column("day").desc)
                .fetchOne(db)
        }
    }

    // MARK: - Pedometer Outbox

    /// Upserts CoreMotion 15-min pedometer buckets into `pedometer_outbox`.
    /// Skips re-queueing an already-synced bucket when `steps`, `endTs`, and `distanceM` are unchanged,
    /// avoiding redundant HTTP uploads and recomputes on back-to-back foreground syncs.
    @discardableResult
    public func upsertPedometerBuckets(_ buckets: [PedometerOutboxRecord]) throws -> Int {
        guard !buckets.isEmpty else { return 0 }
        return try dbQueue.write { db in
            var mutated = 0
            for bucket in buckets {
                if bucket.syncedAt == nil,
                   let existing = try PedometerOutboxRecord
                       .filter(
                           Column("deviceId") == bucket.deviceId &&
                           Column("startTs") == bucket.startTs &&
                           Column("source") == bucket.source
                       )
                       .fetchOne(db),
                   existing.syncedAt != nil,
                   existing.steps == bucket.steps,
                   existing.endTs == bucket.endTs,
                   Self.optionalDoublesEqual(existing.distanceM, bucket.distanceM, tolerance: 0.05) {
                    continue
                }
                try bucket.save(db)
                mutated += 1
            }
            return mutated
        }
    }

    private static func optionalDoublesEqual(_ lhs: Double?, _ rhs: Double?, tolerance: Double) -> Bool {
        switch (lhs, rhs) {
        case (nil, nil):
            return true
        case let (a?, b?):
            return abs(a - b) <= tolerance
        default:
            return false
        }
    }

    public func latestPedometerBucketStartTs(deviceId: String, source: String = "iphone_coremotion") throws -> Int64? {
        try dbQueue.read { db in
            try Int64.fetchOne(
                db,
                sql: "SELECT MAX(startTs) FROM pedometer_outbox WHERE deviceId = ? AND source = ?",
                arguments: [deviceId, source]
            )
        }
    }

    public func pendingPedometerBuckets(deviceId: String? = nil, limit: Int = 500) throws -> [PedometerOutboxRecord] {
        try dbQueue.read { db in
            var query = PedometerOutboxRecord
                .filter(Column("syncedAt") == nil && Column("failedAt") == nil)
            if let deviceId {
                query = query.filter(Column("deviceId") == deviceId)
            }
            return try query
                .order(Column("startTs").asc)
                .limit(limit)
                .fetchAll(db)
        }
    }

    public func markPedometerBucketsSynced(
        keys: [(deviceId: String, startTs: Int64, source: String)],
        at timestamp: TimeInterval = Date().timeIntervalSince1970
    ) throws {
        guard !keys.isEmpty else { return }
        try dbQueue.write { db in
            for key in keys {
                try db.execute(
                    sql: "UPDATE pedometer_outbox SET syncedAt = ?, lastError = NULL WHERE deviceId = ? AND startTs = ? AND source = ?",
                    arguments: [timestamp, key.deviceId, key.startTs, key.source]
                )
            }
        }
    }

    public func markPedometerBucketsFailed(
        keys: [(deviceId: String, startTs: Int64, source: String)],
        error: String,
        at timestamp: TimeInterval = Date().timeIntervalSince1970
    ) throws {
        guard !keys.isEmpty else { return }
        try dbQueue.write { db in
            for key in keys {
                try db.execute(
                    sql: "UPDATE pedometer_outbox SET failedAt = ?, lastError = ? WHERE deviceId = ? AND startTs = ? AND source = ?",
                    arguments: [timestamp, error, key.deviceId, key.startTs, key.source]
                )
            }
        }
    }

    // MARK: - Cached Profile (HRmax & Sleep Target)

    public func saveCachedProfile(_ profile: CachedProfileRecord) throws {
        try dbQueue.write { db in
            try profile.save(db)
        }
    }

    public func loadCachedProfile(deviceId: String) throws -> CachedProfileRecord? {
        try dbQueue.read { db in
            try CachedProfileRecord.fetchOne(db, key: deviceId)
        }
    }

    // MARK: - Cached Sleep Details (Latest 7 Nights)

    public func saveCachedSleepDetail(_ detail: CachedSleepDetailRecord, keepLatest: Int = 7) throws {
        try dbQueue.write { db in
            try detail.save(db)
            let keep = max(1, keepLatest)
            try db.execute(
                sql: """
                DELETE FROM cached_sleep_details
                WHERE deviceId = ?
                  AND day NOT IN (
                    SELECT day FROM cached_sleep_details
                    WHERE deviceId = ?
                    ORDER BY day DESC
                    LIMIT ?
                  )
                """,
                arguments: [detail.deviceId, detail.deviceId, keep]
            )
        }
    }

    public func loadCachedSleepDetail(deviceId: String, day: String) throws -> CachedSleepDetailRecord? {
        try dbQueue.read { db in
            try CachedSleepDetailRecord
                .filter(Column("deviceId") == deviceId && Column("day") == day)
                .fetchOne(db)
        }
    }

    public func hasCachedSleepDetail(deviceId: String, day: String) throws -> Bool {
        try dbQueue.read { db in
            let found = try Int.fetchOne(
                db,
                sql: "SELECT 1 FROM cached_sleep_details WHERE deviceId = ? AND day = ? LIMIT 1",
                arguments: [deviceId, day]
            )
            return found != nil
        }
    }

    public func latestCachedSleepDetail(deviceId: String) throws -> CachedSleepDetailRecord? {
        try dbQueue.read { db in
            try CachedSleepDetailRecord
                .filter(Column("deviceId") == deviceId)
                .order(Column("day").desc)
                .fetchOne(db)
        }
    }
}
