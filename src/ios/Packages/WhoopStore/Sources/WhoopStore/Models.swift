import Foundation
import GRDB

/// Offline outbox record for a batch of raw BLE frames waiting to sync to `/v1/ingest/raw`.
public struct RawOutboxRecord: Codable, FetchableRecord, PersistableRecord, Equatable, Sendable {
    public static let databaseTableName = "raw_outbox"

    public let batchId: String
    public let deviceId: String
    public let deviceClockRef: Int64
    public let wallClockRef: TimeInterval
    public let framesB64JSON: String
    public let packetCount: Int
    public let firmwareVersion: String?
    public let mac: String?
    public let deviceName: String?
    public let tzOffsetMin: Int?
    public let createdAt: TimeInterval
    public var syncedAt: TimeInterval?
    public var failedAt: TimeInterval?
    public var lastError: String?

    public init(
        batchId: String,
        deviceId: String,
        deviceClockRef: Int64,
        wallClockRef: TimeInterval,
        framesB64: [String],
        firmwareVersion: String? = nil,
        mac: String? = nil,
        deviceName: String? = nil,
        tzOffsetMin: Int? = nil,
        createdAt: TimeInterval = Date().timeIntervalSince1970,
        syncedAt: TimeInterval? = nil,
        failedAt: TimeInterval? = nil,
        lastError: String? = nil
    ) throws {
        self.batchId = batchId
        self.deviceId = deviceId
        self.deviceClockRef = deviceClockRef
        self.wallClockRef = wallClockRef
        let data = try JSONEncoder().encode(framesB64)
        self.framesB64JSON = String(decoding: data, as: UTF8.self)
        self.packetCount = framesB64.count
        self.firmwareVersion = firmwareVersion
        self.mac = mac
        self.deviceName = deviceName
        self.tzOffsetMin = tzOffsetMin
        self.createdAt = createdAt
        self.syncedAt = syncedAt
        self.failedAt = failedAt
        self.lastError = lastError
    }

    public func decodedFramesB64() throws -> [String] {
        guard let data = framesB64JSON.data(using: .utf8) else { return [] }
        return try JSONDecoder().decode([String].self, from: data)
    }
}

/// Persistent per-device backfill watermark and clock/firmware metadata.
public struct BackfillCursorRecord: Codable, FetchableRecord, PersistableRecord, Equatable, Sendable {
    public static let databaseTableName = "backfill_cursors"

    public let deviceId: String
    public var lastTrim: Int64
    public var lastClockSyncAt: TimeInterval?
    public var lastFirmwareVersion: String?
    public var updatedAt: TimeInterval

    public init(
        deviceId: String,
        lastTrim: Int64 = 0,
        lastClockSyncAt: TimeInterval? = nil,
        lastFirmwareVersion: String? = nil,
        updatedAt: TimeInterval = Date().timeIntervalSince1970
    ) {
        self.deviceId = deviceId
        self.lastTrim = lastTrim
        self.lastClockSyncAt = lastClockSyncAt
        self.lastFirmwareVersion = lastFirmwareVersion
        self.updatedAt = updatedAt
    }
}

/// Canonical workout categories in consumer display order.
/// Supports backward-compatible decoding for legacy values (e.g. `"cardio"`).
public enum WorkoutCategory: String, CaseIterable, Identifiable, Codable, Sendable {
    case padel    = "padel"
    case strength = "strength"
    case cycling  = "cycling"
    case walking  = "walking"
    case hiit     = "hiit"
    case mobility = "mobility"
    case other    = "other"
    case running  = "running"

    public var id: String { rawValue }

    /// Consumer Italian display label.
    public var label: String {
        switch self {
        case .padel:    return "Padel"
        case .strength: return "Pesi"
        case .cycling:  return "Cyclette"
        case .walking:  return "Camminata"
        case .hiit:     return "HIIT"
        case .mobility: return "Mobilità"
        case .other:    return "Altro"
        case .running:  return "Corsa"
        }
    }

    /// SF Symbol icon name.
    public var icon: String {
        switch self {
        case .padel:    return "figure.tennis"
        case .strength: return "dumbbell.fill"
        case .cycling:  return "bicycle"
        case .walking:  return "figure.walk"
        case .hiit:     return "flame.fill"
        case .mobility: return "figure.flexibility"
        case .other:    return "bolt.fill"
        case .running:  return "figure.run"
        }
    }

    /// Maps canonical raw values as well as legacy `"cardio"` or unknown strings safely without throwing.
    public init(rawOrLegacy value: String) {
        let normalized = value.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        if let exact = WorkoutCategory(rawValue: normalized) {
            self = exact
            return
        }
        switch normalized {
        case "cardio":
            self = .other
        default:
            self = .other
        }
    }

    public init(from decoder: Decoder) throws {
        let container = try decoder.singleValueContainer()
        let raw = (try? container.decode(String.self)) ?? "other"
        self = WorkoutCategory(rawOrLegacy: raw)
    }

    public func encode(to encoder: Encoder) throws {
        var container = encoder.singleValueContainer()
        try container.encode(rawValue)
    }
}

/// Offline-first manual workout waiting to sync to `/v1/workouts/manual` or synced from `/v1/workouts`.
public struct ManualWorkoutRecord: Codable, FetchableRecord, PersistableRecord, Equatable, Sendable {
    public static let databaseTableName = "manual_workouts"

    public let workoutId: String
    public let deviceId: String
    public var category: String
    public var startTs: TimeInterval
    public var endTs: TimeInterval
    public var srpe: Int?
    public var tagsJSON: String
    public var notes: String?
    public var hrmaxUsed: Double?
    public let createdAt: TimeInterval
    public var syncedAt: TimeInterval?
    public var failedAt: TimeInterval?
    public var lastError: String?
    public var tzOffsetMin: Int?
    public var recoveryProtocol: String
    public var activeDurationS: Int?
    public var deletedAt: Double?
    public var deleteSyncedAt: Double?
    public var caloriesKcal: Double?
    public var avgHr: Double?
    public var strain: Double?

    public init(
        workoutId: String = UUID().uuidString.lowercased(),
        deviceId: String,
        category: String,
        startTs: TimeInterval,
        endTs: TimeInterval,
        srpe: Int? = nil,
        tags: [String] = [],
        notes: String? = nil,
        hrmaxUsed: Double? = nil,
        createdAt: TimeInterval = Date().timeIntervalSince1970,
        syncedAt: TimeInterval? = nil,
        failedAt: TimeInterval? = nil,
        lastError: String? = nil,
        tzOffsetMin: Int? = nil,
        recoveryProtocol: String = "unknown",
        activeDurationS: Int? = nil,
        deletedAt: Double? = nil,
        deleteSyncedAt: Double? = nil,
        caloriesKcal: Double? = nil,
        avgHr: Double? = nil,
        strain: Double? = nil
    ) throws {
        self.workoutId = workoutId
        self.deviceId = deviceId
        self.category = category
        self.startTs = startTs
        self.endTs = endTs
        self.srpe = srpe
        let data = try JSONEncoder().encode(tags)
        self.tagsJSON = String(decoding: data, as: UTF8.self)
        self.notes = notes
        self.hrmaxUsed = hrmaxUsed
        self.createdAt = createdAt
        self.syncedAt = syncedAt
        self.failedAt = failedAt
        self.lastError = lastError
        self.tzOffsetMin = tzOffsetMin
        self.recoveryProtocol = recoveryProtocol
        self.activeDurationS = activeDurationS
        self.deletedAt = deletedAt
        self.deleteSyncedAt = deleteSyncedAt
        self.caloriesKcal = caloriesKcal
        self.avgHr = avgHr
        self.strain = strain
    }

    public func decodedTags() throws -> [String] {
        guard let data = tagsJSON.data(using: .utf8) else { return [] }
        return try JSONDecoder().decode([String].self, from: data)
    }
}

/// Lossless JSON value wrapper for dynamic `metadata` dictionaries in `DailyMetricPayload`.
public enum JSONValue: Codable, Equatable, Sendable {
    case string(String)
    case number(Double)
    case bool(Bool)
    case array([JSONValue])
    case object([String: JSONValue])
    case null

    public init(from decoder: Decoder) throws {
        let container = try decoder.singleValueContainer()
        if container.decodeNil() {
            self = .null
        } else if let b = try? container.decode(Bool.self) {
            self = .bool(b)
        } else if let n = try? container.decode(Double.self) {
            self = .number(n)
        } else if let s = try? container.decode(String.self) {
            self = .string(s)
        } else if let arr = try? container.decode([JSONValue].self) {
            self = .array(arr)
        } else if let obj = try? container.decode([String: JSONValue].self) {
            self = .object(obj)
        } else {
            throw DecodingError.dataCorruptedError(in: container, debugDescription: "Unsupported JSONValue")
        }
    }

    public func encode(to encoder: Encoder) throws {
        var container = encoder.singleValueContainer()
        switch self {
        case .string(let s): try container.encode(s)
        case .number(let n): try container.encode(n)
        case .bool(let b): try container.encode(b)
        case .array(let arr): try container.encode(arr)
        case .object(let obj): try container.encode(obj)
        case .null: try container.encodeNil()
        }
    }
}

/// Server-computed sleep session payload aligned 1:1 with `DailySleepSessionResponse`.
public struct DailySleepSessionPayload: Codable, Equatable, Sendable, Identifiable {
    public var id: String { "\(startTs)-\(endTs)" }

    public let startTs: String
    public let endTs: String
    public let biometricDay: String?
    public let isNap: Bool
    public let sptMin: Double?
    public let tstMin: Double?
    public let wasoMin: Double?
    public let efficiency: Double?
    public let deepMin: Double?
    public let remMin: Double?
    public let lightMin: Double?
    public let unknownMin: Double?
    public let disturbances: Int?
    public let coveragePct: Double?
    public let rrCoveragePct: Double?
    public let restingHr: Double?
    public let avgHrv: Double?

    public init(
        startTs: String,
        endTs: String,
        biometricDay: String? = nil,
        isNap: Bool = false,
        sptMin: Double? = nil,
        tstMin: Double? = nil,
        wasoMin: Double? = nil,
        efficiency: Double? = nil,
        deepMin: Double? = nil,
        remMin: Double? = nil,
        lightMin: Double? = nil,
        unknownMin: Double? = nil,
        disturbances: Int? = nil,
        coveragePct: Double? = nil,
        rrCoveragePct: Double? = nil,
        restingHr: Double? = nil,
        avgHrv: Double? = nil
    ) {
        self.startTs = startTs
        self.endTs = endTs
        self.biometricDay = biometricDay
        self.isNap = isNap
        self.sptMin = sptMin
        self.tstMin = tstMin
        self.wasoMin = wasoMin
        self.efficiency = efficiency
        self.deepMin = deepMin
        self.remMin = remMin
        self.lightMin = lightMin
        self.unknownMin = unknownMin
        self.disturbances = disturbances
        self.coveragePct = coveragePct
        self.rrCoveragePct = rrCoveragePct
        self.restingHr = restingHr
        self.avgHrv = avgHrv
    }

    enum CodingKeys: String, CodingKey {
        case startTs = "start_ts"
        case endTs = "end_ts"
        case biometricDay = "biometric_day"
        case isNap = "is_nap"
        case sptMin = "spt_min"
        case tstMin = "tst_min"
        case wasoMin = "waso_min"
        case efficiency
        case deepMin = "deep_min"
        case remMin = "rem_min"
        case lightMin = "light_min"
        case unknownMin = "unknown_min"
        case disturbances
        case coveragePct = "coverage_pct"
        case rrCoveragePct = "rr_coverage_pct"
        case restingHr = "resting_hr"
        case avgHrv = "avg_hrv"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        startTs = try c.decode(String.self, forKey: .startTs)
        endTs = try c.decode(String.self, forKey: .endTs)
        biometricDay = try c.decodeIfPresent(String.self, forKey: .biometricDay)
        isNap = try c.decodeIfPresent(Bool.self, forKey: .isNap) ?? false
        sptMin = try c.decodeIfPresent(Double.self, forKey: .sptMin)
        tstMin = try c.decodeIfPresent(Double.self, forKey: .tstMin)
        wasoMin = try c.decodeIfPresent(Double.self, forKey: .wasoMin)
        efficiency = try c.decodeIfPresent(Double.self, forKey: .efficiency)
        deepMin = try c.decodeIfPresent(Double.self, forKey: .deepMin)
        remMin = try c.decodeIfPresent(Double.self, forKey: .remMin)
        lightMin = try c.decodeIfPresent(Double.self, forKey: .lightMin)
        unknownMin = try c.decodeIfPresent(Double.self, forKey: .unknownMin)
        disturbances = try c.decodeIfPresent(Int.self, forKey: .disturbances)
        coveragePct = try c.decodeIfPresent(Double.self, forKey: .coveragePct)
        rrCoveragePct = try c.decodeIfPresent(Double.self, forKey: .rrCoveragePct)
        restingHr = try c.decodeIfPresent(Double.self, forKey: .restingHr)
        avgHrv = try c.decodeIfPresent(Double.self, forKey: .avgHrv)
    }
}

/// Server-computed workout summary payload aligned 1:1 with `DailyWorkoutSummaryResponse`.
public struct DailyWorkoutSummaryPayload: Codable, Equatable, Sendable, Identifiable {
    public var id: String { workoutId }

    public let workoutId: String
    public let category: String
    public let startTs: String
    public let endTs: String
    public let srpe: Int?
    public let recoveryProtocol: String
    public let activeDurationS: Int?
    public let tzOffsetMin: Int?
    public let tags: [String]
    public let notes: String?
    public let avgHr: Double?
    public let peakHr: Int?
    public let robustPeakHr: Double?
    public let trimp: Double?
    public let strain: Double?
    public let srpeLoad: Double?
    public let hybridLoad: Double?
    public let caloriesKcal: Double?
    public let hrr1Min: Double?
    public let hrr2Min: Double?
    public let timeAbove85HrmaxS: Int?
    public let zoneTimePct: [String: Double]
    public let hrmaxUsed: Double?

    public init(
        workoutId: String,
        category: String,
        startTs: String,
        endTs: String,
        srpe: Int? = nil,
        recoveryProtocol: String = "unknown",
        activeDurationS: Int? = nil,
        tzOffsetMin: Int? = nil,
        tags: [String] = [],
        notes: String? = nil,
        avgHr: Double? = nil,
        peakHr: Int? = nil,
        robustPeakHr: Double? = nil,
        trimp: Double? = nil,
        strain: Double? = nil,
        srpeLoad: Double? = nil,
        hybridLoad: Double? = nil,
        caloriesKcal: Double? = nil,
        hrr1Min: Double? = nil,
        hrr2Min: Double? = nil,
        timeAbove85HrmaxS: Int? = nil,
        zoneTimePct: [String: Double] = [:],
        hrmaxUsed: Double? = nil
    ) {
        self.workoutId = workoutId
        self.category = category
        self.startTs = startTs
        self.endTs = endTs
        self.srpe = srpe
        self.recoveryProtocol = recoveryProtocol
        self.activeDurationS = activeDurationS
        self.tzOffsetMin = tzOffsetMin
        self.tags = tags
        self.notes = notes
        self.avgHr = avgHr
        self.peakHr = peakHr
        self.robustPeakHr = robustPeakHr
        self.trimp = trimp
        self.strain = strain
        self.srpeLoad = srpeLoad
        self.hybridLoad = hybridLoad
        self.caloriesKcal = caloriesKcal
        self.hrr1Min = hrr1Min
        self.hrr2Min = hrr2Min
        self.timeAbove85HrmaxS = timeAbove85HrmaxS
        self.zoneTimePct = zoneTimePct
        self.hrmaxUsed = hrmaxUsed
    }

    enum CodingKeys: String, CodingKey {
        case workoutId = "workout_id"
        case category
        case startTs = "start_ts"
        case endTs = "end_ts"
        case srpe
        case recoveryProtocol = "recovery_protocol"
        case activeDurationS = "active_duration_s"
        case tzOffsetMin = "tz_offset_min"
        case tags
        case notes
        case avgHr = "avg_hr"
        case peakHr = "peak_hr"
        case robustPeakHr = "robust_peak_hr"
        case trimp
        case strain
        case srpeLoad = "srpe_load"
        case hybridLoad = "hybrid_load"
        case caloriesKcal = "calories_kcal"
        case hrr1Min = "hrr_1min"
        case hrr2Min = "hrr_2min"
        case timeAbove85HrmaxS = "time_above_85_hrmax_s"
        case zoneTimePct = "zone_time_pct"
        case hrmaxUsed = "hrmax_used"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        workoutId = try c.decode(String.self, forKey: .workoutId)
        category = try c.decode(String.self, forKey: .category)
        startTs = try c.decode(String.self, forKey: .startTs)
        endTs = try c.decode(String.self, forKey: .endTs)
        srpe = try c.decodeIfPresent(Int.self, forKey: .srpe)
        recoveryProtocol = try c.decodeIfPresent(String.self, forKey: .recoveryProtocol) ?? "unknown"
        activeDurationS = try c.decodeIfPresent(Int.self, forKey: .activeDurationS)
        tzOffsetMin = try c.decodeIfPresent(Int.self, forKey: .tzOffsetMin)
        tags = try c.decodeIfPresent([String].self, forKey: .tags) ?? []
        notes = try c.decodeIfPresent(String.self, forKey: .notes)
        avgHr = try c.decodeIfPresent(Double.self, forKey: .avgHr)
        peakHr = try c.decodeIfPresent(Int.self, forKey: .peakHr)
        robustPeakHr = try c.decodeIfPresent(Double.self, forKey: .robustPeakHr)
        trimp = try c.decodeIfPresent(Double.self, forKey: .trimp)
        strain = try c.decodeIfPresent(Double.self, forKey: .strain)
        srpeLoad = try c.decodeIfPresent(Double.self, forKey: .srpeLoad)
        hybridLoad = try c.decodeIfPresent(Double.self, forKey: .hybridLoad)
        caloriesKcal = try c.decodeIfPresent(Double.self, forKey: .caloriesKcal)
        hrr1Min = try c.decodeIfPresent(Double.self, forKey: .hrr1Min)
        hrr2Min = try c.decodeIfPresent(Double.self, forKey: .hrr2Min)
        timeAbove85HrmaxS = try c.decodeIfPresent(Int.self, forKey: .timeAbove85HrmaxS)
        zoneTimePct = try c.decodeIfPresent([String: Double].self, forKey: .zoneTimePct) ?? [:]
        hrmaxUsed = try c.decodeIfPresent(Double.self, forKey: .hrmaxUsed)
    }
}

/// Server-computed daily metrics payload aligned 1:1 with `DailyMetricsItemResponse`.
public struct DailyMetricPayload: Codable, Equatable, Sendable, Identifiable {
    public var id: String { "\(deviceId):\(day)" }

    public let deviceId: String
    public let day: String
    public let formulaVersion: String
    public let tzOffsetMin: Int?
    public let provisional: Bool
    public let calibrating: Bool
    public let confidence: String?
    public let baselineStale: Bool
    public let wornPct: Double?
    public let recovery: Double?
    public let recoveryBand: String?
    public let restingHr: Double?
    public let avgHrv: Double?
    public let lnRmssd: Double?
    public let sleepTargetMin: Int?
    public let sleepPerformancePct: Double?
    public let totalSleepMin: Double?
    public let sptMin: Double?
    public let wasoMin: Double?
    public let efficiency: Double?
    public let deepMin: Double?
    public let remMin: Double?
    public let lightMin: Double?
    public let disturbances: Int?
    public let sleepConsistency: Double?
    public let sri: Double?
    public let socialJetlagMin: Double?
    public let strain: Double?
    public let trimp: Double?
    public let hybridLoad: Double?
    public let srpeLoadAu: Double?
    public let rrCoveragePct: Double?
    public let sleepCoveragePct: Double?
    public let respRateBpm: Double?
    public let skinTempDevZ: Double?
    public let caloriesKcal: Double?
    public let spo2Pct: Double?
    public let hybridSteps: Int?
    public let sleepStart: String?
    public let sleepEnd: String?
    public let metadata: [String: JSONValue]
    public let sleepSessions: [DailySleepSessionPayload]
    public var workouts: [DailyWorkoutSummaryPayload]

    public init(
        deviceId: String,
        day: String,
        formulaVersion: String,
        tzOffsetMin: Int? = nil,
        provisional: Bool = false,
        calibrating: Bool = false,
        confidence: String? = nil,
        baselineStale: Bool = false,
        wornPct: Double? = nil,
        recovery: Double? = nil,
        recoveryBand: String? = nil,
        restingHr: Double? = nil,
        avgHrv: Double? = nil,
        lnRmssd: Double? = nil,
        sleepTargetMin: Int? = nil,
        sleepPerformancePct: Double? = nil,
        totalSleepMin: Double? = nil,
        sptMin: Double? = nil,
        wasoMin: Double? = nil,
        efficiency: Double? = nil,
        deepMin: Double? = nil,
        remMin: Double? = nil,
        lightMin: Double? = nil,
        disturbances: Int? = nil,
        sleepConsistency: Double? = nil,
        sri: Double? = nil,
        socialJetlagMin: Double? = nil,
        strain: Double? = nil,
        trimp: Double? = nil,
        hybridLoad: Double? = nil,
        srpeLoadAu: Double? = nil,
        rrCoveragePct: Double? = nil,
        sleepCoveragePct: Double? = nil,
        respRateBpm: Double? = nil,
        skinTempDevZ: Double? = nil,
        caloriesKcal: Double? = nil,
        spo2Pct: Double? = nil,
        hybridSteps: Int? = nil,
        sleepStart: String? = nil,
        sleepEnd: String? = nil,
        metadata: [String: JSONValue] = [:],
        sleepSessions: [DailySleepSessionPayload] = [],
        workouts: [DailyWorkoutSummaryPayload] = []
    ) {
        self.deviceId = deviceId
        self.day = day
        self.formulaVersion = formulaVersion
        self.tzOffsetMin = tzOffsetMin
        self.provisional = provisional
        self.calibrating = calibrating
        self.confidence = confidence
        self.baselineStale = baselineStale
        self.wornPct = wornPct
        self.recovery = recovery
        self.recoveryBand = recoveryBand
        self.restingHr = restingHr
        self.avgHrv = avgHrv
        self.lnRmssd = lnRmssd
        self.sleepTargetMin = sleepTargetMin
        self.sleepPerformancePct = sleepPerformancePct
        self.totalSleepMin = totalSleepMin
        self.sptMin = sptMin
        self.wasoMin = wasoMin
        self.efficiency = efficiency
        self.deepMin = deepMin
        self.remMin = remMin
        self.lightMin = lightMin
        self.disturbances = disturbances
        self.sleepConsistency = sleepConsistency
        self.sri = sri
        self.socialJetlagMin = socialJetlagMin
        self.strain = strain
        self.trimp = trimp
        self.hybridLoad = hybridLoad
        self.srpeLoadAu = srpeLoadAu
        self.rrCoveragePct = rrCoveragePct
        self.sleepCoveragePct = sleepCoveragePct
        self.respRateBpm = respRateBpm
        self.skinTempDevZ = skinTempDevZ
        self.caloriesKcal = caloriesKcal
        self.spo2Pct = spo2Pct
        self.hybridSteps = hybridSteps
        self.sleepStart = sleepStart
        self.sleepEnd = sleepEnd
        self.metadata = metadata
        self.sleepSessions = sleepSessions
        self.workouts = workouts
    }

    enum CodingKeys: String, CodingKey {
        case deviceId = "device_id"
        case day
        case formulaVersion = "formula_version"
        case tzOffsetMin = "tz_offset_min"
        case provisional
        case calibrating
        case confidence
        case baselineStale = "baseline_stale"
        case wornPct = "worn_pct"
        case recovery
        case recoveryBand = "recovery_band"
        case restingHr = "resting_hr"
        case avgHrv = "avg_hrv"
        case lnRmssd = "ln_rmssd"
        case sleepTargetMin = "sleep_target_min"
        case sleepPerformancePct = "sleep_performance_pct"
        case totalSleepMin = "total_sleep_min"
        case sptMin = "spt_min"
        case wasoMin = "waso_min"
        case efficiency
        case deepMin = "deep_min"
        case remMin = "rem_min"
        case lightMin = "light_min"
        case disturbances
        case sleepConsistency = "sleep_consistency"
        case sri
        case socialJetlagMin = "social_jetlag_min"
        case strain
        case trimp
        case hybridLoad = "hybrid_load"
        case srpeLoadAu = "srpe_load_au"
        case rrCoveragePct = "rr_coverage_pct"
        case sleepCoveragePct = "sleep_coverage_pct"
        case respRateBpm = "resp_rate_bpm"
        case skinTempDevZ = "skin_temp_dev_z"
        case caloriesKcal = "calories_kcal"
        case spo2Pct = "spo2_pct"
        case hybridSteps = "hybrid_steps"
        case sleepStart = "sleep_start"
        case sleepEnd = "sleep_end"
        case metadata
        case sleepSessions = "sleep_sessions"
        case workouts
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        deviceId = try c.decode(String.self, forKey: .deviceId)
        day = try c.decode(String.self, forKey: .day)
        formulaVersion = try c.decode(String.self, forKey: .formulaVersion)
        tzOffsetMin = try c.decodeIfPresent(Int.self, forKey: .tzOffsetMin)
        provisional = try c.decodeIfPresent(Bool.self, forKey: .provisional) ?? false
        calibrating = try c.decodeIfPresent(Bool.self, forKey: .calibrating) ?? false
        confidence = try c.decodeIfPresent(String.self, forKey: .confidence)
        baselineStale = try c.decodeIfPresent(Bool.self, forKey: .baselineStale) ?? false
        wornPct = try c.decodeIfPresent(Double.self, forKey: .wornPct)
        recovery = try c.decodeIfPresent(Double.self, forKey: .recovery)
        recoveryBand = try c.decodeIfPresent(String.self, forKey: .recoveryBand)
        restingHr = try c.decodeIfPresent(Double.self, forKey: .restingHr)
        avgHrv = try c.decodeIfPresent(Double.self, forKey: .avgHrv)
        lnRmssd = try c.decodeIfPresent(Double.self, forKey: .lnRmssd)
        sleepTargetMin = try c.decodeIfPresent(Int.self, forKey: .sleepTargetMin)
        sleepPerformancePct = try c.decodeIfPresent(Double.self, forKey: .sleepPerformancePct)
        totalSleepMin = try c.decodeIfPresent(Double.self, forKey: .totalSleepMin)
        sptMin = try c.decodeIfPresent(Double.self, forKey: .sptMin)
        wasoMin = try c.decodeIfPresent(Double.self, forKey: .wasoMin)
        efficiency = try c.decodeIfPresent(Double.self, forKey: .efficiency)
        deepMin = try c.decodeIfPresent(Double.self, forKey: .deepMin)
        remMin = try c.decodeIfPresent(Double.self, forKey: .remMin)
        lightMin = try c.decodeIfPresent(Double.self, forKey: .lightMin)
        disturbances = try c.decodeIfPresent(Int.self, forKey: .disturbances)
        sleepConsistency = try c.decodeIfPresent(Double.self, forKey: .sleepConsistency)
        sri = try c.decodeIfPresent(Double.self, forKey: .sri)
        socialJetlagMin = try c.decodeIfPresent(Double.self, forKey: .socialJetlagMin)
        strain = try c.decodeIfPresent(Double.self, forKey: .strain)
        trimp = try c.decodeIfPresent(Double.self, forKey: .trimp)
        hybridLoad = try c.decodeIfPresent(Double.self, forKey: .hybridLoad)
        srpeLoadAu = try c.decodeIfPresent(Double.self, forKey: .srpeLoadAu)
        rrCoveragePct = try c.decodeIfPresent(Double.self, forKey: .rrCoveragePct)
        sleepCoveragePct = try c.decodeIfPresent(Double.self, forKey: .sleepCoveragePct)
        respRateBpm = try c.decodeIfPresent(Double.self, forKey: .respRateBpm)
        skinTempDevZ = try c.decodeIfPresent(Double.self, forKey: .skinTempDevZ)
        caloriesKcal = try c.decodeIfPresent(Double.self, forKey: .caloriesKcal)
        spo2Pct = try c.decodeIfPresent(Double.self, forKey: .spo2Pct)
        hybridSteps = try c.decodeIfPresent(Int.self, forKey: .hybridSteps)
        sleepStart = try c.decodeIfPresent(String.self, forKey: .sleepStart)
        sleepEnd = try c.decodeIfPresent(String.self, forKey: .sleepEnd)
        metadata = try c.decodeIfPresent([String: JSONValue].self, forKey: .metadata) ?? [:]
        sleepSessions = try c.decodeIfPresent([DailySleepSessionPayload].self, forKey: .sleepSessions) ?? []
        workouts = try c.decodeIfPresent([DailyWorkoutSummaryPayload].self, forKey: .workouts) ?? []
    }
}

/// Cached server-computed daily metrics for offline display on iPhone.
public struct CachedDailyMetricRecord: Codable, FetchableRecord, PersistableRecord, Equatable, Sendable {
    public static let databaseTableName = "cached_daily_metrics"

    public let deviceId: String
    public let day: String // YYYY-MM-DD
    public var formulaVersion: String
    public var payloadJSON: String
    public var updatedAt: TimeInterval
    public var recovery: Double?
    public var recoveryBand: String?
    public var calibrating: Bool
    public var provisional: Bool
    public var confidence: String?
    public var sleepPerformancePct: Double?
    public var totalSleepMin: Double?
    public var sleepTargetMin: Int?
    public var restingHr: Double?
    public var avgHrv: Double?
    public var strain: Double?
    public var hybridLoad: Double?
    public var wornPct: Double?

    public init(
        deviceId: String,
        day: String,
        formulaVersion: String,
        payloadJSON: String,
        updatedAt: TimeInterval = Date().timeIntervalSince1970,
        recovery: Double? = nil,
        recoveryBand: String? = nil,
        calibrating: Bool = false,
        provisional: Bool = false,
        confidence: String? = nil,
        sleepPerformancePct: Double? = nil,
        totalSleepMin: Double? = nil,
        sleepTargetMin: Int? = nil,
        restingHr: Double? = nil,
        avgHrv: Double? = nil,
        strain: Double? = nil,
        hybridLoad: Double? = nil,
        wornPct: Double? = nil
    ) {
        self.deviceId = deviceId
        self.day = day
        self.formulaVersion = formulaVersion
        self.payloadJSON = payloadJSON
        self.updatedAt = updatedAt
        self.recovery = recovery
        self.recoveryBand = recoveryBand
        self.calibrating = calibrating
        self.provisional = provisional
        self.confidence = confidence
        self.sleepPerformancePct = sleepPerformancePct
        self.totalSleepMin = totalSleepMin
        self.sleepTargetMin = sleepTargetMin
        self.restingHr = restingHr
        self.avgHrv = avgHrv
        self.strain = strain
        self.hybridLoad = hybridLoad
        self.wornPct = wornPct
    }

    public init(from payload: DailyMetricPayload, updatedAt: TimeInterval = Date().timeIntervalSince1970) throws {
        let data = try JSONEncoder().encode(payload)
        let json = String(decoding: data, as: UTF8.self)
        self.init(
            deviceId: payload.deviceId,
            day: payload.day,
            formulaVersion: payload.formulaVersion,
            payloadJSON: json,
            updatedAt: updatedAt,
            recovery: payload.recovery,
            recoveryBand: payload.recoveryBand,
            calibrating: payload.calibrating,
            provisional: payload.provisional,
            confidence: payload.confidence,
            sleepPerformancePct: payload.sleepPerformancePct,
            totalSleepMin: payload.totalSleepMin,
            sleepTargetMin: payload.sleepTargetMin,
            restingHr: payload.restingHr,
            avgHrv: payload.avgHrv,
            strain: payload.strain,
            hybridLoad: payload.hybridLoad,
            wornPct: payload.wornPct
        )
    }

    public func decodedPayload() -> DailyMetricPayload? {
        guard let data = payloadJSON.data(using: .utf8) else { return nil }
        return try? JSONDecoder().decode(DailyMetricPayload.self, from: data)
    }
}

/// Offline outbox record for iPhone CoreMotion pedometer buckets waiting to sync to `/v1/ingest/pedometer`.
public struct PedometerOutboxRecord: Codable, FetchableRecord, PersistableRecord, Equatable, Sendable {
    public static let databaseTableName = "pedometer_outbox"

    public let deviceId: String
    public let startTs: Int64
    public let endTs: Int64
    public var steps: Int
    public var distanceM: Double?
    public let source: String
    public let createdAt: TimeInterval
    public var syncedAt: TimeInterval?
    public var failedAt: TimeInterval?
    public var lastError: String?

    public init(
        deviceId: String,
        startTs: Int64,
        endTs: Int64,
        steps: Int,
        distanceM: Double? = nil,
        source: String = "iphone_coremotion",
        createdAt: TimeInterval = Date().timeIntervalSince1970,
        syncedAt: TimeInterval? = nil,
        failedAt: TimeInterval? = nil,
        lastError: String? = nil
    ) {
        self.deviceId = deviceId
        self.startTs = startTs
        self.endTs = endTs
        self.steps = steps
        self.distanceM = distanceM
        self.source = source
        self.createdAt = createdAt
        self.syncedAt = syncedAt
        self.failedAt = failedAt
        self.lastError = lastError
    }
}

/// Per-batch outcome returned by `POST /v1/ingest/raw-bulk`.
public struct RawBulkBatchOutcome: Equatable, Sendable {
    public let batchId: String
    public let status: String
    public let error: String?

    public init(batchId: String, status: String, error: String? = nil) {
        self.batchId = batchId
        self.status = status
        self.error = error
    }
}

/// Granular classification of a `raw-bulk` response separating synced batches (`ok`/`duplicate`)
/// from transient retryable failures (`transient_error`) and quarantined poison-pill batches (`error`).
public struct RawBulkClassification: Equatable, Sendable {
    public struct Failure: Equatable, Sendable {
        public let batchId: String
        public let error: String

        public init(batchId: String, error: String) {
            self.batchId = batchId
            self.error = error
        }
    }

    public let syncedBatchIds: [String]
    public let transientBatchIds: [String]
    public let failedBatches: [Failure]

    public init(
        syncedBatchIds: [String],
        transientBatchIds: [String] = [],
        failedBatches: [Failure]
    ) {
        self.syncedBatchIds = syncedBatchIds
        self.transientBatchIds = transientBatchIds
        self.failedBatches = failedBatches
    }
}

public enum RawBulkResultClassifier {
    public static func classify(_ outcomes: [RawBulkBatchOutcome]) -> RawBulkClassification {
        var synced: [String] = []
        var transient: [String] = []
        var failed: [RawBulkClassification.Failure] = []
        synced.reserveCapacity(outcomes.count)

        for item in outcomes {
            switch item.status.lowercased() {
            case "ok", "duplicate":
                synced.append(item.batchId)
            case "transient_error":
                // Keep in pending outbox for automatic retry; NEVER quarantine.
                transient.append(item.batchId)
            default:
                failed.append(
                    RawBulkClassification.Failure(
                        batchId: item.batchId,
                        error: item.error ?? "Bulk ingest rejected batch"
                    )
                )
            }
        }
        return RawBulkClassification(
            syncedBatchIds: synced,
            transientBatchIds: transient,
            failedBatches: failed
        )
    }
}

// MARK: - Profile & Sleep Detail Offline Cache (Slice B2.5)

/// Cached user profile snapshot from `/v1/profile` for offline HRmax and sleep target access.
public struct CachedProfileRecord: Codable, FetchableRecord, PersistableRecord, Equatable, Sendable {
    public static let databaseTableName = "cached_profile"
    public static let defaultHrMax: Double = 190.0

    public let deviceId: String
    public var hrmaxUsed: Double?
    public var hrmaxOverride: Double?
    public var sleepTargetMin: Int?
    public var updatedAt: TimeInterval

    public init(
        deviceId: String,
        hrmaxUsed: Double? = nil,
        hrmaxOverride: Double? = nil,
        sleepTargetMin: Int? = nil,
        updatedAt: TimeInterval = Date().timeIntervalSince1970
    ) {
        self.deviceId = deviceId
        self.hrmaxUsed = hrmaxUsed
        self.hrmaxOverride = hrmaxOverride
        self.sleepTargetMin = sleepTargetMin
        self.updatedAt = updatedAt
    }

    /// Authoritative effective HRmax: prefers explicit `hrmaxOverride`, then `hrmaxUsed`, else 190 bpm.
    public var effectiveHrMax: Double {
        if let override = hrmaxOverride, override >= 120 && override <= 230 {
            return override
        }
        if let used = hrmaxUsed, used >= 120 && used <= 230 {
            return used
        }
        return Self.defaultHrMax
    }
}

/// 30-second sleep stage epoch aligned with backend `SleepStageEpochResponse`.
public struct SleepStageEpochPayload: Codable, Equatable, Sendable {
    public let ts: Int64
    public let stage: String

    public init(ts: Int64, stage: String) {
        self.ts = ts
        self.stage = stage
    }
}

/// 1-minute nocturnal HR summary point aligned with backend `SleepHrPointResponse`.
public struct SleepHrPointPayload: Codable, Equatable, Sendable {
    public let ts: String
    public let avgBpm: Double
    public let minBpm: Double
    public let maxBpm: Double

    public init(ts: String, avgBpm: Double, minBpm: Double, maxBpm: Double) {
        self.ts = ts
        self.avgBpm = avgBpm
        self.minBpm = minBpm
        self.maxBpm = maxBpm
    }

    enum CodingKeys: String, CodingKey {
        case ts
        case avgBpm = "avg_bpm"
        case minBpm = "min_bpm"
        case maxBpm = "max_bpm"
    }
}

/// Server-computed sleep detail payload aligned 1:1 with `GET /v1/sleep/detail` (`SleepDetailResponse`).
public struct SleepDetailPayload: Codable, Equatable, Sendable {
    public let deviceId: String
    public let formulaVersion: String
    public let startTs: String
    public let endTs: String
    public let biometricDay: String?
    public let isNap: Bool
    public let sptMin: Double?
    public let tstMin: Double?
    public let wasoMin: Double?
    public let efficiency: Double?
    public let deepMin: Double?
    public let remMin: Double?
    public let lightMin: Double?
    public let unknownMin: Double?
    public let disturbances: Int?
    public let coveragePct: Double?
    public let rrCoveragePct: Double?
    public let restingHr: Double?
    public let avgHrv: Double?
    public let stages: [SleepStageEpochPayload]
    public let hrSeries1m: [SleepHrPointPayload]
    public let naps: [DailySleepSessionPayload]

    public init(
        deviceId: String,
        formulaVersion: String,
        startTs: String,
        endTs: String,
        biometricDay: String? = nil,
        isNap: Bool = false,
        sptMin: Double? = nil,
        tstMin: Double? = nil,
        wasoMin: Double? = nil,
        efficiency: Double? = nil,
        deepMin: Double? = nil,
        remMin: Double? = nil,
        lightMin: Double? = nil,
        unknownMin: Double? = nil,
        disturbances: Int? = nil,
        coveragePct: Double? = nil,
        rrCoveragePct: Double? = nil,
        restingHr: Double? = nil,
        avgHrv: Double? = nil,
        stages: [SleepStageEpochPayload] = [],
        hrSeries1m: [SleepHrPointPayload] = [],
        naps: [DailySleepSessionPayload] = []
    ) {
        self.deviceId = deviceId
        self.formulaVersion = formulaVersion
        self.startTs = startTs
        self.endTs = endTs
        self.biometricDay = biometricDay
        self.isNap = isNap
        self.sptMin = sptMin
        self.tstMin = tstMin
        self.wasoMin = wasoMin
        self.efficiency = efficiency
        self.deepMin = deepMin
        self.remMin = remMin
        self.lightMin = lightMin
        self.unknownMin = unknownMin
        self.disturbances = disturbances
        self.coveragePct = coveragePct
        self.rrCoveragePct = rrCoveragePct
        self.restingHr = restingHr
        self.avgHrv = avgHrv
        self.stages = stages
        self.hrSeries1m = hrSeries1m
        self.naps = naps
    }

    enum CodingKeys: String, CodingKey {
        case deviceId = "device_id"
        case formulaVersion = "formula_version"
        case startTs = "start_ts"
        case endTs = "end_ts"
        case biometricDay = "biometric_day"
        case isNap = "is_nap"
        case sptMin = "spt_min"
        case tstMin = "tst_min"
        case wasoMin = "waso_min"
        case efficiency
        case deepMin = "deep_min"
        case remMin = "rem_min"
        case lightMin = "light_min"
        case unknownMin = "unknown_min"
        case disturbances
        case coveragePct = "coverage_pct"
        case rrCoveragePct = "rr_coverage_pct"
        case restingHr = "resting_hr"
        case avgHrv = "avg_hrv"
        case stages
        case hrSeries1m = "hr_series_1m"
        case naps
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        deviceId = try c.decode(String.self, forKey: .deviceId)
        formulaVersion = try c.decode(String.self, forKey: .formulaVersion)
        startTs = try c.decode(String.self, forKey: .startTs)
        endTs = try c.decode(String.self, forKey: .endTs)
        biometricDay = try c.decodeIfPresent(String.self, forKey: .biometricDay)
        isNap = try c.decodeIfPresent(Bool.self, forKey: .isNap) ?? false
        sptMin = try c.decodeIfPresent(Double.self, forKey: .sptMin)
        tstMin = try c.decodeIfPresent(Double.self, forKey: .tstMin)
        wasoMin = try c.decodeIfPresent(Double.self, forKey: .wasoMin)
        efficiency = try c.decodeIfPresent(Double.self, forKey: .efficiency)
        deepMin = try c.decodeIfPresent(Double.self, forKey: .deepMin)
        remMin = try c.decodeIfPresent(Double.self, forKey: .remMin)
        lightMin = try c.decodeIfPresent(Double.self, forKey: .lightMin)
        unknownMin = try c.decodeIfPresent(Double.self, forKey: .unknownMin)
        disturbances = try c.decodeIfPresent(Int.self, forKey: .disturbances)
        coveragePct = try c.decodeIfPresent(Double.self, forKey: .coveragePct)
        rrCoveragePct = try c.decodeIfPresent(Double.self, forKey: .rrCoveragePct)
        restingHr = try c.decodeIfPresent(Double.self, forKey: .restingHr)
        avgHrv = try c.decodeIfPresent(Double.self, forKey: .avgHrv)
        stages = try c.decodeIfPresent([SleepStageEpochPayload].self, forKey: .stages) ?? []
        hrSeries1m = try c.decodeIfPresent([SleepHrPointPayload].self, forKey: .hrSeries1m) ?? []
        naps = try c.decodeIfPresent([DailySleepSessionPayload].self, forKey: .naps) ?? []
    }
}

/// Cached 30-second sleep detail JSON for offline Sleep Detail viewing.
public struct CachedSleepDetailRecord: Codable, FetchableRecord, PersistableRecord, Equatable, Sendable {
    public static let databaseTableName = "cached_sleep_details"

    public let deviceId: String
    public let day: String // YYYY-MM-DD
    public var payloadJson: String
    public var updatedAt: TimeInterval

    public init(
        deviceId: String,
        day: String,
        payloadJson: String,
        updatedAt: TimeInterval = Date().timeIntervalSince1970
    ) {
        self.deviceId = deviceId
        self.day = day
        self.payloadJson = payloadJson
        self.updatedAt = updatedAt
    }

    public init(
        deviceId: String,
        day: String,
        payload: SleepDetailPayload,
        updatedAt: TimeInterval = Date().timeIntervalSince1970
    ) throws {
        let data = try JSONEncoder().encode(payload)
        let json = String(decoding: data, as: UTF8.self)
        self.init(deviceId: deviceId, day: day, payloadJson: json, updatedAt: updatedAt)
    }

    public func decodedPayload() -> SleepDetailPayload? {
        guard let data = payloadJson.data(using: .utf8) else { return nil }
        return try? JSONDecoder().decode(SleepDetailPayload.self, from: data)
    }
}

/// Persistent tombstone record preventing remote `/v1/workouts` read-sync from resurrecting locally deleted workouts.
public struct DeletedWorkoutTombstoneRecord: Codable, FetchableRecord, PersistableRecord, Equatable, Sendable {
    public static let databaseTableName = "deleted_workouts"

    public let workoutId: String
    public let deletedAt: TimeInterval

    public init(workoutId: String, deletedAt: TimeInterval = Date().timeIntervalSince1970) {
        self.workoutId = workoutId
        self.deletedAt = deletedAt
    }
}

// MARK: - Pedometer 15-Min Bucket Planner (Slice B2.5)

/// Pure, deterministic planner for 15-minute (`900 s`) aligned CoreMotion pedometer buckets.
/// Enforces:
/// - Initial lookback from yesterday's local midnight (capped at 48h to avoid `motiond` throttling).
/// - Closed buckets (`endTs <= now`) are emitted including `steps == 0`.
/// - The currently open bucket (`startTs <= now < endTs`) is emitted ONLY if `steps > 0`.
public enum PedometerWindowPlanner {
    public static let bucketDurationSeconds: Int64 = 900
    public static let maxLookbackSeconds: Int64 = 48 * 3600

    public struct Window: Equatable, Sendable {
        public let startTs: Int64
        public let endTs: Int64
        public let isClosed: Bool

        public init(startTs: Int64, endTs: Int64, isClosed: Bool) {
            self.startTs = startTs
            self.endTs = endTs
            self.isClosed = isClosed
        }
    }

    /// Computes consecutive 15-minute aligned windows to query from CoreMotion.
    /// - Parameters:
    ///   - lastBucketStartTs: The `startTs` of the most recent bucket already stored (if any).
    ///   - now: Current wall clock timestamp.
    ///   - calendar: Calendar used to determine yesterday's local midnight on initial lookback.
    public static func planWindows(
        lastBucketStartTs: Int64?,
        now: Date,
        calendar: Calendar = .current
    ) -> [Window] {
        let nowTs = Int64(floor(now.timeIntervalSince1970))
        guard nowTs > 0 else { return [] }

        let bucket = bucketDurationSeconds
        let currentBucketStart = (nowTs / bucket) * bucket
        let minAllowedRaw = nowTs - maxLookbackSeconds
        var minAllowedAligned = (minAllowedRaw / bucket) * bucket
        if minAllowedAligned < minAllowedRaw {
            minAllowedAligned += bucket
        }

        let startTs: Int64
        if let last = lastBucketStartTs {
            // Re-read the last bucket so any previously open bucket gets finalized when closed
            let alignedLast = (last / bucket) * bucket
            startTs = max(alignedLast, minAllowedAligned)
        } else {
            let todayStart = calendar.startOfDay(for: now)
            let yesterdayStart = calendar.date(byAdding: .day, value: -1, to: todayStart) ?? todayStart
            let yesterdayTs = Int64(floor(yesterdayStart.timeIntervalSince1970))
            let alignedYesterday = (yesterdayTs / bucket) * bucket
            startTs = max(alignedYesterday, minAllowedAligned)
        }

        guard startTs <= currentBucketStart else { return [] }

        var windows: [Window] = []
        var cursor = startTs
        while cursor <= currentBucketStart {
            let end = cursor + bucket
            let isClosed = end <= nowTs
            windows.append(Window(startTs: cursor, endTs: end, isClosed: isClosed))
            cursor = end
        }
        return windows
    }

    /// Returns `true` iff a bucket with `steps` should be emitted into `pedometer_outbox`.
    /// Closed buckets emit including `steps == 0`; open buckets emit strictly when `steps > 0`.
    public static func shouldEmit(window: Window, steps: Int) -> Bool {
        if window.isClosed {
            return steps >= 0
        }
        return steps > 0
    }

    /// Builds a `PedometerOutboxRecord` if the closed-0 vs open->0 rule permits emission; otherwise `nil`.
    public static func makeRecordIfEmittable(
        deviceId: String,
        window: Window,
        steps: Int,
        distanceM: Double?,
        source: String = "iphone_coremotion",
        createdAt: TimeInterval = Date().timeIntervalSince1970
    ) -> PedometerOutboxRecord? {
        guard shouldEmit(window: window, steps: steps) else { return nil }
        return PedometerOutboxRecord(
            deviceId: deviceId,
            startTs: window.startTs,
            endTs: window.endTs,
            steps: steps,
            distanceM: distanceM,
            source: source,
            createdAt: createdAt
        )
    }
}

// MARK: - Multi-Window Backfill Policy & Background Outbox Pagination

/// Per-window telemetry captured between `SEND_HISTORICAL_DATA (cmd 22)` and `HISTORY_COMPLETE (meta 3)`.
public struct BackfillWindowStats: Equatable, Sendable {
    public var completedCleanly: Bool
    public var histFrameCount: Int
    public var minSampleTs: UInt32?
    public var maxSampleTs: UInt32?
    public var chunksCommitted: Int

    public init(
        completedCleanly: Bool = false,
        histFrameCount: Int = 0,
        minSampleTs: UInt32? = nil,
        maxSampleTs: UInt32? = nil,
        chunksCommitted: Int = 0
    ) {
        self.completedCleanly = completedCleanly
        self.histFrameCount = histFrameCount
        self.minSampleTs = minSampleTs
        self.maxSampleTs = maxSampleTs
        self.chunksCommitted = chunksCommitted
    }
}

/// Deterministic predicate governing multi-window `cmd 22` historical catch-up loops.
/// Prevents infinite loops over off-wrist / shower gaps while allowing fast multi-hour catch-up.
public enum BackfillWindowLoopPolicy {
    /// Minimum plausible Unix epoch for WHOOP 4.0 historical samples (~Nov 2023).
    public static let minPlausibleSampleEpoch: UInt32 = 1_700_000_000
    /// Maximum tolerated forward clock skew (`now + 300s`).
    public static let maxFutureSkewSeconds: TimeInterval = 300.0
    /// Stop launching new `cmd 22` windows once caught up within 90s of wall clock `now`.
    public static let defaultLagThresholdSeconds: TimeInterval = 90.0
    /// Hard safety cap (~18–20h of ~32-min strap windows).
    public static let defaultMaxWindows: Int = 36

    public static func isPlausibleSampleTimestamp(_ ts: UInt32, now: TimeInterval) -> Bool {
        ts > minPlausibleSampleEpoch && Double(ts) <= now + maxFutureSkewSeconds
    }

    /// Returns `true` iff ALL 5 invariants hold to immediately start another `cmd 22` window:
    /// 1. Current window closed cleanly via `HISTORY_COMPLETE (meta 3)` (not timeout/abort/disconnect);
    /// 2. `histFrameCount > 0` (at least one valid `HISTORICAL_DATA` type-47 frame committed);
    /// 3. `maxSampleTs` is plausible AND strictly greater than `previousWindowMaxSampleTs`;
    /// 4. Remaining lag `now - Double(maxSampleTs) > lagThresholdSeconds` (`90s`);
    /// 5. `completedWindows < maxWindows` (`windowIndex < maxBackfillWindows`).
    public static func shouldContinueNextWindow(
        windowStats: BackfillWindowStats,
        previousWindowMaxSampleTs: UInt32?,
        completedWindows: Int,
        maxWindows: Int = defaultMaxWindows,
        now: TimeInterval,
        lagThresholdSeconds: TimeInterval = defaultLagThresholdSeconds
    ) -> Bool {
        guard completedWindows < maxWindows else { return false }
        guard windowStats.completedCleanly else { return false }
        guard windowStats.histFrameCount > 0 else { return false }
        guard let maxTs = windowStats.maxSampleTs,
              isPlausibleSampleTimestamp(maxTs, now: now) else {
            return false
        }
        if let prevMax = previousWindowMaxSampleTs, maxTs <= prevMax {
            return false
        }
        let lagSeconds = now - Double(maxTs)
        return lagSeconds > lagThresholdSeconds
    }
}

/// Pure store-backed pagination helper driving multi-page background `raw-bulk` uploads
/// (`30` batches/page, capped at `maxPages = 50`, halting immediately on first HTTP/network error).
public enum BackgroundOutboxPager {
    public static let defaultChunkSize: Int = 30
    public static let defaultMaxPages: Int = 50

    public struct PageCompletionDecision: Equatable, Sendable {
        public let succeeded: Bool
        public let syncedCount: Int
        public let failedCount: Int
        public let remainingPendingCount: Int
        public let shouldEnqueueNextPage: Bool
        public let nextPageIndex: Int

        public init(
            succeeded: Bool,
            syncedCount: Int,
            failedCount: Int,
            remainingPendingCount: Int,
            shouldEnqueueNextPage: Bool,
            nextPageIndex: Int
        ) {
            self.succeeded = succeeded
            self.syncedCount = syncedCount
            self.failedCount = failedCount
            self.remainingPendingCount = remainingPendingCount
            self.shouldEnqueueNextPage = shouldEnqueueNextPage
            self.nextPageIndex = nextPageIndex
        }
    }

    /// Applies a single background `raw-bulk` upload task completion to `WhoopStore` and determines
    /// whether the next 30-batch page should be chained immediately.
    public static func applyPageOutcome(
        store: WhoopStore,
        httpStatusCode: Int?,
        hasTransportError: Bool,
        outcomes: [RawBulkBatchOutcome]?,
        currentPage: Int,
        maxPages: Int = defaultMaxPages,
        isForegroundSyncActive: Bool = false,
        now: Date = Date()
    ) -> PageCompletionDecision {
        guard !hasTransportError,
              let code = httpStatusCode,
              (200...299).contains(code),
              let outcomes else {
            let remaining = (try? store.pendingRawBatchCount()) ?? 0
            return PageCompletionDecision(
                succeeded: false,
                syncedCount: 0,
                failedCount: 0,
                remainingPendingCount: remaining,
                shouldEnqueueNextPage: false,
                nextPageIndex: currentPage + 1
            )
        }

        let classified = RawBulkResultClassifier.classify(outcomes)
        if !classified.syncedBatchIds.isEmpty {
            try? store.markRawBatchesSynced(batchIds: classified.syncedBatchIds, at: now)
        }
        if !classified.failedBatches.isEmpty {
            try? store.markRawBatchesFailed(classified.failedBatches, at: now.timeIntervalSince1970)
        }

        let madeProgress = !classified.syncedBatchIds.isEmpty || !classified.failedBatches.isEmpty
        let remaining = (try? store.pendingRawBatchCount()) ?? 0
        let shouldChain = madeProgress
            && remaining > 0
            && currentPage < maxPages
            && !isForegroundSyncActive

        return PageCompletionDecision(
            succeeded: true,
            syncedCount: classified.syncedBatchIds.count,
            failedCount: classified.failedBatches.count,
            remainingPendingCount: remaining,
            shouldEnqueueNextPage: shouldChain,
            nextPageIndex: currentPage + 1
        )
    }
}
