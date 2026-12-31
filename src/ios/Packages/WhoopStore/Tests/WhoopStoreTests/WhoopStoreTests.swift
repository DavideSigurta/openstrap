import Foundation
import GRDB
import XCTest
@testable import WhoopStore

final class WhoopStoreTests: XCTestCase {
    func testRawOutboxIdempotencySyncAndPrune() throws {
        let store = try WhoopStore(inMemory: true)

        let batch = try RawOutboxRecord(
            batchId: "hist-DEMO-STRAP-01-0001",
            deviceId: "DEMO-STRAP-01",
            deviceClockRef: 1_765_380_000,
            wallClockRef: 1_765_380_000,
            framesB64: ["qgoAgiMBDgECA7fRuEc="],
            firmwareVersion: "41.16.1.0",
            createdAt: 1_000
        )

        // First enqueue inserts; duplicate enqueue is ignored idempotently
        XCTAssertTrue(try store.enqueueRawBatch(batch))
        XCTAssertFalse(try store.enqueueRawBatch(batch))
        XCTAssertEqual(try store.pendingRawBatchCount(), 1)

        let pending = try store.pendingRawBatches()
        XCTAssertEqual(pending.count, 1)
        XCTAssertEqual(try pending[0].decodedFramesB64(), ["qgoAgiMBDgECA7fRuEc="])

        // Mark synced removes from pending queue
        try store.markRawBatchSynced(batchId: batch.batchId, at: 2_000)
        XCTAssertEqual(try store.pendingRawBatchCount(), 0)

        // Prune deletes old synced rows only
        XCTAssertEqual(try store.pruneSyncedRawBatches(olderThan: 1_500), 0)
        XCTAssertEqual(try store.pruneSyncedRawBatches(olderThan: 2_500), 1)
    }

    func testPoisonPillBatchQuarantinedWithoutBlockingNextBatch() throws {
        let store = try WhoopStore(inMemory: true)
        let bad = try RawOutboxRecord(
            batchId: "bad-409",
            deviceId: "DEMO-STRAP-01",
            deviceClockRef: 1_765_380_000,
            wallClockRef: 1_765_380_000,
            framesB64: ["AAAA"],
            createdAt: 100
        )
        let good = try RawOutboxRecord(
            batchId: "good-002",
            deviceId: "DEMO-STRAP-01",
            deviceClockRef: 1_765_380_010,
            wallClockRef: 1_765_380_010,
            framesB64: ["BBBB"],
            createdAt: 200
        )
        XCTAssertTrue(try store.enqueueRawBatch(bad))
        XCTAssertTrue(try store.enqueueRawBatch(good))

        try store.markRawBatchFailed(batchId: "bad-409", error: "HTTP 409 Conflict")
        XCTAssertEqual(try store.failedRawBatchCount(), 1)
        XCTAssertEqual(try store.pendingRawBatchCount(), 1)

        let pending = try store.pendingRawBatches()
        XCTAssertEqual(pending.map(\.batchId), ["good-002"])
    }

    func testBackfillCursorPersistence() throws {
        let store = try WhoopStore(inMemory: true)
        XCTAssertNil(try store.cursor(for: "DEMO-STRAP-01"))

        var cursor = BackfillCursorRecord(
            deviceId: "DEMO-STRAP-01",
            lastTrim: 12345,
            lastClockSyncAt: 1_765_400_000,
            lastFirmwareVersion: "41.16.1.0"
        )
        try store.saveCursor(cursor)
        XCTAssertEqual(try store.cursor(for: "DEMO-STRAP-01")?.lastTrim, 12345)

        cursor.lastTrim = 23456
        try store.saveCursor(cursor)
        XCTAssertEqual(try store.cursor(for: "DEMO-STRAP-01")?.lastTrim, 23456)
    }

    func testManualWorkoutOfflineOutboxAndSync() throws {
        let store = try WhoopStore(inMemory: true)
        let workout = try ManualWorkoutRecord(
            workoutId: "wk-001",
            deviceId: "DEMO-STRAP-01",
            category: "running",
            startTs: 1_765_400_000,
            endTs: 1_765_402_700,
            srpe: 7,
            tags: ["zone2", "outdoor"],
            notes: "Steady pace",
            hrmaxUsed: 192
        )

        try store.upsertManualWorkout(workout)
        let pending = try store.pendingManualWorkouts()
        XCTAssertEqual(pending.count, 1)
        XCTAssertEqual(try pending[0].decodedTags(), ["zone2", "outdoor"])

        try store.markManualWorkoutSynced(workoutId: "wk-001", at: 1_765_403_000)
        XCTAssertTrue(try store.pendingManualWorkouts().isEmpty)
        XCTAssertEqual(try store.recentManualWorkouts().count, 1)
    }

    func testCachedDailyMetricUpsertAndLatest() throws {
        let store = try WhoopStore(inMemory: true)
        try store.saveCachedDailyMetric(
            CachedDailyMetricRecord(
                deviceId: "DEMO-STRAP-01",
                day: "2026-12-10",
                formulaVersion: "v1.0.0",
                payloadJSON: "{\"recovery\":72}"
            )
        )
        try store.saveCachedDailyMetric(
            CachedDailyMetricRecord(
                deviceId: "DEMO-STRAP-01",
                day: "2026-12-11",
                formulaVersion: "v1.0.0",
                payloadJSON: "{\"recovery\":84}"
            )
        )

        let latest = try store.latestCachedDailyMetric(deviceId: "DEMO-STRAP-01")
        XCTAssertEqual(latest?.day, "2026-12-11")
        XCTAssertEqual(latest?.payloadJSON, "{\"recovery\":84}")
    }

    func testV1AndV2ToV3OnDiskMigrationPreservesExistingData() throws {
        let tempDir = FileManager.default.temporaryDirectory
            .appendingPathComponent("whoop-store-migration-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: tempDir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: tempDir) }

        let dbPath = tempDir.appendingPathComponent("whoop_test.sqlite").path

        // 1. Seed an on-disk SQLite database using only v1_initial + v2_outbox_poison_guard
        do {
            let dbQueue = try DatabaseQueue(path: dbPath)
            var legacyMigrator = DatabaseMigrator()
            legacyMigrator.registerMigration("v1_initial") { db in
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
            legacyMigrator.registerMigration("v2_outbox_poison_guard") { db in
                try db.alter(table: "raw_outbox") { t in
                    t.add(column: "failedAt", .double)
                    t.add(column: "lastError", .text)
                }
                try db.alter(table: "manual_workouts") { t in
                    t.add(column: "failedAt", .double)
                    t.add(column: "lastError", .text)
                }
            }
            try legacyMigrator.migrate(dbQueue)

            try dbQueue.write { db in
                try db.execute(
                    sql: """
                    INSERT INTO raw_outbox (batchId, deviceId, deviceClockRef, wallClockRef, framesB64JSON, packetCount, createdAt, syncedAt)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    arguments: ["hist-legacy-1", "DEMO-STRAP-01", 1_765_400_000, 1_765_400_000.0, "[\"AAAA\"]", 1, 100.0, nil]
                )
                try db.execute(
                    sql: """
                    INSERT INTO manual_workouts (workoutId, deviceId, category, startTs, endTs, srpe, tagsJSON, notes, hrmaxUsed, createdAt, syncedAt)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    arguments: ["wk-legacy-1", "DEMO-STRAP-01", "running", 1_765_400_000.0, 1_765_402_000.0, 7, "[\"outdoor\"]", "Run 1", 190.0, 200.0, 250.0]
                )
                try db.execute(
                    sql: """
                    INSERT INTO manual_workouts (workoutId, deviceId, category, startTs, endTs, srpe, tagsJSON, notes, hrmaxUsed, createdAt, syncedAt)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    arguments: ["wk-legacy-2", "DEMO-STRAP-01", "strength", 1_765_410_000.0, 1_765_413_600.0, 8, "[]", "Gym", 190.0, 300.0, 350.0]
                )
                try db.execute(
                    sql: """
                    INSERT INTO cached_daily_metrics (deviceId, day, formulaVersion, payloadJSON, updatedAt)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    arguments: ["DEMO-STRAP-01", "2026-12-10", "v1.0.0", "{\"recovery\":70}", 400.0]
                )
            }
        }

        // 2. Re-open via WhoopStore, running v3_wave_a_metrics_and_deletions
        let store = try WhoopStore(path: dbPath)

        let rawPending = try store.pendingRawBatches()
        XCTAssertEqual(rawPending.count, 1)
        XCTAssertEqual(rawPending[0].batchId, "hist-legacy-1")
        XCTAssertNil(rawPending[0].tzOffsetMin)

        let recentWorkouts = try store.recentManualWorkouts()
        XCTAssertEqual(recentWorkouts.map(\.workoutId), ["wk-legacy-2", "wk-legacy-1"])
        XCTAssertTrue(try store.pendingManualWorkouts().isEmpty)
        for wk in recentWorkouts {
            XCTAssertNil(wk.tzOffsetMin)
            XCTAssertEqual(wk.recoveryProtocol, "unknown")
            XCTAssertNil(wk.activeDurationS)
            XCTAssertNil(wk.deletedAt)
            XCTAssertNil(wk.deleteSyncedAt)
        }

        let cached = try store.cachedDailyMetric(deviceId: "DEMO-STRAP-01", day: "2026-12-10")
        XCTAssertNotNil(cached)
        XCTAssertEqual(cached?.calibrating, false)
        XCTAssertEqual(cached?.provisional, false)
        XCTAssertNil(cached?.recovery)
    }

    func testWaveAFieldsAndDailyMetricsPayloadCaching() throws {
        let store = try WhoopStore(inMemory: true)

        let workout = try ManualWorkoutRecord(
            workoutId: "wk-wave-a",
            deviceId: "DEMO-STRAP-01",
            category: "cycling",
            startTs: 1_765_400_000,
            endTs: 1_765_403_600,
            srpe: 8,
            tags: ["tempo"],
            notes: "Active recovery protocol",
            hrmaxUsed: 192,
            tzOffsetMin: 60,
            recoveryProtocol: "active",
            activeDurationS: 3200
        )
        try store.upsertManualWorkout(workout)

        let fetched = try store.pendingManualWorkouts()
        XCTAssertEqual(fetched.count, 1)
        XCTAssertEqual(fetched[0].tzOffsetMin, 60)
        XCTAssertEqual(fetched[0].recoveryProtocol, "active")
        XCTAssertEqual(fetched[0].activeDurationS, 3200)

        let jsonDay1 = """
        {
          "device_id": "DEMO-STRAP-01",
          "day": "2026-12-10",
          "formula_version": "v1.0.0",
          "tz_offset_min": 60,
          "provisional": false,
          "calibrating": true,
          "confidence": "medium",
          "baseline_stale": false,
          "worn_pct": 94.5,
          "recovery": null,
          "recovery_band": null,
          "resting_hr": 52.3,
          "avg_hrv": 68.4,
          "ln_rmssd": 4.22,
          "sleep_target_min": 450,
          "sleep_performance_pct": 88.0,
          "total_sleep_min": 396.0,
          "spt_min": 430.0,
          "waso_min": 34.0,
          "efficiency": 92.1,
          "deep_min": 80.0,
          "rem_min": 95.0,
          "light_min": 221.0,
          "disturbances": 4,
          "sleep_consistency": 81.0,
          "sri": 81.0,
          "social_jetlag_min": 12.0,
          "strain": 11.4,
          "trimp": 92.5,
          "hybrid_load": 105.0,
          "srpe_load_au": 420.0,
          "rr_coverage_pct": 91.2,
          "sleep_coverage_pct": 98.0,
          "sleep_start": "2026-12-09T23:10:00+00:00",
          "sleep_end": "2026-12-10T06:20:00+00:00",
          "metadata": {"source": "pipeline", "naps": 0},
          "sleep_sessions": [],
          "workouts": []
        }
        """

        let jsonDay2 = """
        {
          "device_id": "DEMO-STRAP-01",
          "day": "2026-12-11",
          "formula_version": "v1.0.0",
          "tz_offset_min": 60,
          "provisional": true,
          "calibrating": false,
          "confidence": "high",
          "baseline_stale": false,
          "worn_pct": 97.2,
          "recovery": 82.0,
          "recovery_band": "green",
          "resting_hr": 50.1,
          "avg_hrv": 76.0,
          "sleep_target_min": 450,
          "sleep_performance_pct": 95.5,
          "total_sleep_min": 430.0,
          "strain": 14.2,
          "hybrid_load": 148.0,
          "sleep_sessions": [
            {
              "start_ts": "2026-12-10T23:00:00+00:00",
              "end_ts": "2026-12-11T06:30:00+00:00",
              "biometric_day": "2026-12-11",
              "is_nap": false,
              "tst_min": 430.0,
              "efficiency": 94.0
            }
          ],
          "workouts": [
            {
              "workout_id": "wk-wave-a",
              "category": "cycling",
              "start_ts": "2026-12-11T08:00:00+00:00",
              "end_ts": "2026-12-11T09:00:00+00:00",
              "srpe": 8,
              "recovery_protocol": "active",
              "active_duration_s": 3200,
              "tags": ["tempo"],
              "strain": 14.2,
              "zone_time_pct": {"z2": 45.0, "z3": 35.0}
            }
          ]
        }
        """

        let decoder = JSONDecoder()
        let p1 = try decoder.decode(DailyMetricPayload.self, from: Data(jsonDay1.utf8))
        let p2 = try decoder.decode(DailyMetricPayload.self, from: Data(jsonDay2.utf8))

        try store.saveCachedDailyMetrics([p1, p2], updatedAt: 1_765_450_000)

        let list = try store.cachedDailyMetrics(deviceId: "DEMO-STRAP-01", limit: 14)
        XCTAssertEqual(list.map(\.day), ["2026-12-11", "2026-12-10"])
        XCTAssertEqual(list[0].recovery, 82.0)
        XCTAssertEqual(list[0].recoveryBand, "green")
        XCTAssertEqual(list[0].calibrating, false)
        XCTAssertEqual(list[0].provisional, true)
        XCTAssertEqual(list[0].confidence, "high")
        XCTAssertEqual(list[0].sleepPerformancePct, 95.5)
        XCTAssertEqual(list[0].totalSleepMin, 430.0)
        XCTAssertEqual(list[0].sleepTargetMin, 450)
        XCTAssertEqual(list[0].restingHr, 50.1)
        XCTAssertEqual(list[0].avgHrv, 76.0)
        XCTAssertEqual(list[0].strain, 14.2)
        XCTAssertEqual(list[0].hybridLoad, 148.0)
        XCTAssertEqual(list[0].wornPct, 97.2)

        XCTAssertEqual(list[1].calibrating, true)
        XCTAssertNil(list[1].recovery)

        let decoded0 = list[0].decodedPayload()
        XCTAssertEqual(decoded0, p2)
        XCTAssertEqual(decoded0?.sleepSessions.count, 1)
        XCTAssertEqual(decoded0?.workouts.first?.activeDurationS, 3200)
        XCTAssertEqual(decoded0?.workouts.first?.recoveryProtocol, "active")

        let single = try store.cachedDailyMetric(deviceId: "DEMO-STRAP-01", day: "2026-12-10")
        XCTAssertEqual(single?.decodedPayload(), p1)
    }

    func testOfflineSafeManualWorkoutTombstoneDeletion() throws {
        let store = try WhoopStore(inMemory: true)

        // (a) Unsynced workout deleted offline -> removed immediately, zero tombstone
        let unsynced = try ManualWorkoutRecord(
            workoutId: "wk-unsynced",
            deviceId: "DEMO-STRAP-01",
            category: "running",
            startTs: 1_765_400_000,
            endTs: 1_765_401_800
        )
        try store.upsertManualWorkout(unsynced)
        try store.markManualWorkoutDeleted(workoutId: "wk-unsynced", at: 1_765_402_000)

        XCTAssertTrue(try store.recentManualWorkouts().isEmpty)
        XCTAssertTrue(try store.pendingManualWorkouts().isEmpty)
        XCTAssertTrue(try store.pendingManualWorkoutDeletions().isEmpty)

        // (b) Synced workout deleted offline -> tombstone queued until backend confirmation
        let synced = try ManualWorkoutRecord(
            workoutId: "wk-synced",
            deviceId: "DEMO-STRAP-01",
            category: "strength",
            startTs: 1_765_410_000,
            endTs: 1_765_413_600,
            syncedAt: 1_765_413_700
        )
        try store.upsertManualWorkout(synced)
        XCTAssertEqual(try store.recentManualWorkouts().map(\.workoutId), ["wk-synced"])

        try store.markManualWorkoutDeleted(workoutId: "wk-synced", at: 1_765_414_000)
        XCTAssertTrue(try store.recentManualWorkouts().isEmpty)
        XCTAssertTrue(try store.pendingManualWorkouts().isEmpty)

        let pendingDeletes = try store.pendingManualWorkoutDeletions()
        XCTAssertEqual(pendingDeletes.map(\.workoutId), ["wk-synced"])
        XCTAssertEqual(pendingDeletes[0].deletedAt, 1_765_414_000)

        try store.completeManualWorkoutDeletion(workoutId: "wk-synced")
        XCTAssertTrue(try store.pendingManualWorkoutDeletions().isEmpty)

        // (c) Poison-pill guard on permanent 400/422 deletion failures
        let poisoned = try ManualWorkoutRecord(
            workoutId: "wk-delete-poison",
            deviceId: "DEMO-STRAP-01",
            category: "other",
            startTs: 1_765_420_000,
            endTs: 1_765_421_000,
            syncedAt: 1_765_421_100
        )
        try store.upsertManualWorkout(poisoned)
        try store.markManualWorkoutDeleted(workoutId: "wk-delete-poison", at: 1_765_422_000)
        try store.markManualWorkoutDeletionFailed(workoutId: "wk-delete-poison", error: "HTTP 422")
        XCTAssertTrue(try store.pendingManualWorkoutDeletions().isEmpty)
    }

    func testV3ToV4InPlaceUpgradePreservesAllExistingRowsAndEnablesPedometerOutbox() throws {
        let tempDir = FileManager.default.temporaryDirectory
            .appendingPathComponent("whoop-store-v3-to-v4-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: tempDir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: tempDir) }

        let dbPath = tempDir.appendingPathComponent("whoop_v3.sqlite").path

        // 1. Seed a real on-disk SQLite DB migrated strictly up to v3_wave_a_metrics_and_deletions
        do {
            let dbQueue = try DatabaseQueue(path: dbPath)
            var v3Migrator = DatabaseMigrator()
            v3Migrator.registerMigration("v1_initial") { db in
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
            v3Migrator.registerMigration("v2_outbox_poison_guard") { db in
                try db.alter(table: "raw_outbox") { t in
                    t.add(column: "failedAt", .double)
                    t.add(column: "lastError", .text)
                }
                try db.alter(table: "manual_workouts") { t in
                    t.add(column: "failedAt", .double)
                    t.add(column: "lastError", .text)
                }
            }
            v3Migrator.registerMigration("v3_wave_a_metrics_and_deletions") { db in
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
            try v3Migrator.migrate(dbQueue)

            try dbQueue.write { db in
                // Pending raw batch
                try db.execute(
                    sql: """
                    INSERT INTO raw_outbox (batchId, deviceId, deviceClockRef, wallClockRef, framesB64JSON, packetCount, firmwareVersion, createdAt, syncedAt, failedAt, lastError, tzOffsetMin)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    arguments: ["v3-pending-1", "DEMO-STRAP-01", 1_765_500_000, 1_765_500_000.0, "[\"AAAA\"]", 1, "41.16.1.0", 100.0, nil, nil, nil, 60]
                )
                // Failed (poison-pill) raw batch
                try db.execute(
                    sql: """
                    INSERT INTO raw_outbox (batchId, deviceId, deviceClockRef, wallClockRef, framesB64JSON, packetCount, firmwareVersion, createdAt, syncedAt, failedAt, lastError, tzOffsetMin)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    arguments: ["v3-failed-1", "DEMO-STRAP-01", 1_765_500_060, 1_765_500_060.0, "[\"BBBB\"]", 1, "41.16.1.0", 110.0, nil, 120.0, "HTTP 422", 60]
                )
                // Backfill cursor
                try db.execute(
                    sql: """
                    INSERT INTO backfill_cursors (deviceId, lastTrim, lastClockSyncAt, lastFirmwareVersion, updatedAt)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    arguments: ["DEMO-STRAP-01", 998877, 1_765_500_000.0, "41.16.1.0", 200.0]
                )
                // Active manual workout + deleted tombstone manual workout
                try db.execute(
                    sql: """
                    INSERT INTO manual_workouts (workoutId, deviceId, category, startTs, endTs, srpe, tagsJSON, notes, hrmaxUsed, createdAt, syncedAt, tzOffsetMin, recoveryProtocol, activeDurationS, deletedAt, deleteSyncedAt)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    arguments: ["wk-v3-active", "DEMO-STRAP-01", "running", 1_765_500_000.0, 1_765_502_400.0, 7, "[\"z2\"]", "Morning run", 192.0, 300.0, 310.0, 60, "active", 2300, nil, nil]
                )
                try db.execute(
                    sql: """
                    INSERT INTO manual_workouts (workoutId, deviceId, category, startTs, endTs, srpe, tagsJSON, notes, hrmaxUsed, createdAt, syncedAt, tzOffsetMin, recoveryProtocol, activeDurationS, deletedAt, deleteSyncedAt)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    arguments: ["wk-v3-deleted", "DEMO-STRAP-01", "strength", 1_765_490_000.0, 1_765_493_000.0, 8, "[]", "Deleted gym", 192.0, 250.0, 260.0, 60, "passive", 2800, 350.0, nil]
                )
                // Cached daily metric
                try db.execute(
                    sql: """
                    INSERT INTO cached_daily_metrics (deviceId, day, formulaVersion, payloadJSON, updatedAt, recovery, recoveryBand, calibrating, provisional, confidence, sleepPerformancePct, totalSleepMin, sleepTargetMin, restingHr, avgHrv, strain, hybridLoad, wornPct)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    arguments: ["DEMO-STRAP-01", "2026-12-15", "v1.0.0", "{\"recovery\":88}", 400.0, 88.0, "green", 0, 0, "high", 93.0, 420.0, 450, 51.0, 74.0, 13.5, 130.0, 96.5]
                )
            }
        }

        // 2. Open with WhoopStore -> applies v4_pedometer_and_bulk_sync in-place
        let store = try WhoopStore(path: dbPath)

        // Assert 100% of v3 rows survived intact
        XCTAssertEqual(try store.pendingRawBatchCount(), 1)
        XCTAssertEqual(try store.failedRawBatchCount(), 1)
        let pendingRaw = try store.pendingRawBatches()
        XCTAssertEqual(pendingRaw.map(\.batchId), ["v3-pending-1"])
        XCTAssertEqual(pendingRaw[0].tzOffsetMin, 60)

        let cursor = try store.cursor(for: "DEMO-STRAP-01")
        XCTAssertEqual(cursor?.lastTrim, 998877)
        XCTAssertEqual(cursor?.lastFirmwareVersion, "41.16.1.0")

        let recentWorkouts = try store.recentManualWorkouts()
        XCTAssertEqual(recentWorkouts.map(\.workoutId), ["wk-v3-active"])
        XCTAssertEqual(recentWorkouts[0].recoveryProtocol, "active")
        XCTAssertEqual(recentWorkouts[0].activeDurationS, 2300)

        let pendingDeletes = try store.pendingManualWorkoutDeletions()
        XCTAssertEqual(pendingDeletes.map(\.workoutId), ["wk-v3-deleted"])
        XCTAssertEqual(pendingDeletes[0].deletedAt, 350.0)

        let cached = try store.cachedDailyMetric(deviceId: "DEMO-STRAP-01", day: "2026-12-15")
        XCTAssertEqual(cached?.recovery, 88.0)
        XCTAssertEqual(cached?.recoveryBand, "green")
        XCTAssertEqual(cached?.wornPct, 96.5)

        // Assert new v4 pedometer_outbox table works end-to-end (insert, upsert on PK, mark synced)
        let b1 = PedometerOutboxRecord(
            deviceId: "DEMO-STRAP-01",
            startTs: 1_765_500_000,
            endTs: 1_765_503_600,
            steps: 1420,
            distanceM: 1085.5
        )
        let b1Updated = PedometerOutboxRecord(
            deviceId: "DEMO-STRAP-01",
            startTs: 1_765_500_000,
            endTs: 1_765_503_600,
            steps: 1550,
            distanceM: 1180.0
        )
        try store.upsertPedometerBuckets([b1])
        try store.upsertPedometerBuckets([b1Updated])
        let pendingPed = try store.pendingPedometerBuckets(deviceId: "DEMO-STRAP-01")
        XCTAssertEqual(pendingPed.count, 1)
        XCTAssertEqual(pendingPed[0].steps, 1550)
        XCTAssertEqual(pendingPed[0].source, "iphone_coremotion")

        try store.markPedometerBucketsSynced(
            keys: [(deviceId: "DEMO-STRAP-01", startTs: 1_765_500_000, source: "iphone_coremotion")],
            at: 1_765_504_000
        )
        XCTAssertTrue(try store.pendingPedometerBuckets(deviceId: "DEMO-STRAP-01").isEmpty)
    }

    func testAtomicEnqueueRawBatchAndSaveCursorAndBulkMarkSynced() throws {
        let store = try WhoopStore(inMemory: true)

        let batch1 = try RawOutboxRecord(
            batchId: "hist-DEMO-STRAP-01-100",
            deviceId: "DEMO-STRAP-01",
            deviceClockRef: 1_765_400_000,
            wallClockRef: 1_765_400_000,
            framesB64: ["AAAA"],
            createdAt: 100
        )
        let cursor1 = BackfillCursorRecord(
            deviceId: "DEMO-STRAP-01",
            lastTrim: 100,
            lastClockSyncAt: 1_765_400_000,
            lastFirmwareVersion: "41.16.1.0",
            updatedAt: 100
        )
        let inserted1 = try store.enqueueRawBatchAndSaveCursor(batch1, cursor: cursor1)
        XCTAssertTrue(inserted1)
        XCTAssertEqual(try store.pendingRawBatchCount(), 1)
        XCTAssertEqual(try store.cursor(for: "DEMO-STRAP-01")?.lastTrim, 100)

        // Duplicate batchId is idempotent while still saving updated cursor
        var cursor1Dup = cursor1
        cursor1Dup.lastTrim = 101
        let insertedDup = try store.enqueueRawBatchAndSaveCursor(batch1, cursor: cursor1Dup)
        XCTAssertFalse(insertedDup)
        XCTAssertEqual(try store.pendingRawBatchCount(), 1)
        XCTAssertEqual(try store.cursor(for: "DEMO-STRAP-01")?.lastTrim, 101)

        let batch2 = try RawOutboxRecord(
            batchId: "hist-DEMO-STRAP-01-200",
            deviceId: "DEMO-STRAP-01",
            deviceClockRef: 1_765_400_060,
            wallClockRef: 1_765_400_060,
            framesB64: ["BBBB"],
            createdAt: 200
        )
        let batch3 = try RawOutboxRecord(
            batchId: "hist-DEMO-STRAP-01-300",
            deviceId: "DEMO-STRAP-01",
            deviceClockRef: 1_765_400_120,
            wallClockRef: 1_765_400_120,
            framesB64: ["CCCC"],
            createdAt: 300
        )
        try store.enqueueRawBatch(batch2)
        try store.enqueueRawBatch(batch3)
        XCTAssertEqual(try store.pendingRawBatchCount(), 3)

        // Mark 2 batches synced in 1 single transaction
        try store.markRawBatchesSynced(
            batchIds: ["hist-DEMO-STRAP-01-100", "hist-DEMO-STRAP-01-200"],
            at: Date(timeIntervalSince1970: 500)
        )
        XCTAssertEqual(try store.pendingRawBatchCount(), 1)
        XCTAssertEqual(try store.pendingRawBatches().map(\.batchId), ["hist-DEMO-STRAP-01-300"])
    }

    func testRawBulkResultClassifierIsolatesPoisonPillWithoutBlockingValidBatches() throws {
        let store = try WhoopStore(inMemory: true)
        for id in ["b-ok", "b-dup", "b-err"] {
            let rec = try RawOutboxRecord(
                batchId: id,
                deviceId: "DEMO-STRAP-01",
                deviceClockRef: 1_765_400_000,
                wallClockRef: 1_765_400_000,
                framesB64: ["AAAA"]
            )
            try store.enqueueRawBatch(rec)
        }

        let classified = RawBulkResultClassifier.classify([
            RawBulkBatchOutcome(batchId: "b-ok", status: "ok"),
            RawBulkBatchOutcome(batchId: "b-dup", status: "duplicate"),
            RawBulkBatchOutcome(batchId: "b-err", status: "error", error: "Invalid base64 frame"),
        ])

        XCTAssertEqual(classified.syncedBatchIds, ["b-ok", "b-dup"])
        XCTAssertEqual(classified.failedBatches, [
            RawBulkClassification.Failure(batchId: "b-err", error: "Invalid base64 frame"),
        ])

        try store.markRawBatchesSynced(batchIds: classified.syncedBatchIds, at: 1_000)
        try store.markRawBatchesFailed(classified.failedBatches, at: 1_000)

        XCTAssertEqual(try store.pendingRawBatchCount(), 0)
        XCTAssertEqual(try store.failedRawBatchCount(), 1)
    }

    // MARK: - Slice B2.5 Tests

    func testV3ToV5InPlaceUpgradePreservesAllExistingRowsAndEnablesProfileAndSleepCache() throws {
        let tempDir = FileManager.default.temporaryDirectory
            .appendingPathComponent("whoop-store-v3-to-v5-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: tempDir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: tempDir) }

        let dbPath = tempDir.appendingPathComponent("whoop_v3_to_v5.sqlite").path

        // 1. Seed a real on-disk SQLite DB migrated strictly up to v3_wave_a_metrics_and_deletions
        do {
            let dbQueue = try DatabaseQueue(path: dbPath)
            var v3Migrator = DatabaseMigrator()
            v3Migrator.registerMigration("v1_initial") { db in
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
                try db.create(table: "cached_daily_metrics") { t in
                    t.column("deviceId", .text).notNull()
                    t.column("day", .text).notNull()
                    t.column("formulaVersion", .text).notNull()
                    t.column("payloadJSON", .text).notNull()
                    t.column("updatedAt", .double).notNull()
                    t.primaryKey(["deviceId", "day"])
                }
            }
            v3Migrator.registerMigration("v2_outbox_poison_guard") { db in
                try db.alter(table: "raw_outbox") { t in
                    t.add(column: "failedAt", .double)
                    t.add(column: "lastError", .text)
                }
                try db.alter(table: "manual_workouts") { t in
                    t.add(column: "failedAt", .double)
                    t.add(column: "lastError", .text)
                }
            }
            v3Migrator.registerMigration("v3_wave_a_metrics_and_deletions") { db in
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
            try v3Migrator.migrate(dbQueue)

            try dbQueue.write { db in
                try db.execute(
                    sql: """
                    INSERT INTO raw_outbox (batchId, deviceId, deviceClockRef, wallClockRef, framesB64JSON, packetCount, createdAt, tzOffsetMin)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    arguments: ["v3-raw-keep", "DEMO-STRAP-01", 1_765_500_000, 1_765_500_000.0, "[\"AAAA\"]", 1, 100.0, 60]
                )
                try db.execute(
                    sql: """
                    INSERT INTO manual_workouts (workoutId, deviceId, category, startTs, endTs, srpe, tagsJSON, notes, hrmaxUsed, createdAt, syncedAt, tzOffsetMin, recoveryProtocol, activeDurationS)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    arguments: ["wk-v3-keep", "DEMO-STRAP-01", "padel", 1_765_500_000.0, 1_765_503_600.0, 7, "[\"indoor\"]", "Match", 191.0, 200.0, 210.0, 60, "active", 3500]
                )
                try db.execute(
                    sql: """
                    INSERT INTO cached_daily_metrics (deviceId, day, formulaVersion, payloadJSON, updatedAt, recovery, recoveryBand, calibrating, provisional)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    arguments: ["DEMO-STRAP-01", "2026-12-18", "v1.0.0", "{\"recovery\":79}", 300.0, 79.0, "green", 0, 0]
                )
            }
        }

        // 2. Re-open with WhoopStore -> applies v4 + v5_profile_and_sleep_cache in-place
        let store = try WhoopStore(path: dbPath)

        XCTAssertEqual(try store.pendingRawBatches().map(\.batchId), ["v3-raw-keep"])
        let workouts = try store.recentManualWorkouts()
        XCTAssertEqual(workouts.map(\.workoutId), ["wk-v3-keep"])
        XCTAssertNil(workouts[0].caloriesKcal)
        XCTAssertNil(workouts[0].avgHr)
        XCTAssertNil(workouts[0].strain)
        XCTAssertEqual(try store.cachedDailyMetric(deviceId: "DEMO-STRAP-01", day: "2026-12-18")?.recovery, 79.0)

        // 3. New v5 tables work immediately after upgrade
        try store.saveCachedProfile(
            CachedProfileRecord(deviceId: "DEMO-STRAP-01", hrmaxUsed: 188, hrmaxOverride: 194, sleepTargetMin: 460)
        )
        XCTAssertEqual(try store.loadCachedProfile(deviceId: "DEMO-STRAP-01")?.effectiveHrMax, 194)

        let detail = SleepDetailPayload(
            deviceId: "DEMO-STRAP-01",
            formulaVersion: "v1.0.0",
            startTs: "2026-12-17T23:00:00Z",
            endTs: "2026-12-18T06:30:00Z",
            biometricDay: "2026-12-18",
            tstMin: 420,
            stages: [SleepStageEpochPayload(ts: 1_766_012_400, stage: "deep")]
        )
        try store.saveCachedSleepDetail(try CachedSleepDetailRecord(deviceId: "DEMO-STRAP-01", day: "2026-12-18", payload: detail))
        XCTAssertEqual(try store.loadCachedSleepDetail(deviceId: "DEMO-STRAP-01", day: "2026-12-18")?.decodedPayload(), detail)
    }

    func testPedometerWindowPlannerClosedZeroVsOpenBucketSkipAndInitialLookback() throws {
        var utcCalendar = Calendar(identifier: .gregorian)
        utcCalendar.timeZone = TimeZone(secondsFromGMT: 0)!

        // 2026-12-18 10:07:30 UTC -> open bucket is [10:00, 10:15), last closed bucket is [09:45, 10:00)
        let now = Date(timeIntervalSince1970: 1_797_588_450) // 2026-12-18T10:07:30Z
        let expectedYesterdayMidnight = utcCalendar.date(
            byAdding: .day,
            value: -1,
            to: utcCalendar.startOfDay(for: now)
        )!
        let expectedYesterdayTs = Int64(expectedYesterdayMidnight.timeIntervalSince1970)

        let initialWindows = PedometerWindowPlanner.planWindows(
            lastBucketStartTs: nil,
            now: now,
            calendar: utcCalendar
        )
        XCTAssertFalse(initialWindows.isEmpty)
        XCTAssertEqual(initialWindows.first?.startTs, expectedYesterdayTs)
        // Initial lookback must never exceed 48h
        let totalSpan = Int64(now.timeIntervalSince1970) - (initialWindows.first?.startTs ?? 0)
        XCTAssertLessThanOrEqual(totalSpan, PedometerWindowPlanner.maxLookbackSeconds)

        // All buckets before the last one are closed; the last one is open (in-progress)
        let closedWindows = initialWindows.dropLast()
        XCTAssertTrue(closedWindows.allSatisfy { $0.isClosed })
        guard let openWindow = initialWindows.last else {
            return XCTFail("Expected an open current bucket")
        }
        XCTAssertFalse(openWindow.isClosed)
        XCTAssertEqual(openWindow.endTs - openWindow.startTs, 900)

        // CRITICAL RULE:
        // - Closed bucket with 0 steps MUST be emitted
        let closedWindow = initialWindows[initialWindows.count - 2]
        XCTAssertTrue(closedWindow.isClosed)
        XCTAssertTrue(PedometerWindowPlanner.shouldEmit(window: closedWindow, steps: 0))
        let emittedClosedZero = PedometerWindowPlanner.makeRecordIfEmittable(
            deviceId: "DEMO-STRAP-01",
            window: closedWindow,
            steps: 0,
            distanceM: 0
        )
        XCTAssertNotNil(emittedClosedZero)
        XCTAssertEqual(emittedClosedZero?.steps, 0)

        // - Open bucket with 0 steps MUST NOT be emitted
        XCTAssertFalse(PedometerWindowPlanner.shouldEmit(window: openWindow, steps: 0))
        XCTAssertNil(
            PedometerWindowPlanner.makeRecordIfEmittable(
                deviceId: "DEMO-STRAP-01",
                window: openWindow,
                steps: 0,
                distanceM: 0
            )
        )

        // - Open bucket with >0 steps IS emitted
        XCTAssertTrue(PedometerWindowPlanner.shouldEmit(window: openWindow, steps: 42))
        let emittedOpenNonZero = PedometerWindowPlanner.makeRecordIfEmittable(
            deviceId: "DEMO-STRAP-01",
            window: openWindow,
            steps: 42,
            distanceM: 31.5
        )
        XCTAssertNotNil(emittedOpenNonZero)
        XCTAssertEqual(emittedOpenNonZero?.steps, 42)

        // Watermark resumption: starts from lastBucketStartTs and caps at 48h if stale
        let resumed = PedometerWindowPlanner.planWindows(
            lastBucketStartTs: closedWindow.startTs,
            now: now,
            calendar: utcCalendar
        )
        XCTAssertEqual(resumed.count, 2)
        XCTAssertEqual(resumed[0], closedWindow)
        XCTAssertEqual(resumed[1], openWindow)

        let ancientStart = Int64(now.timeIntervalSince1970) - (7 * 86_400)
        let cappedResumed = PedometerWindowPlanner.planWindows(
            lastBucketStartTs: ancientStart,
            now: now,
            calendar: utcCalendar
        )
        XCTAssertLessThanOrEqual(
            Int64(now.timeIntervalSince1970) - (cappedResumed.first?.startTs ?? 0),
            PedometerWindowPlanner.maxLookbackSeconds
        )
    }

    func testMergeRemoteWorkoutsStrictPrecedenceOverLocalOutboxAndTombstones() throws {
        let store = try WhoopStore(inMemory: true)

        // 1. Unsynced local workout (pending outbox, syncedAt == nil)
        let localUnsynced = try ManualWorkoutRecord(
            workoutId: "wk-local-pending",
            deviceId: "DEMO-STRAP-01",
            category: "padel",
            startTs: 1_765_500_000,
            endTs: 1_765_503_600,
            srpe: 8,
            notes: "Local unsynced edit",
            syncedAt: nil
        )
        try store.upsertManualWorkout(localUnsynced)

        // 2. Synced workout that was deleted locally (creates tombstone in deleted_workouts + deletedAt)
        let deletedSynced = try ManualWorkoutRecord(
            workoutId: "wk-deleted-tombstone",
            deviceId: "DEMO-STRAP-01",
            category: "strength",
            startTs: 1_765_490_000,
            endTs: 1_765_493_000,
            syncedAt: 1_765_493_100
        )
        try store.upsertManualWorkout(deletedSynced)
        try store.markManualWorkoutDeleted(workoutId: "wk-deleted-tombstone", at: 1_765_494_000)

        // 3. Tombstone-only workout (already completed deletion, still in deleted_workouts)
        try store.recordDeletedWorkoutTombstone(workoutId: "wk-already-purged", at: 1_765_480_000)

        // 4. Already-synced workout that was edited on Web App
        let syncedBefore = try ManualWorkoutRecord(
            workoutId: "wk-synced-edit",
            deviceId: "DEMO-STRAP-01",
            category: "running",
            startTs: 1_765_470_000,
            endTs: 1_765_472_000,
            srpe: 5,
            notes: "Old note",
            syncedAt: 1_765_472_500
        )
        try store.upsertManualWorkout(syncedBefore)

        // Remote payload from GET /v1/workouts attempting to overwrite all 4 + adding a new Web workout
        let remotePayload: [ManualWorkoutRecord] = [
            try ManualWorkoutRecord(
                workoutId: "wk-local-pending",
                deviceId: "DEMO-STRAP-01",
                category: "other",
                startTs: 1_765_500_000,
                endTs: 1_765_503_600,
                srpe: 2,
                notes: "Stale remote version",
                syncedAt: 1_765_504_000
            ),
            try ManualWorkoutRecord(
                workoutId: "wk-deleted-tombstone",
                deviceId: "DEMO-STRAP-01",
                category: "strength",
                startTs: 1_765_490_000,
                endTs: 1_765_493_000,
                syncedAt: 1_765_493_100
            ),
            try ManualWorkoutRecord(
                workoutId: "wk-already-purged",
                deviceId: "DEMO-STRAP-01",
                category: "cycling",
                startTs: 1_765_480_000,
                endTs: 1_765_482_000,
                syncedAt: 1_765_482_100
            ),
            try ManualWorkoutRecord(
                workoutId: "wk-synced-edit",
                deviceId: "DEMO-STRAP-01",
                category: "running",
                startTs: 1_765_470_000,
                endTs: 1_765_472_000,
                srpe: 6,
                notes: "Edited on Web App",
                syncedAt: 1_765_505_000,
                caloriesKcal: 410,
                avgHr: 152,
                strain: 12.4
            ),
            try ManualWorkoutRecord(
                workoutId: "wk-web-new",
                deviceId: "DEMO-STRAP-01",
                category: "strength",
                startTs: 1_765_510_000,
                endTs: 1_765_513_600,
                srpe: nil,
                notes: "Created on Web App",
                syncedAt: 1_765_514_000,
                caloriesKcal: 320,
                avgHr: 126,
                strain: 8.9
            ),
        ]

        let upserted = try store.mergeRemoteWorkouts(remotePayload, syncedAt: 1_765_520_000)
        XCTAssertEqual(upserted, 2) // Only wk-synced-edit and wk-web-new

        let recent = try store.recentManualWorkouts(limit: 20)
        XCTAssertEqual(recent.map(\.workoutId), ["wk-web-new", "wk-local-pending", "wk-synced-edit"])

        // Unsynced local workout was NOT overwritten
        let localAfter = recent.first(where: { $0.workoutId == "wk-local-pending" })
        XCTAssertEqual(localAfter?.category, "padel")
        XCTAssertEqual(localAfter?.srpe, 8)
        XCTAssertEqual(localAfter?.notes, "Local unsynced edit")
        XCTAssertNil(localAfter?.syncedAt)

        // Deleted tombstones were NOT resurrected
        XCTAssertFalse(recent.contains(where: { $0.workoutId == "wk-deleted-tombstone" }))
        XCTAssertFalse(recent.contains(where: { $0.workoutId == "wk-already-purged" }))

        // Web-edited & Web-created workouts received remote fields including calories/avgHr/strain
        let webNew = recent.first(where: { $0.workoutId == "wk-web-new" })
        XCTAssertEqual(webNew?.caloriesKcal, 320)
        XCTAssertEqual(webNew?.avgHr, 126)
        XCTAssertEqual(webNew?.strain, 8.9)
        XCTAssertNil(webNew?.srpe)

        let syncedAfter = recent.first(where: { $0.workoutId == "wk-synced-edit" })
        XCTAssertEqual(syncedAfter?.notes, "Edited on Web App")
        XCTAssertEqual(syncedAfter?.strain, 12.4)
    }

    func testWorkoutCategoryCanonicalOrderAndLegacyCardioDecodeFallback() throws {
        XCTAssertEqual(
            WorkoutCategory.allCases,
            [.padel, .strength, .cycling, .walking, .hiit, .mobility, .other, .running]
        )
        XCTAssertEqual(
            WorkoutCategory.allCases.map(\.label),
            ["Padel", "Pesi", "Cyclette", "Camminata", "HIIT", "Mobilità", "Altro", "Corsa"]
        )

        // Backward-compatible decoding for legacy "cardio" and unknown values (must never throw)
        let decoder = JSONDecoder()
        let decodedCardio = try decoder.decode(WorkoutCategory.self, from: Data("\"cardio\"".utf8))
        XCTAssertEqual(decodedCardio, .other)
        XCTAssertEqual(WorkoutCategory(rawOrLegacy: "cardio"), .other)
        XCTAssertEqual(WorkoutCategory(rawOrLegacy: "CARDIO"), .other)

        let decodedUnknown = try decoder.decode(WorkoutCategory.self, from: Data("\"pickleball\"".utf8))
        XCTAssertEqual(decodedUnknown, .other)

        let decodedPadel = try decoder.decode(WorkoutCategory.self, from: Data("\"padel\"".utf8))
        XCTAssertEqual(decodedPadel, .padel)
    }

    func testCachedProfileHrMaxAndSleepDetailOfflineRoundtripAndSevenNightRetention() throws {
        let store = try WhoopStore(inMemory: true)

        // Profile HRmax precedence: override > used > default 190
        let profileUsedOnly = CachedProfileRecord(
            deviceId: "DEMO-STRAP-01",
            hrmaxUsed: 187.0,
            hrmaxOverride: nil,
            sleepTargetMin: 450,
            updatedAt: 1_000
        )
        try store.saveCachedProfile(profileUsedOnly)
        XCTAssertEqual(try store.loadCachedProfile(deviceId: "DEMO-STRAP-01")?.effectiveHrMax, 187.0)

        let profileWithOverride = CachedProfileRecord(
            deviceId: "DEMO-STRAP-01",
            hrmaxUsed: 187.0,
            hrmaxOverride: 196.0,
            sleepTargetMin: 480,
            updatedAt: 2_000
        )
        try store.saveCachedProfile(profileWithOverride)
        let loadedProfile = try store.loadCachedProfile(deviceId: "DEMO-STRAP-01")
        XCTAssertEqual(loadedProfile?.effectiveHrMax, 196.0)
        XCTAssertEqual(loadedProfile?.sleepTargetMin, 480)

        let profileFallback = CachedProfileRecord(deviceId: "DEV-FALLBACK", hrmaxUsed: nil, hrmaxOverride: nil)
        XCTAssertEqual(profileFallback.effectiveHrMax, 190.0)

        // Sleep detail 30s payload roundtrip + latest-7-nights pruning
        for dayNum in 1...9 {
            let dayStr = String(format: "2026-12-%02d", dayNum)
            let payload = SleepDetailPayload(
                deviceId: "DEMO-STRAP-01",
                formulaVersion: "v1.0.0",
                startTs: "\(dayStr)T23:00:00Z",
                endTs: "\(dayStr)T06:30:00Z",
                biometricDay: dayStr,
                sptMin: 450,
                tstMin: 410,
                wasoMin: 40,
                efficiency: 91.1,
                deepMin: 90,
                remMin: 100,
                lightMin: 220,
                restingHr: 51.0,
                avgHrv: 72.0,
                stages: [
                    SleepStageEpochPayload(ts: 1_765_000_000 + Int64(dayNum * 86_400), stage: "light"),
                    SleepStageEpochPayload(ts: 1_765_000_030 + Int64(dayNum * 86_400), stage: "deep"),
                    SleepStageEpochPayload(ts: 1_765_000_060 + Int64(dayNum * 86_400), stage: "rem"),
                    SleepStageEpochPayload(ts: 1_765_000_090 + Int64(dayNum * 86_400), stage: "wake"),
                ],
                hrSeries1m: [
                    SleepHrPointPayload(ts: "\(dayStr)T01:00:00Z", avgBpm: 52.0, minBpm: 49.0, maxBpm: 56.0),
                ]
            )
            let record = try CachedSleepDetailRecord(
                deviceId: "DEMO-STRAP-01",
                day: dayStr,
                payload: payload,
                updatedAt: Double(dayNum * 100)
            )
            try store.saveCachedSleepDetail(record, keepLatest: 7)
        }

        // Days 01 and 02 should have been pruned; days 03..09 should remain
        XCTAssertNil(try store.loadCachedSleepDetail(deviceId: "DEMO-STRAP-01", day: "2026-12-01"))
        XCTAssertNil(try store.loadCachedSleepDetail(deviceId: "DEMO-STRAP-01", day: "2026-12-02"))
        let day03 = try store.loadCachedSleepDetail(deviceId: "DEMO-STRAP-01", day: "2026-12-03")?.decodedPayload()
        XCTAssertNotNil(day03)
        XCTAssertEqual(day03?.stages.count, 4)
        XCTAssertEqual(day03?.hrSeries1m.first?.avgBpm, 52.0)
        XCTAssertEqual(try store.latestCachedSleepDetail(deviceId: "DEMO-STRAP-01")?.day, "2026-12-09")
    }

    func testOnDiskStoreEnablesWALMode() throws {
        let tempDir = FileManager.default.temporaryDirectory
            .appendingPathComponent("whoop-store-wal-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: tempDir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: tempDir) }

        let dbPath = tempDir.appendingPathComponent("whoop_wal.sqlite").path
        let store = try WhoopStore(path: dbPath)
        // Perform a write to ensure the database file is initialized and writable in WAL mode.
        try store.saveCursor(BackfillCursorRecord(deviceId: "DEMO-STRAP-01", lastTrim: 7, updatedAt: 100))

        let reader = try DatabaseQueue(path: dbPath)
        let journalMode = try reader.read { db in
            try String.fetchOne(db, sql: "PRAGMA journal_mode;")
        }
        XCTAssertEqual(journalMode?.lowercased(), "wal")
    }

    func testMultiWindowBackfillLoopPolicyAdvancesOnLagAndStopsOnOffWristGapOrCap() {
        let now: TimeInterval = 1_765_400_000

        // 1. Window 1: clean HISTORY_COMPLETE, 1800 frames, maxSampleTs 3 hours behind now -> MUST continue!
        let w1 = BackfillWindowStats(
            completedCleanly: true,
            histFrameCount: 1800,
            minSampleTs: UInt32(now - 4 * 3600),
            maxSampleTs: UInt32(now - 3 * 3600),
            chunksCommitted: 30
        )
        XCTAssertTrue(
            BackfillWindowLoopPolicy.shouldContinueNextWindow(
                windowStats: w1,
                previousWindowMaxSampleTs: nil,
                completedWindows: 1,
                maxWindows: 36,
                now: now
            )
        )

        // 2. Single-window background piggyback (maxWindows = 1) -> MUST stop after 1 window!
        XCTAssertFalse(
            BackfillWindowLoopPolicy.shouldContinueNextWindow(
                windowStats: w1,
                previousWindowMaxSampleTs: nil,
                completedWindows: 1,
                maxWindows: 1,
                now: now
            )
        )

        // 3. Window 2: maxSampleTs advances from -3h to -2h -> MUST continue!
        let w2 = BackfillWindowStats(
            completedCleanly: true,
            histFrameCount: 1800,
            minSampleTs: UInt32(now - 3 * 3600),
            maxSampleTs: UInt32(now - 2 * 3600),
            chunksCommitted: 30
        )
        XCTAssertTrue(
            BackfillWindowLoopPolicy.shouldContinueNextWindow(
                windowStats: w2,
                previousWindowMaxSampleTs: w1.maxSampleTs,
                completedWindows: 2,
                maxWindows: 36,
                now: now
            )
        )

        // 4. Off-wrist / shower gap: histFrameCount == 0 -> MUST stop immediately (zero infinite loop)!
        let emptyWindow = BackfillWindowStats(
            completedCleanly: true,
            histFrameCount: 0,
            minSampleTs: nil,
            maxSampleTs: nil,
            chunksCommitted: 0
        )
        XCTAssertFalse(
            BackfillWindowLoopPolicy.shouldContinueNextWindow(
                windowStats: emptyWindow,
                previousWindowMaxSampleTs: w2.maxSampleTs,
                completedWindows: 3,
                maxWindows: 36,
                now: now
            )
        )

        // 5. Stalled maxSampleTs (does NOT strictly advance beyond previousWindowMaxSampleTs) -> MUST stop!
        let stalledWindow = BackfillWindowStats(
            completedCleanly: true,
            histFrameCount: 120,
            minSampleTs: w2.maxSampleTs,
            maxSampleTs: w2.maxSampleTs,
            chunksCommitted: 2
        )
        XCTAssertFalse(
            BackfillWindowLoopPolicy.shouldContinueNextWindow(
                windowStats: stalledWindow,
                previousWindowMaxSampleTs: w2.maxSampleTs,
                completedWindows: 3,
                maxWindows: 36,
                now: now
            )
        )

        // 6. Caught up within <= 90s of now -> MUST stop!
        let caughtUpWindow = BackfillWindowStats(
            completedCleanly: true,
            histFrameCount: 600,
            minSampleTs: UInt32(now - 600),
            maxSampleTs: UInt32(now - 45),
            chunksCommitted: 10
        )
        XCTAssertFalse(
            BackfillWindowLoopPolicy.shouldContinueNextWindow(
                windowStats: caughtUpWindow,
                previousWindowMaxSampleTs: w2.maxSampleTs,
                completedWindows: 3,
                maxWindows: 36,
                now: now
            )
        )

        // 7. Timed-out / aborted window (completedCleanly == false) -> MUST stop!
        var timedOutWindow = w2
        timedOutWindow.completedCleanly = false
        XCTAssertFalse(
            BackfillWindowLoopPolicy.shouldContinueNextWindow(
                windowStats: timedOutWindow,
                previousWindowMaxSampleTs: w1.maxSampleTs,
                completedWindows: 2,
                maxWindows: 36,
                now: now
            )
        )

        // 8. Implausible timestamps (<= 1_700_000_000 or > now + 300) -> MUST stop!
        let bogusPastWindow = BackfillWindowStats(
            completedCleanly: true,
            histFrameCount: 50,
            minSampleTs: 100,
            maxSampleTs: 1_650_000_000,
            chunksCommitted: 1
        )
        XCTAssertFalse(
            BackfillWindowLoopPolicy.shouldContinueNextWindow(
                windowStats: bogusPastWindow,
                previousWindowMaxSampleTs: nil,
                completedWindows: 1,
                maxWindows: 36,
                now: now
            )
        )

        // 9. Cap reached (completedWindows == maxWindows == 36) -> MUST stop!
        XCTAssertFalse(
            BackfillWindowLoopPolicy.shouldContinueNextWindow(
                windowStats: w2,
                previousWindowMaxSampleTs: w1.maxSampleTs,
                completedWindows: 36,
                maxWindows: 36,
                now: now
            )
        )
    }

    func testBackgroundOutboxPagerChainsMultiplePagesUntilDrainedAndHaltsOnFirstError() throws {
        let store = try WhoopStore(inMemory: true)
        let now = Date(timeIntervalSince1970: 1_765_400_000)

        // Seed 75 historical raw batches (> 2 pages of 30 batches: 30 + 30 + 15)
        for idx in 1...75 {
            let rec = try RawOutboxRecord(
                batchId: String(format: "hist-DEMO-STRAP-01-%04d", idx),
                deviceId: "DEMO-STRAP-01",
                deviceClockRef: 1_765_400_000,
                wallClockRef: 1_765_400_000 + Double(idx),
                framesB64: ["AAAA"],
                createdAt: Double(idx)
            )
            try store.enqueueRawBatch(rec)
        }
        XCTAssertEqual(try store.pendingRawBatchCount(), 75)

        // Simulate transient HTTP 503 on page 1 -> MUST halt immediately without marking batches failed or chaining!
        let errDecision = BackgroundOutboxPager.applyPageOutcome(
            store: store,
            httpStatusCode: 503,
            hasTransportError: false,
            outcomes: nil,
            currentPage: 1,
            now: now
        )
        XCTAssertFalse(errDecision.succeeded)
        XCTAssertFalse(errDecision.shouldEnqueueNextPage)
        XCTAssertEqual(try store.pendingRawBatchCount(), 75)
        XCTAssertEqual(try store.failedRawBatchCount(), 0)

        // Drain all 75 batches across 3 chained pages of 30, 30, 15
        var page = 1
        var syncedPages: [Int] = []
        while true {
            let batch = try store.pendingRawBatches(limit: BackgroundOutboxPager.defaultChunkSize)
            XCTAssertFalse(batch.isEmpty)
            let outcomes = batch.map { RawBulkBatchOutcome(batchId: $0.batchId, status: "ok") }
            let decision = BackgroundOutboxPager.applyPageOutcome(
                store: store,
                httpStatusCode: 200,
                hasTransportError: false,
                outcomes: outcomes,
                currentPage: page,
                maxPages: BackgroundOutboxPager.defaultMaxPages,
                isForegroundSyncActive: false,
                now: now
            )
            XCTAssertTrue(decision.succeeded)
            syncedPages.append(decision.syncedCount)
            if decision.shouldEnqueueNextPage {
                page = decision.nextPageIndex
            } else {
                break
            }
        }

        XCTAssertEqual(syncedPages, [30, 30, 15])
        XCTAssertEqual(page, 3)
        XCTAssertEqual(try store.pendingRawBatchCount(), 0)

        // Verify maxPages safety cap stops chaining when currentPage == maxPages
        for idx in 101...140 {
            let rec = try RawOutboxRecord(
                batchId: String(format: "hist-DEMO-STRAP-01-%04d", idx),
                deviceId: "DEMO-STRAP-01",
                deviceClockRef: 1_765_400_000,
                wallClockRef: 1_765_400_000 + Double(idx),
                framesB64: ["AAAA"],
                createdAt: Double(idx)
            )
            try store.enqueueRawBatch(rec)
        }
        let capBatch = try store.pendingRawBatches(limit: 30)
        let capDecision = BackgroundOutboxPager.applyPageOutcome(
            store: store,
            httpStatusCode: 200,
            hasTransportError: false,
            outcomes: capBatch.map { RawBulkBatchOutcome(batchId: $0.batchId, status: "ok") },
            currentPage: 50,
            maxPages: 50,
            isForegroundSyncActive: false,
            now: now
        )
        XCTAssertTrue(capDecision.succeeded)
        XCTAssertEqual(capDecision.remainingPendingCount, 10)
        XCTAssertFalse(capDecision.shouldEnqueueNextPage)
    }

    func testPedometerUpsertSkipsUnchangedSyncedBucketAndHasCachedSleepDetail() throws {
        let store = try WhoopStore(inMemory: true)
        let b = PedometerOutboxRecord(
            deviceId: "DEMO-STRAP-01",
            startTs: 1_765_400_000,
            endTs: 1_765_400_900,
            steps: 320,
            distanceM: 240.0
        )
        XCTAssertEqual(try store.upsertPedometerBuckets([b]), 1)
        try store.markPedometerBucketsSynced(
            keys: [(deviceId: "DEMO-STRAP-01", startTs: 1_765_400_000, source: "iphone_coremotion")],
            at: 1_765_401_000
        )
        XCTAssertTrue(try store.pendingPedometerBuckets(deviceId: "DEMO-STRAP-01").isEmpty)

        // Identical re-read must NOT re-queue into pending outbox
        XCTAssertEqual(try store.upsertPedometerBuckets([b]), 0)
        XCTAssertTrue(try store.pendingPedometerBuckets(deviceId: "DEMO-STRAP-01").isEmpty)

        // Increased step count in open bucket MUST re-queue into pending outbox
        var bUpdated = b
        bUpdated.steps = 410
        XCTAssertEqual(try store.upsertPedometerBuckets([bUpdated]), 1)
        XCTAssertEqual(try store.pendingPedometerBuckets(deviceId: "DEMO-STRAP-01").first?.steps, 410)

        // hasCachedSleepDetail fast existence check
        XCTAssertFalse(try store.hasCachedSleepDetail(deviceId: "DEMO-STRAP-01", day: "2026-12-20"))
        let detail = SleepDetailPayload(
            deviceId: "DEMO-STRAP-01",
            formulaVersion: "v1.0.0",
            startTs: "2026-12-19T23:00:00Z",
            endTs: "2026-12-20T06:30:00Z"
        )
        try store.saveCachedSleepDetail(
            try CachedSleepDetailRecord(deviceId: "DEMO-STRAP-01", day: "2026-12-20", payload: detail)
        )
        XCTAssertTrue(try store.hasCachedSleepDetail(deviceId: "DEMO-STRAP-01", day: "2026-12-20"))
    }

    // MARK: - False quarantine repair, retry & transient classification

    func testFalseQuarantineRepairRetryAndTransientClassifier() throws {
        // Classifier: transient_error must stay out of quarantine; unknown/error failures quarantine.
        let classified = RawBulkResultClassifier.classify([
            RawBulkBatchOutcome(batchId: "b-ok", status: "ok"),
            RawBulkBatchOutcome(batchId: "b-dup", status: "duplicate"),
            RawBulkBatchOutcome(batchId: "b-trans", status: "transient_error", error: "HTTP 503"),
            RawBulkBatchOutcome(batchId: "b-err", status: "error", error: "Invalid base64"),
            RawBulkBatchOutcome(batchId: "b-other", status: "weird_status", error: "Unexpected"),
        ])
        XCTAssertEqual(classified.syncedBatchIds, ["b-ok", "b-dup"])
        XCTAssertEqual(classified.transientBatchIds, ["b-trans"])
        XCTAssertEqual(classified.failedBatches.map(\.batchId), ["b-err", "b-other"])
        XCTAssertFalse(classified.failedBatches.contains(where: { $0.batchId == "b-trans" }))

        let tempDir = FileManager.default.temporaryDirectory
            .appendingPathComponent("whoop-flight-quarantine-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: tempDir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: tempDir) }
        let dbPath = tempDir.appendingPathComponent("whoop_test.sqlite").path

        do {
            let store = try WhoopStore(path: dbPath)

            // A synced batch must NEVER be marked failed by a concurrent stale error.
            let synced = try RawOutboxRecord(
                batchId: "synced-1",
                deviceId: "DEMO-STRAP-01",
                deviceClockRef: 1_765_400_000,
                wallClockRef: 1_765_400_000,
                framesB64: ["AAAA"],
                createdAt: 100,
                syncedAt: 1_000
            )
            XCTAssertTrue(try store.enqueueRawBatch(synced))
            try store.markRawBatchFailed(batchId: "synced-1", error: "late concurrent error", at: 2_000)
            XCTAssertEqual(try store.failedRawBatchCount(), 0)

            // Legacy corrupted row: already synced AND marked failed -> repaired.
            let corrupted = try RawOutboxRecord(
                batchId: "corrupt-1",
                deviceId: "DEMO-STRAP-01",
                deviceClockRef: 1_765_400_000,
                wallClockRef: 1_765_400_000,
                framesB64: ["BBBB"],
                createdAt: 110,
                syncedAt: 1_200,
                failedAt: 1_500,
                lastError: "false quarantine"
            )
            XCTAssertTrue(try store.enqueueRawBatch(corrupted))
            XCTAssertEqual(try store.repairFalseQuarantinedBatches(), 1)
            XCTAssertEqual(try store.repairFalseQuarantinedBatches(), 0)

            // Genuinely failed unsynced batch -> retryFailedRawBatches unblocks it.
            let bad = try RawOutboxRecord(
                batchId: "bad-1",
                deviceId: "DEMO-STRAP-01",
                deviceClockRef: 1_765_400_000,
                wallClockRef: 1_765_400_000,
                framesB64: ["CCCC"],
                createdAt: 120
            )
            XCTAssertTrue(try store.enqueueRawBatch(bad))
            try store.markRawBatchFailed(batchId: "bad-1", error: "HTTP 422", at: 1_600)
            XCTAssertEqual(try store.failedRawBatchCount(), 1)
            XCTAssertEqual(try store.pendingRawBatchCount(), 0)
            XCTAssertEqual(try store.retryFailedRawBatches(), 1)
            XCTAssertEqual(try store.failedRawBatchCount(), 0)
            XCTAssertEqual(try store.pendingRawBatches().map(\.batchId), ["bad-1"])

            // Direct DB inspection of the repaired rows.
            let reader = try DatabaseQueue(path: dbPath)
            let syncedRow = try XCTUnwrap(try reader.read { db in
                try Row.fetchOne(db, sql: "SELECT syncedAt, failedAt, lastError FROM raw_outbox WHERE batchId = ?", arguments: ["synced-1"])
            })
            let syncedRowSyncedAt: Double? = syncedRow["syncedAt"]
            let syncedRowFailedAt: Double? = syncedRow["failedAt"]
            XCTAssertNotNil(syncedRowSyncedAt)
            XCTAssertNil(syncedRowFailedAt)
            let corruptRow = try XCTUnwrap(try reader.read { db in
                try Row.fetchOne(db, sql: "SELECT syncedAt, failedAt, lastError FROM raw_outbox WHERE batchId = ?", arguments: ["corrupt-1"])
            })
            let corruptRowSyncedAt: Double? = corruptRow["syncedAt"]
            let corruptRowFailedAt: Double? = corruptRow["failedAt"]
            let corruptRowLastError: String? = corruptRow["lastError"]
            XCTAssertNotNil(corruptRowSyncedAt)
            XCTAssertNil(corruptRowFailedAt)
            XCTAssertNil(corruptRowLastError)
        }

        // Auto-repair runs in init: reopen a DB containing a false-quarantined row.
        let autoPath = tempDir.appendingPathComponent("whoop_auto_repair.sqlite").path
        do {
            let seedStore = try WhoopStore(path: autoPath)
            let corrupted = try RawOutboxRecord(
                batchId: "auto-corrupt",
                deviceId: "DEMO-STRAP-01",
                deviceClockRef: 1_765_400_000,
                wallClockRef: 1_765_400_000,
                framesB64: ["DDDD"],
                syncedAt: 1_000,
                failedAt: 1_100,
                lastError: "legacy false quarantine"
            )
            XCTAssertTrue(try seedStore.enqueueRawBatch(corrupted))
        }
        let reopened = try WhoopStore(path: autoPath)
        XCTAssertEqual(try reopened.repairFalseQuarantinedBatches(), 0, "init must have auto-repaired the false quarantine row")
        let reader = try DatabaseQueue(path: autoPath)
        let row = try XCTUnwrap(try reader.read { db in
            try Row.fetchOne(db, sql: "SELECT failedAt, lastError FROM raw_outbox WHERE batchId = ?", arguments: ["auto-corrupt"])
        })
        let rowFailedAt: Double? = row["failedAt"]
        let rowLastError: String? = row["lastError"]
        XCTAssertNil(rowFailedAt)
        XCTAssertNil(rowLastError)
    }

    // MARK: - FlightRecorder

    func testFlightRecorderCoalescesAndFlushNowPersistsEvents() async {
        let recorder = FlightRecorder(inMemory: true, flushIntervalSec: 60, flushBatchSize: 25)
        await recorder.record(ring: .ble, level: .info, event: "ev-1", detail: "connected")
        await recorder.record(ring: .outbox, level: .debug, event: "ev-2")
        await recorder.record(ring: .lifecycle, level: .info, event: "ev-3")
        await recorder.flushNow()

        let recent = await recorder.recentEvents(limit: 100)
        XCTAssertEqual(recent.count, 3)
        XCTAssertEqual(Set(recent.map(\.event)), Set(["ev-1", "ev-2", "ev-3"]))
        XCTAssertTrue(recent.allSatisfy { !$0.sessionId.isEmpty })
        XCTAssertEqual(Set(recent.map(\.sessionId)).count, 1)
    }

    func testFlightRecorderPrunesToMaxRowsKeepingLatest() async {
        let recorder = FlightRecorder(inMemory: true, maxRows: 5, maxAgeDays: 14)
        for idx in 1...12 {
            await recorder.record(
                ring: .ble,
                level: .info,
                event: "ev-\(idx)",
                immediateFlush: true
            )
        }
        await recorder.flushNow()

        let recent = await recorder.recentEvents(limit: 100)
        XCTAssertEqual(recent.count, 5)
        XCTAssertEqual(recent.map(\.event), ["ev-12", "ev-11", "ev-10", "ev-9", "ev-8"])
    }

    func testFlightRecorderPendingUnsyncedAndMarkEventsSynced() async {
        let recorder = FlightRecorder(inMemory: true)
        await recorder.record(ring: .outbox, level: .warn, event: "warn-event", immediateFlush: true)
        await recorder.record(ring: .outbox, level: .error, event: "error-event")
        await recorder.record(ring: .metrics, level: .info, event: "info-event", immediateFlush: true)

        let pending = await recorder.pendingUnsyncedEvents(limit: 200)
        XCTAssertEqual(pending.map(\.event), ["warn-event", "error-event", "info-event"])
        let maxId = pending.compactMap(\.id).max()
        XCTAssertNotNil(maxId)
        await recorder.markEventsSynced(upToId: maxId ?? 0, at: Date(timeIntervalSince1970: 1_000))
        let pendingAfter = await recorder.pendingUnsyncedEvents()
        XCTAssertTrue(pendingAfter.isEmpty)
        let allRecent = await recorder.recentEvents(limit: 100)
        XCTAssertEqual(allRecent.count, 3)
        XCTAssertTrue(allRecent.allSatisfy { $0.syncedAt == 1_000 })
    }

    func testFlightRecorderExportJSONLIsValidChronologicalAndPrivacySafe() async throws {
        let recorder = FlightRecorder(inMemory: true)
        let snapshot = FlightStateSnapshot(
            bleState: "connected",
            clockOk: true,
            trimPage: 42,
            wrapCount: 1,
            wristLagSec: 35,
            gattQueueDepth: 1,
            outboxPending: 2,
            outboxFailed: 0,
            appState: "active",
            bgTimeRemainingSec: 12.5,
            netPath: "wifi",
            backendProbeMs: 18
        )
        await recorder.record(ring: .ble, level: .info, event: "one", detail: "first", snapshot: snapshot, immediateFlush: true)
        await recorder.record(ring: .outbox, level: .warn, event: "two", detail: "second", immediateFlush: true)
        await recorder.record(ring: .metrics, level: .info, event: "three", immediateFlush: true)

        let data = await recorder.exportJSONL(limit: 1000)
        let text = try XCTUnwrap(String(data: data, encoding: .utf8))
        let lines = text.split(separator: "\n").map(String.init)
        XCTAssertEqual(lines.count, 3)

        let decoder = JSONDecoder()
        let decoded = try lines.map { line -> FlightEventRecord in
            let obj = try JSONSerialization.jsonObject(with: Data(line.utf8))
            XCTAssertTrue(obj is [String: Any])
            return try decoder.decode(FlightEventRecord.self, from: Data(line.utf8))
        }
        XCTAssertEqual(decoded.map(\.event), ["one", "two", "three"])
        let timestamps = decoded.map(\.ts)
        XCTAssertTrue(zip(timestamps, timestamps.dropFirst()).allSatisfy { $0 <= $1 })
        let sessionId = await recorder.sessionId
        XCTAssertEqual(decoded.first?.sessionId, sessionId)

        let lower = text.lowercased()
        for forbidden in ["heart_rate", "rr_ms", "raw_frame", "framesb64", "bpm"] {
            XCTAssertFalse(lower.contains(forbidden), "FlightRecorder export must not contain biometric field \(forbidden)")
        }
    }

    @MainActor
    func testGattCommandQueueStrictFIFOAndSafetyTimeoutPreventsDeadlock() async {
        var dispatched: [String] = []
        var timedOut: [String] = []
        let queue = GattCommandQueue(
            safetyTimeoutSec: 0.05,
            onDispatch: { dispatched.append($0.label) },
            onSafetyTimeout: { timedOut.append($0.label) }
        )

        queue.enqueue(Data([0x01]), label: "a")
        queue.enqueue(Data([0x02]), label: "b")
        queue.enqueue(Data([0x03]), label: "c")
        XCTAssertEqual(dispatched, ["a"])
        XCTAssertTrue(queue.hasWriteInFlight)
        XCTAssertEqual(queue.pendingCount, 2)
        XCTAssertEqual(queue.totalQueueDepth, 3)

        // Strict FIFO: each completion dispatches exactly the next queued item.
        queue.handleWriteCompleted()
        XCTAssertEqual(dispatched, ["a", "b"])
        XCTAssertEqual(queue.pendingCount, 1)
        XCTAssertEqual(queue.totalQueueDepth, 2)

        queue.handleWriteCompleted()
        XCTAssertEqual(dispatched, ["a", "b", "c"])
        XCTAssertEqual(queue.pendingCount, 0)
        XCTAssertEqual(queue.totalQueueDepth, 1)

        // Let the safety timer expire for "c": it must release the queue, not deadlock.
        try? await Task.sleep(nanoseconds: 150_000_000)
        XCTAssertEqual(timedOut, ["c"])
        XCTAssertFalse(queue.hasWriteInFlight)
        XCTAssertEqual(queue.totalQueueDepth, 0)

        // reset() clears pending items and any in-flight state.
        queue.enqueue(Data([0x04]), label: "d")
        queue.enqueue(Data([0x05]), label: "e")
        XCTAssertEqual(queue.totalQueueDepth, 2)
        queue.reset()
        XCTAssertFalse(queue.hasWriteInFlight)
        XCTAssertEqual(queue.pendingCount, 0)
        XCTAssertEqual(queue.totalQueueDepth, 0)
    }

    @MainActor
    func testGattCommandQueuePerWriteExtendedTimeoutHonorsHelloHandshakeOverride() async {
        var dispatched: [String] = []
        var timedOut: [(String, TimeInterval?)] = []
        let queue = GattCommandQueue(
            safetyTimeoutSec: 0.04,
            onDispatch: { dispatched.append($0.label) },
            onSafetyTimeout: { timedOut.append(($0.label, $0.timeoutSec)) }
        )

        // Extended per-write timeout (0.25s) must NOT fire at the default 0.04s threshold
        queue.enqueue(Data([0x23]), label: "getHelloHarvard", timeoutSec: 0.25)
        XCTAssertEqual(dispatched, ["getHelloHarvard"])

        try? await Task.sleep(nanoseconds: 100_000_000) // 0.10s > 0.04s default, < 0.25s override
        XCTAssertTrue(timedOut.isEmpty, "Extended per-write timeout must not expire at default 0.04s")
        XCTAssertTrue(queue.hasWriteInFlight)

        // Normal completion releases slot cleanly; next write uses default 0.04s timeout
        queue.handleWriteCompleted()
        XCTAssertFalse(queue.hasWriteInFlight)

        queue.enqueue(Data([0x0B]), label: "cmd(11)")
        try? await Task.sleep(nanoseconds: 120_000_000)
        XCTAssertEqual(timedOut.count, 1)
        XCTAssertEqual(timedOut.first?.0, "cmd(11)")
        XCTAssertNil(timedOut.first?.1)
    }

    func testOutboxOwnershipCoordinatorSerializesConcurrentOwnersAndFastGateRespectsForegroundVsBackground() async {
        let tracker = PipelineTestTracker()
        let coordinator = OutboxOwnershipCoordinator()

        await withTaskGroup(of: Void.self) { group in
            group.addTask {
                try? await coordinator.runExclusive(owner: .foreground) {
                    await tracker.enter()
                    try? await Task.sleep(nanoseconds: 80_000_000)
                    await tracker.leave()
                }
            }
            group.addTask {
                try? await coordinator.runExclusive(owner: .background) {
                    await tracker.enter()
                    try? await Task.sleep(nanoseconds: 80_000_000)
                    await tracker.leave()
                }
            }
            await group.waitForAll()
        }
        let maxActive = await tracker.snapshot().maxActive
        XCTAssertEqual(maxActive, 1, "Only one outbox owner may be active at a time")

        // Foreground with no network fails immediately without probing.
        let noNetStart = Date()
        let noNetResult = await OutboxOwnershipCoordinator.evaluateFastGate(
            mode: .foreground,
            networkSatisfied: false
        ) {
            await tracker.recordProbe()
            return (reachable: true, latencyMs: 10, reason: nil)
        }
        XCTAssertLessThan(Date().timeIntervalSince(noNetStart), 0.5)
        XCTAssertEqual(noNetResult, .offline(reason: "Rete assente"))
        let callsAfterNoNet = await tracker.snapshot().probeCalls
        XCTAssertEqual(callsAfterNoNet, 0)

        // Foreground with network probes and reports offline when unreachable.
        let offlineResult = await OutboxOwnershipCoordinator.evaluateFastGate(
            mode: .foreground,
            networkSatisfied: true
        ) {
            await tracker.recordProbe()
            return (reachable: false, latencyMs: nil, reason: "probe timeout")
        }
        XCTAssertEqual(offlineResult, .offline(reason: "probe timeout"))

        // Foreground reachable returns latency.
        let reachableResult = await OutboxOwnershipCoordinator.evaluateFastGate(
            mode: .foreground,
            networkSatisfied: true,
            probe: { (reachable: true, latencyMs: 12, reason: nil) }
        )
        XCTAssertEqual(reachableResult, .reachable(latencyMs: 12))

        // Background skips the fast gate entirely and never invokes probe.
        let backgroundStart = Date()
        let backgroundResult = await OutboxOwnershipCoordinator.evaluateFastGate(
            mode: .background,
            networkSatisfied: true
        ) {
            await tracker.recordProbe()
            return (reachable: true, latencyMs: 5, reason: nil)
        }
        XCTAssertLessThan(Date().timeIntervalSince(backgroundStart), 0.5)
        XCTAssertEqual(backgroundResult, .skippedForBackground)
        let callsAfterBackground = await tracker.snapshot().probeCalls
        XCTAssertEqual(callsAfterBackground, 1)
    }

    func testPipelineChainSnapshotNeverReportsHealthyWhenStrapWatchdogFailed() {
        let strap = StrapRingState(
            severity: .error,
            summary: "Watchdog scaduto",
            detail: "Nessun dato dal polso",
            lastOutcome: .failedWatchdog(started: true, recoveryAttempted: false)
        )
        let outbox = OutboxRingState(
            severity: .ok,
            summary: "Tutto sincronizzato",
            pendingCount: 0,
            failedCount: 0,
            netPath: "wifi",
            backendReachable: true,
            backendProbeMs: 18
        )
        let metrics = MetricsRingState(
            severity: .ok,
            summary: "Metriche aggiornate",
            isRecomputing: false
        )
        let snapshot = PipelineChainSnapshot(strap: strap, outbox: outbox, metrics: metrics)

        XCTAssertFalse(snapshot.overallHealthy)
        XCTAssertEqual(snapshot.recommendedAction, .recoverStrap(label: "Sblocca e riprova fascia"))
    }
}

private actor PipelineTestTracker {
    private var active = 0
    private var maxActive = 0
    private var probeCalls = 0

    func enter() {
        active += 1
        if active > maxActive { maxActive = active }
    }

    func leave() {
        active -= 1
    }

    func recordProbe() {
        probeCalls += 1
    }

    func snapshot() -> (maxActive: Int, probeCalls: Int) {
        (maxActive, probeCalls)
    }
}
