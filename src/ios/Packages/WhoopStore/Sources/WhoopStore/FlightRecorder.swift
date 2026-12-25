import Foundation
import GRDB
#if canImport(OSLog)
import OSLog
#endif

/// Logical subsystem ring for flight-recorder events.
public enum FlightRing: String, Codable, Sendable {
    case ble
    case outbox
    case metrics
    case lifecycle
}

/// Severity level for flight-recorder events (`warn`/`error` flush immediately).
public enum FlightLevel: String, Codable, Sendable {
    case debug
    case info
    case warn
    case error
}

/// Compact, privacy-safe snapshot of app/ble state (ZERO raw biometric data).
public struct FlightStateSnapshot: Codable, Equatable, Sendable {
    public var bleState: String
    public var clockOk: Bool
    public var trimPage: Int64
    public var wrapCount: UInt32
    public var wristLagSec: Int?
    public var gattQueueDepth: Int
    public var outboxPending: Int
    public var outboxFailed: Int
    public var appState: String
    public var bgTimeRemainingSec: Double?
    public var netPath: String
    public var backendProbeMs: Int?

    public init(
        bleState: String = "unknown",
        clockOk: Bool = false,
        trimPage: Int64 = 0,
        wrapCount: UInt32 = 0,
        wristLagSec: Int? = nil,
        gattQueueDepth: Int = 0,
        outboxPending: Int = 0,
        outboxFailed: Int = 0,
        appState: String = "unknown",
        bgTimeRemainingSec: Double? = nil,
        netPath: String = "unknown",
        backendProbeMs: Int? = nil
    ) {
        self.bleState = bleState
        self.clockOk = clockOk
        self.trimPage = trimPage
        self.wrapCount = wrapCount
        self.wristLagSec = wristLagSec
        self.gattQueueDepth = gattQueueDepth
        self.outboxPending = outboxPending
        self.outboxFailed = outboxFailed
        self.appState = appState
        self.bgTimeRemainingSec = bgTimeRemainingSec
        self.netPath = netPath
        self.backendProbeMs = backendProbeMs
    }
}

/// One persisted flight-recorder event row (`flight_events`).
public struct FlightEventRecord: Codable, Equatable, Sendable, FetchableRecord, PersistableRecord {
    public static let databaseTableName = "flight_events"

    public var id: Int64?
    public var ts: TimeInterval
    public var sessionId: String
    public var ring: String
    public var level: String
    public var event: String
    public var detail: String?
    public var stateJson: String?
    public var syncedAt: TimeInterval?

    public init(
        id: Int64? = nil,
        ts: TimeInterval = Date().timeIntervalSince1970,
        sessionId: String,
        ring: String,
        level: String,
        event: String,
        detail: String? = nil,
        stateJson: String? = nil,
        syncedAt: TimeInterval? = nil
    ) {
        self.id = id
        self.ts = ts
        self.sessionId = sessionId
        self.ring = ring
        self.level = level
        self.event = event
        self.detail = detail
        self.stateJson = stateJson
        self.syncedAt = syncedAt
    }

    public mutating func didInsert(_ inserted: InsertionSuccess) {
        id = inserted.rowID
    }
}

/// Lightweight, fail-silent, thread-safe "black box" event recorder backed by a separate
/// SQLite WAL database so it never interferes with the main `WhoopStore` database.
public actor FlightRecorder {
    private let dbQueue: DatabaseQueue?
    private let maxRows: Int
    private let maxAgeDays: Double
    private let flushInterval: TimeInterval
    private let flushBatchSize: Int
    private let nowProvider: @Sendable () -> TimeInterval
    public let sessionId: String = UUID().uuidString

    private var buffer: [FlightEventRecord] = []
    private var lastFlushAt: TimeInterval
    private var flushTask: Task<Void, Never>?

    /// Opens `whoop_flight_recorder.sqlite` in Application Support by default (or the explicit
    /// `path`, or an ephemeral in-memory DB). Never throws: on any filesystem/DB failure it falls
    /// back to an in-memory database so the recorder stays 100% fail-silent for callers.
    public init(
        path: String? = nil,
        inMemory: Bool = false,
        maxRows: Int = 5_000,
        maxAgeDays: Double = 14,
        flushIntervalSec: TimeInterval = 5.0,
        flushBatchSize: Int = 25,
        nowProvider: @escaping @Sendable () -> TimeInterval = { Date().timeIntervalSince1970 }
    ) {
        self.maxRows = max(1, maxRows)
        self.maxAgeDays = max(0, maxAgeDays)
        self.flushInterval = max(0.05, flushIntervalSec)
        self.flushBatchSize = max(1, flushBatchSize)
        self.nowProvider = nowProvider
        self.lastFlushAt = nowProvider()

        if inMemory {
            self.dbQueue = Self.openDatabase(inMemory: true, path: nil)
        } else if let resolvedPath = path ?? (try? Self.defaultDatabasePath()),
                  let persistent = Self.openDatabase(inMemory: false, path: resolvedPath) {
            self.dbQueue = persistent
        } else {
            self.dbQueue = Self.openDatabase(inMemory: true, path: nil)
        }
    }

    /// Default on-disk location inside the app sandbox (separate from `whoop_local.sqlite`).
    public static func defaultDatabasePath() throws -> String {
        let support = try FileManager.default.url(
            for: .applicationSupportDirectory,
            in: .userDomainMask,
            appropriateFor: nil,
            create: true
        )
        WhoopStore.applyBackgroundSafeFileProtection(toPath: support.path)
        return support.appendingPathComponent("whoop_flight_recorder.sqlite").path
    }

    private static func openDatabase(inMemory: Bool, path: String?) -> DatabaseQueue? {
        do {
            let queue: DatabaseQueue
            if inMemory || path == nil {
                queue = try DatabaseQueue()
            } else if let path {
                let url = URL(fileURLWithPath: path)
                let dirURL = url.deletingLastPathComponent()
                try FileManager.default.createDirectory(at: dirURL, withIntermediateDirectories: true)
                WhoopStore.applyBackgroundSafeFileProtection(toPath: dirURL.path)

                var config = Configuration()
                config.prepareDatabase { db in
                    try db.execute(sql: "PRAGMA journal_mode = WAL;")
                    try db.execute(sql: "PRAGMA synchronous = NORMAL;")
                }
                queue = try DatabaseQueue(path: path, configuration: config)
                WhoopStore.applyBackgroundSafeFileProtection(toDatabasePath: path)
            } else {
                queue = try DatabaseQueue()
            }

            try queue.write { db in
                try db.execute(sql: """
                    CREATE TABLE IF NOT EXISTS flight_events (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        ts DOUBLE NOT NULL,
                        sessionId TEXT NOT NULL,
                        ring TEXT NOT NULL,
                        level TEXT NOT NULL,
                        event TEXT NOT NULL,
                        detail TEXT,
                        stateJson TEXT,
                        syncedAt DOUBLE
                    )
                    """)
                try db.execute(sql: "CREATE INDEX IF NOT EXISTS flight_events_ts_idx ON flight_events(ts)")
                try db.execute(sql: "CREATE INDEX IF NOT EXISTS flight_events_synced_idx ON flight_events(syncedAt, id)")
            }
            if let path {
                WhoopStore.applyBackgroundSafeFileProtection(toDatabasePath: path)
            }
            return queue
        } catch {
            return nil
        }
    }

    // MARK: - Recording

    /// Appends an event to the RAM buffer and flushes in batches every `flushIntervalSec` seconds
    /// or at `flushBatchSize` events. `warn`/`error` (or `immediateFlush`) flush immediately.
    public func record(
        ring: FlightRing,
        level: FlightLevel,
        event: String,
        detail: String? = nil,
        snapshot: FlightStateSnapshot? = nil,
        immediateFlush: Bool = false
    ) {
        let now = nowProvider()
        var stateJson: String?
        if let snapshot, let data = try? JSONEncoder().encode(snapshot) {
            stateJson = String(decoding: data, as: UTF8.self)
        }

        let record = FlightEventRecord(
            ts: now,
            sessionId: sessionId,
            ring: ring.rawValue,
            level: level.rawValue,
            event: event,
            detail: detail,
            stateJson: stateJson,
            syncedAt: nil
        )
        buffer.append(record)

        #if canImport(OSLog)
        let subsystem = Bundle.main.bundleIdentifier ?? "com.example.openstrap"
        let logger = Logger(subsystem: subsystem, category: ring.rawValue)
        let message = detail.map { "\(event): \($0)" } ?? event
        switch level {
        case .debug:
            logger.debug("\(message, privacy: .public)")
        case .info:
            logger.info("\(message, privacy: .public)")
        case .warn:
            logger.warning("\(message, privacy: .public)")
        case .error:
            logger.error("\(message, privacy: .public)")
        }
        #endif

        let shouldFlush = immediateFlush
            || level == .warn
            || level == .error
            || buffer.count >= flushBatchSize
            || (now - lastFlushAt >= flushInterval)
        if shouldFlush {
            flushLocked(now: now)
        } else {
            scheduleOneShotFlushIfNeeded()
        }
    }

    /// Forces an immediate batch flush of all buffered events.
    public func flushNow() {
        flushTask?.cancel()
        flushTask = nil
        flushLocked(now: nowProvider())
    }

    private func flushIfDue() {
        flushTask = nil
        guard !buffer.isEmpty else { return }
        flushLocked(now: nowProvider())
    }

    private func scheduleOneShotFlushIfNeeded() {
        guard flushTask == nil, !buffer.isEmpty else { return }
        let interval = flushInterval
        flushTask = Task { [weak self] in
            let nanos = UInt64(max(0.05, interval) * 1_000_000_000)
            do {
                try await Task.sleep(nanoseconds: nanos)
            } catch {
                return
            }
            guard let self else { return }
            await self.flushIfDue()
        }
    }

    private func flushLocked(now: TimeInterval) {
        flushTask?.cancel()
        flushTask = nil
        lastFlushAt = now
        guard let dbQueue, !buffer.isEmpty else { return }
        let toInsert = buffer
        do {
            try dbQueue.write { db in
                for idx in toInsert.indices {
                    try toInsert[idx].insert(db)
                }
                // Single-statement O(log N) pruning: keep at most maxRows and drop rows older than maxAgeDays.
                let cutoff = now - maxAgeDays * 86_400
                try db.execute(
                    sql: "DELETE FROM flight_events WHERE id <= COALESCE((SELECT MAX(id) - ? FROM flight_events), 0) OR ts < ?",
                    arguments: [maxRows, cutoff]
                )
            }
            buffer.removeAll(keepingCapacity: true)
        } catch {
            // Fail-silent: keep bounded RAM buffer for a later retry.
            if buffer.count > 500 {
                buffer.removeFirst(buffer.count - 500)
            }
        }
    }

    // MARK: - Sync & Diagnostics

    /// Flushes first, then returns unsynced events oldest-first.
    public func pendingUnsyncedEvents(limit: Int = 200) -> [FlightEventRecord] {
        flushNow()
        guard let dbQueue else { return [] }
        do {
            return try dbQueue.read { db in
                try FlightEventRecord.fetchAll(
                    db,
                    sql: "SELECT * FROM flight_events WHERE syncedAt IS NULL ORDER BY ts ASC, id ASC LIMIT ?",
                    arguments: [max(0, limit)]
                )
            }
        } catch {
            return []
        }
    }

    /// Marks events with `id <= maxId` as synced.
    public func markEventsSynced(upToId maxId: Int64, at date: Date = Date()) {
        guard let dbQueue else { return }
        do {
            try dbQueue.write { db in
                try db.execute(
                    sql: "UPDATE flight_events SET syncedAt = ? WHERE id <= ? AND syncedAt IS NULL",
                    arguments: [date.timeIntervalSince1970, maxId]
                )
            }
        } catch {
            // Fail-silent.
        }
    }

    /// Most recent events first (for the Diagnostics UI). Flushes buffered events first.
    public func recentEvents(limit: Int = 100) -> [FlightEventRecord] {
        flushNow()
        guard let dbQueue else { return [] }
        do {
            return try dbQueue.read { db in
                try FlightEventRecord.fetchAll(
                    db,
                    sql: "SELECT * FROM flight_events ORDER BY ts DESC, id DESC LIMIT ?",
                    arguments: [max(0, limit)]
                )
            }
        } catch {
            return []
        }
    }

    /// Exports up to `limit` most recent events as JSON Lines in chronological order.
    public func exportJSONL(limit: Int = 1000) -> Data {
        flushNow()
        guard let dbQueue else { return Data() }
        let events: [FlightEventRecord]
        do {
            events = try dbQueue.read { db in
                try FlightEventRecord.fetchAll(
                    db,
                    sql: """
                        SELECT * FROM (
                            SELECT * FROM flight_events
                            ORDER BY ts DESC, id DESC
                            LIMIT ?
                        )
                        ORDER BY ts ASC, id ASC
                        """,
                    arguments: [max(0, limit)]
                )
            }
        } catch {
            return Data()
        }

        let encoder = JSONEncoder()
        var output = Data()
        for event in events {
            guard let line = try? encoder.encode(event) else { continue }
            output.append(line)
            output.append(0x0A)
        }
        return output
    }
}
