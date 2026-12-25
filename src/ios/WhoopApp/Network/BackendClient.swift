import Foundation
import WhoopStore

// MARK: - Backend Contracts (aligned 1:1 with src/backend/app/models.py)

struct HealthResponse: Decodable, Sendable {
    let status: String
    let db: Bool
}

struct BackendStatusResponse: Decodable, Sendable {
    let status: String
    let rawBatches: Int
    let manualWorkouts: Int
    let appliedMigrations: [String]

    enum CodingKeys: String, CodingKey {
        case status
        case rawBatches = "raw_batches"
        case manualWorkouts = "manual_workouts"
        case appliedMigrations = "applied_migrations"
    }
}

struct RawBatchIngestPayload: Encodable, Sendable {
    let batchId: String
    let deviceId: String
    let deviceClockRef: Int64
    let wallClockRef: String
    let framesB64: [String]
    let firmwareVersion: String?
    let mac: String?
    let deviceName: String?
    let tzOffsetMin: Int?

    enum CodingKeys: String, CodingKey {
        case batchId = "batch_id"
        case deviceId = "device_id"
        case deviceClockRef = "device_clock_ref"
        case wallClockRef = "wall_clock_ref"
        case framesB64 = "frames_b64"
        case firmwareVersion = "firmware_version"
        case mac
        case deviceName = "device_name"
        case tzOffsetMin = "tz_offset_min"
    }
}

struct RawBatchIngestResponse: Decodable, Sendable {
    let batchId: String
    let duplicate: Bool
    let packetCount: Int
    let sha256: String
    let byteSize: Int
    let filePath: String

    enum CodingKeys: String, CodingKey {
        case batchId = "batch_id"
        case duplicate
        case packetCount = "packet_count"
        case sha256
        case byteSize = "byte_size"
        case filePath = "file_path"
    }
}

struct RawBulkIngestRequest: Encodable, Sendable {
    let batches: [RawBatchIngestPayload]
}

struct RawBulkBatchResult: Decodable, Equatable, Sendable {
    let batchId: String
    let status: String // "ok" | "duplicate" | "error"
    let framesReceived: Int
    let streamsWritten: Int
    let error: String?

    enum CodingKeys: String, CodingKey {
        case batchId = "batch_id"
        case status
        case framesReceived = "frames_received"
        case streamsWritten = "streams_written"
        case error
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        batchId = try c.decode(String.self, forKey: .batchId)
        status = try c.decode(String.self, forKey: .status)
        framesReceived = try c.decodeIfPresent(Int.self, forKey: .framesReceived) ?? 0
        streamsWritten = try c.decodeIfPresent(Int.self, forKey: .streamsWritten) ?? 0
        error = try c.decodeIfPresent(String.self, forKey: .error)
    }
}

struct RawBulkIngestResponse: Decodable, Equatable, Sendable {
    let status: String
    let accepted: Int
    let duplicates: Int
    let errors: Int
    let results: [RawBulkBatchResult]
}

struct ManualWorkoutPayload: Encodable, Sendable {
    let workoutId: String
    let deviceId: String
    let category: String
    let startTs: String
    let endTs: String
    let srpe: Int?
    let tags: [String]
    let notes: String?
    let hrmaxUsed: Double?
    let tzOffsetMin: Int?
    let recoveryProtocol: String
    let activeDurationS: Int?

    enum CodingKeys: String, CodingKey {
        case workoutId = "workout_id"
        case deviceId = "device_id"
        case category
        case startTs = "start_ts"
        case endTs = "end_ts"
        case srpe
        case tags
        case notes
        case hrmaxUsed = "hrmax_used"
        case tzOffsetMin = "tz_offset_min"
        case recoveryProtocol = "recovery_protocol"
        case activeDurationS = "active_duration_s"
    }
}

struct ManualWorkoutResponse: Decodable, Sendable {
    let workoutId: String
    let status: String

    enum CodingKeys: String, CodingKey {
        case workoutId = "workout_id"
        case status
    }
}

struct DeleteWorkoutResponse: Decodable, Sendable {
    let workoutId: String
    let deleted: Bool
    let recomputedDay: String?

    enum CodingKeys: String, CodingKey {
        case workoutId = "workout_id"
        case deleted
        case recomputedDay = "recomputed_day"
    }
}

// MARK: - Diagnostics Ingest Contracts

/// Minimal type-erased JSON value used to pass a decoded `stateJson` object through to
/// `POST /v1/ingest/diagnostics` where the backend expects `state_json: dict[str, Any] | None`.
enum JSONArbitraryValue: Codable, Equatable, Sendable {
    case object([String: JSONArbitraryValue])
    case array([JSONArbitraryValue])
    case string(String)
    case number(Double)
    case bool(Bool)
    case null

    init?(jsonString: String) {
        guard let data = jsonString.data(using: .utf8),
              let decoded = try? JSONDecoder().decode(JSONArbitraryValue.self, from: data) else {
            return nil
        }
        self = decoded
    }

    init(from decoder: Decoder) throws {
        let container = try decoder.singleValueContainer()
        if container.decodeNil() {
            self = .null
        } else if let boolValue = try? container.decode(Bool.self) {
            self = .bool(boolValue)
        } else if let numberValue = try? container.decode(Double.self) {
            self = .number(numberValue)
        } else if let stringValue = try? container.decode(String.self) {
            self = .string(stringValue)
        } else if let arrayValue = try? container.decode([JSONArbitraryValue].self) {
            self = .array(arrayValue)
        } else if let objectValue = try? container.decode([String: JSONArbitraryValue].self) {
            self = .object(objectValue)
        } else {
            throw DecodingError.dataCorruptedError(
                in: container,
                debugDescription: "Unsupported JSON value"
            )
        }
    }

    func encode(to encoder: Encoder) throws {
        var container = encoder.singleValueContainer()
        switch self {
        case .object(let value):
            try container.encode(value)
        case .array(let value):
            try container.encode(value)
        case .string(let value):
            try container.encode(value)
        case .number(let value):
            try container.encode(value)
        case .bool(let value):
            try container.encode(value)
        case .null:
            try container.encodeNil()
        }
    }
}

struct DiagnosticFlightEventPayload: Encodable, Sendable {
    let sessionId: String
    let clientEventId: Int64
    let ts: String
    let ring: String
    let level: String
    let event: String
    let detail: String?
    let stateJson: JSONArbitraryValue?

    enum CodingKeys: String, CodingKey {
        case sessionId = "session_id"
        case clientEventId = "client_event_id"
        case ts
        case ring
        case level
        case event
        case detail
        case stateJson = "state_json"
    }

    init(record: FlightEventRecord) {
        self.sessionId = record.sessionId
        self.clientEventId = record.id ?? 0
        self.ts = BackendClient.iso8601UTC(record.ts)
        self.ring = record.ring
        self.level = record.level
        self.event = record.event
        self.detail = record.detail
        self.stateJson = record.stateJson.flatMap(JSONArbitraryValue.init(jsonString:))
    }
}

struct DiagnosticsIngestPayload: Encodable, Sendable {
    let deviceId: String
    let events: [DiagnosticFlightEventPayload]

    enum CodingKeys: String, CodingKey {
        case deviceId = "device_id"
        case events
    }
}

struct RecomputeRequest: Encodable, Sendable {
    let deviceId: String
    let startDay: String?
    let endDay: String?
    let formulaVersion: String?
    let tzOffsetMin: Int?

    enum CodingKeys: String, CodingKey {
        case deviceId = "device_id"
        case startDay = "start_day"
        case endDay = "end_day"
        case formulaVersion = "formula_version"
        case tzOffsetMin = "tz_offset_min"
    }
}

struct RecomputeResponse: Decodable, Sendable {
    let deviceId: String
    let formulaVersion: String
    let daysRecomputed: Int
    let startDay: String?
    let endDay: String?
    let sleepSessionsWritten: Int
    let workoutsWritten: Int

    enum CodingKeys: String, CodingKey {
        case deviceId = "device_id"
        case formulaVersion = "formula_version"
        case daysRecomputed = "days_recomputed"
        case startDay = "start_day"
        case endDay = "end_day"
        case sleepSessionsWritten = "sleep_sessions_written"
        case workoutsWritten = "workouts_written"
    }
}

struct DailyMetricsListResponse: Decodable, Sendable {
    let deviceId: String
    let formulaVersion: String
    let count: Int
    let items: [DailyMetricPayload]

    enum CodingKeys: String, CodingKey {
        case deviceId = "device_id"
        case formulaVersion = "formula_version"
        case count
        case items
    }
}

struct PedometerBucketPayload: Encodable, Sendable {
    let startTs: String
    let endTs: String
    let steps: Int
    let distanceM: Double?
    let source: String

    enum CodingKeys: String, CodingKey {
        case startTs = "start_ts"
        case endTs = "end_ts"
        case steps
        case distanceM = "distance_m"
        case source
    }
}

struct PedometerIngestRequest: Encodable, Sendable {
    let deviceId: String
    let buckets: [PedometerBucketPayload]
    let tzOffsetMin: Int?

    enum CodingKeys: String, CodingKey {
        case deviceId = "device_id"
        case buckets
        case tzOffsetMin = "tz_offset_min"
    }
}

struct PedometerIngestResponse: Decodable, Sendable {
    let status: String
    let deviceId: String
    let upserted: Int

    enum CodingKeys: String, CodingKey {
        case status
        case deviceId = "device_id"
        case upserted
    }
}

struct UserProfileResponse: Decodable, Sendable {
    let deviceId: String
    let effectiveFrom: String
    let birthDate: String?
    let sex: String?
    let heightCm: Double?
    let weightKg: Double?
    let sleepTargetMin: Int
    let hrmaxOverride: Double?
    let notes: String?

    enum CodingKeys: String, CodingKey {
        case deviceId = "device_id"
        case effectiveFrom = "effective_from"
        case birthDate = "birth_date"
        case sex
        case heightCm = "height_cm"
        case weightKg = "weight_kg"
        case sleepTargetMin = "sleep_target_min"
        case hrmaxOverride = "hrmax_override"
        case notes
    }
}

struct WorkoutsListResponse: Decodable, Sendable {
    let deviceId: String
    let formulaVersion: String
    let count: Int
    let items: [DailyWorkoutSummaryPayload]

    enum CodingKeys: String, CodingKey {
        case deviceId = "device_id"
        case formulaVersion = "formula_version"
        case count
        case items
    }
}

struct DeviceSummaryPayload: Decodable, Equatable, Sendable {
    let deviceId: String
    let firmwareVersion: String?
    let lastSeen: String?
    let latestBatchReceivedAt: String?
    let latestHrTs: String?
    let rawBatchesCount: Int
    let manualWorkoutsCount: Int

    enum CodingKeys: String, CodingKey {
        case deviceId = "device_id"
        case firmwareVersion = "firmware_version"
        case lastSeen = "last_seen"
        case latestBatchReceivedAt = "latest_batch_received_at"
        case latestHrTs = "latest_hr_ts"
        case rawBatchesCount = "raw_batches_count"
        case manualWorkoutsCount = "manual_workouts_count"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        deviceId = try c.decode(String.self, forKey: .deviceId)
        firmwareVersion = try c.decodeIfPresent(String.self, forKey: .firmwareVersion)
        lastSeen = try c.decodeIfPresent(String.self, forKey: .lastSeen)
        latestBatchReceivedAt = try c.decodeIfPresent(String.self, forKey: .latestBatchReceivedAt)
        latestHrTs = try c.decodeIfPresent(String.self, forKey: .latestHrTs)
        rawBatchesCount = try c.decodeIfPresent(Int.self, forKey: .rawBatchesCount) ?? 0
        manualWorkoutsCount = try c.decodeIfPresent(Int.self, forKey: .manualWorkoutsCount) ?? 0
    }
}

struct DevicesListResponse: Decodable, Equatable, Sendable {
    let count: Int
    let items: [DeviceSummaryPayload]

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        count = try c.decodeIfPresent(Int.self, forKey: .count) ?? 0
        items = try c.decodeIfPresent([DeviceSummaryPayload].self, forKey: .items) ?? []
    }

    enum CodingKeys: String, CodingKey {
        case count
        case items
    }
}

struct BaselineItemPayload: Codable, Equatable, Sendable, Identifiable {
    var id: String { "\(day)-\(metricId)" }

    let day: String
    let metricId: String
    let ewmaMean: Double?
    let madSigma: Double?
    let validNights: Int
    let daysSinceLast: Int?
    let confidence: String
    let stale: Bool
    let formulaVersion: String

    enum CodingKeys: String, CodingKey {
        case day
        case metricId = "metric_id"
        case ewmaMean = "ewma_mean"
        case madSigma = "mad_sigma"
        case validNights = "valid_nights"
        case daysSinceLast = "days_since_last"
        case confidence
        case stale
        case formulaVersion = "formula_version"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        day = try c.decode(String.self, forKey: .day)
        metricId = try c.decode(String.self, forKey: .metricId)
        ewmaMean = try c.decodeIfPresent(Double.self, forKey: .ewmaMean)
        madSigma = try c.decodeIfPresent(Double.self, forKey: .madSigma)
        validNights = try c.decodeIfPresent(Int.self, forKey: .validNights) ?? 0
        daysSinceLast = try c.decodeIfPresent(Int.self, forKey: .daysSinceLast)
        confidence = try c.decodeIfPresent(String.self, forKey: .confidence) ?? "calibrating"
        stale = try c.decodeIfPresent(Bool.self, forKey: .stale) ?? false
        formulaVersion = try c.decodeIfPresent(String.self, forKey: .formulaVersion) ?? ""
    }
}

struct BaselinesListResponse: Decodable, Sendable {
    let deviceId: String
    let formulaVersion: String
    let count: Int
    let items: [BaselineItemPayload]

    enum CodingKeys: String, CodingKey {
        case deviceId = "device_id"
        case formulaVersion = "formula_version"
        case count
        case items
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        deviceId = try c.decodeIfPresent(String.self, forKey: .deviceId) ?? ""
        formulaVersion = try c.decodeIfPresent(String.self, forKey: .formulaVersion) ?? ""
        count = try c.decodeIfPresent(Int.self, forKey: .count) ?? 0
        items = try c.decodeIfPresent([BaselineItemPayload].self, forKey: .items) ?? []
    }
}

struct HrIntradayPointPayload: Decodable, Equatable, Sendable, Identifiable {
    var id: String { ts }

    let ts: String
    let avgBpm: Double
    let minBpm: Int
    let maxBpm: Int
    let sampleCount: Int

    enum CodingKeys: String, CodingKey {
        case ts
        case avgBpm = "avg_bpm"
        case minBpm = "min_bpm"
        case maxBpm = "max_bpm"
        case sampleCount = "sample_count"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        ts = try c.decode(String.self, forKey: .ts)
        avgBpm = try c.decodeIfPresent(Double.self, forKey: .avgBpm) ?? 0
        minBpm = try c.decodeIfPresent(Int.self, forKey: .minBpm) ?? Int(avgBpm.rounded())
        maxBpm = try c.decodeIfPresent(Int.self, forKey: .maxBpm) ?? Int(avgBpm.rounded())
        sampleCount = try c.decodeIfPresent(Int.self, forKey: .sampleCount) ?? 0
    }
}

struct HrIntradayPayload: Decodable, Equatable, Sendable {
    let deviceId: String
    let day: String
    let tzOffsetMin: Int
    let bucketMin: Int
    let windowStartTs: String?
    let windowEndTs: String?
    let sampleCount: Int
    let coveragePct: Double
    let minBpm: Int?
    let avgBpm: Double?
    let maxBpm: Int?
    let points: [HrIntradayPointPayload]

    enum CodingKeys: String, CodingKey {
        case deviceId = "device_id"
        case day
        case tzOffsetMin = "tz_offset_min"
        case bucketMin = "bucket_min"
        case windowStartTs = "window_start_ts"
        case windowEndTs = "window_end_ts"
        case sampleCount = "sample_count"
        case coveragePct = "coverage_pct"
        case minBpm = "min_bpm"
        case avgBpm = "avg_bpm"
        case maxBpm = "max_bpm"
        case points
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        deviceId = try c.decodeIfPresent(String.self, forKey: .deviceId) ?? ""
        day = try c.decodeIfPresent(String.self, forKey: .day) ?? ""
        tzOffsetMin = try c.decodeIfPresent(Int.self, forKey: .tzOffsetMin) ?? 0
        bucketMin = try c.decodeIfPresent(Int.self, forKey: .bucketMin) ?? 5
        windowStartTs = try c.decodeIfPresent(String.self, forKey: .windowStartTs)
        windowEndTs = try c.decodeIfPresent(String.self, forKey: .windowEndTs)
        sampleCount = try c.decodeIfPresent(Int.self, forKey: .sampleCount) ?? 0
        coveragePct = try c.decodeIfPresent(Double.self, forKey: .coveragePct) ?? 0
        minBpm = try c.decodeIfPresent(Int.self, forKey: .minBpm)
        avgBpm = try c.decodeIfPresent(Double.self, forKey: .avgBpm)
        maxBpm = try c.decodeIfPresent(Int.self, forKey: .maxBpm)
        points = try c.decodeIfPresent([HrIntradayPointPayload].self, forKey: .points) ?? []
    }
}

struct WorkoutHrSamplePayload: Decodable, Equatable, Sendable, Identifiable {
    var id: Int { elapsedS }

    let ts: String
    let elapsedS: Int
    let bpm: Double
    let phase: String // "workout" | "recovery"

    enum CodingKeys: String, CodingKey {
        case ts
        case elapsedS = "elapsed_s"
        case bpm
        case phase
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        ts = try c.decode(String.self, forKey: .ts)
        elapsedS = try c.decodeIfPresent(Int.self, forKey: .elapsedS) ?? 0
        bpm = try c.decodeIfPresent(Double.self, forKey: .bpm) ?? 0
        phase = try c.decodeIfPresent(String.self, forKey: .phase) ?? "workout"
    }
}

struct WorkoutSeriesPayload: Decodable, Equatable, Sendable {
    let workout: DailyWorkoutSummaryPayload
    let deviceId: String
    let formulaVersion: String
    let caloriesKcal: Double?
    let postWindowS: Int
    let sampleCount: Int
    let samples: [WorkoutHrSamplePayload]

    enum CodingKeys: String, CodingKey {
        case workout
        case deviceId = "device_id"
        case formulaVersion = "formula_version"
        case caloriesKcal = "calories_kcal"
        case postWindowS = "post_window_s"
        case sampleCount = "sample_count"
        case samples
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        workout = try c.decode(DailyWorkoutSummaryPayload.self, forKey: .workout)
        deviceId = try c.decodeIfPresent(String.self, forKey: .deviceId) ?? ""
        formulaVersion = try c.decodeIfPresent(String.self, forKey: .formulaVersion) ?? ""
        caloriesKcal = try c.decodeIfPresent(Double.self, forKey: .caloriesKcal)
        postWindowS = try c.decodeIfPresent(Int.self, forKey: .postWindowS) ?? 180
        sampleCount = try c.decodeIfPresent(Int.self, forKey: .sampleCount) ?? 0
        samples = try c.decodeIfPresent([WorkoutHrSamplePayload].self, forKey: .samples) ?? []
    }
}

enum BackendError: Error, LocalizedError, Sendable {
    case invalidConfig(String)
    case httpError(statusCode: Int, message: String)
    case transportError(String)

    var errorDescription: String? {
        switch self {
        case .invalidConfig(let msg),
             .httpError(_, let msg),
             .transportError(let msg):
            return msg
        }
    }
}

struct EndpointCheckResult<Payload: Sendable>: Sendable {
    let ok: Bool
    let statusCode: Int?
    let latencyMs: Int
    let payload: Payload?
    let errorMessage: String?
    let isCancelled: Bool

    init(
        ok: Bool,
        statusCode: Int?,
        latencyMs: Int,
        payload: Payload?,
        errorMessage: String?,
        isCancelled: Bool = false
    ) {
        self.ok = ok
        self.statusCode = statusCode
        self.latencyMs = latencyMs
        self.payload = payload
        self.errorMessage = errorMessage
        self.isCancelled = isCancelled
    }
}

/// Async/await HTTPS client for the self-hosted OpenStrap backend (e.g. over Tailscale Serve).
final class BackendClient: Sendable {
    let config: AppConfig
    private let session: URLSession
    private let diagnosticsSession: URLSession

    init(config: AppConfig) {
        self.config = config
        let urlConfig = URLSessionConfiguration.ephemeral
        // Fail fast in foreground when Tailscale is OFF (wake resilience is handled by the
        // 1.5s grace delay + transient retry, while BackgroundSyncCoordinator uses waitsForConnectivity = true).
        urlConfig.waitsForConnectivity = false
        urlConfig.timeoutIntervalForRequest = 15
        urlConfig.timeoutIntervalForResource = 45
        self.session = URLSession(configuration: urlConfig)

        let diagnosticsConfig = URLSessionConfiguration.ephemeral
        diagnosticsConfig.waitsForConnectivity = false
        diagnosticsConfig.timeoutIntervalForRequest = 10
        diagnosticsConfig.timeoutIntervalForResource = 10
        diagnosticsConfig.requestCachePolicy = .reloadIgnoringLocalCacheData
        diagnosticsConfig.urlCache = nil
        self.diagnosticsSession = URLSession(configuration: diagnosticsConfig)
    }

    func checkHealth() async -> EndpointCheckResult<HealthResponse> {
        await performRequest(
            method: "GET",
            path: "/health",
            requiresAuth: false,
            body: Optional<Int>.none,
            timeoutInterval: 15,
            decode: HealthResponse.self
        )
    }

    func checkStatus() async -> EndpointCheckResult<BackendStatusResponse> {
        await performRequest(
            method: "GET",
            path: "/v1/status",
            requiresAuth: true,
            body: Optional<Int>.none,
            timeoutInterval: 15,
            decode: BackendStatusResponse.self
        )
    }

    func ingestRawBatch(_ payload: RawBatchIngestPayload) async -> EndpointCheckResult<RawBatchIngestResponse> {
        await performRequest(
            method: "POST",
            path: "/v1/ingest/raw",
            requiresAuth: true,
            body: payload,
            timeoutInterval: 15,
            decode: RawBatchIngestResponse.self
        )
    }

    func ingestRawBulk(batches: [RawBatchIngestPayload]) async -> EndpointCheckResult<RawBulkIngestResponse> {
        await performRequest(
            method: "POST",
            path: "/v1/ingest/raw-bulk",
            requiresAuth: true,
            body: RawBulkIngestRequest(batches: batches),
            compressGzip: true,
            timeoutInterval: 30,
            decode: RawBulkIngestResponse.self
        )
    }

    /// Fail-silent diagnostics upload (`POST /v1/ingest/diagnostics`).
    /// Gzips the JSON payload when beneficial, uses a 10s timeout with zero retries,
    /// and returns `true` only when the backend responds with HTTP 2xx.
    func uploadDiagnostics(deviceId: String, events: [FlightEventRecord]) async -> Bool {
        guard !events.isEmpty else { return true }
        guard config.baseURL != nil,
              let url = makeURL(path: "/v1/ingest/diagnostics") else {
            return false
        }

        let payload = DiagnosticsIngestPayload(
            deviceId: deviceId,
            events: events.map(DiagnosticFlightEventPayload.init(record:))
        )
        guard let encoded = try? JSONEncoder().encode(payload) else {
            return false
        }

        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.timeoutInterval = 10
        request.cachePolicy = .reloadIgnoringLocalCacheData
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue("Bearer \(config.apiToken)", forHTTPHeaderField: "Authorization")

        let (wireData, isGzipped) = GzipCompressor.compressIfBeneficial(encoded)
        request.httpBody = wireData
        if isGzipped {
            request.setValue("gzip", forHTTPHeaderField: "Content-Encoding")
        }

        do {
            let (_, response) = try await diagnosticsSession.data(for: request)
            guard let http = response as? HTTPURLResponse else { return false }
            return (200...299).contains(http.statusCode)
        } catch {
            return false
        }
    }

    /// Builds the target URL for a backend path (shared with `BackgroundSyncCoordinator`).
    func makeURL(path: String, queryItems: [URLQueryItem]? = nil) -> URL? {
        guard let baseURL = config.baseURL,
              var components = URLComponents(url: baseURL, resolvingAgainstBaseURL: true) else {
            return nil
        }
        let basePath = components.path.hasSuffix("/") ? String(components.path.dropLast()) : components.path
        components.path = basePath + path
        if let queryItems, !queryItems.isEmpty {
            components.queryItems = queryItems
        }
        return components.url
    }

    func upsertManualWorkout(_ payload: ManualWorkoutPayload) async -> EndpointCheckResult<ManualWorkoutResponse> {
        await performRequest(
            method: "POST",
            path: "/v1/workouts/manual",
            requiresAuth: true,
            body: payload,
            timeoutInterval: 45,
            decode: ManualWorkoutResponse.self
        )
    }

    func deleteManualWorkout(workoutId: String) async throws -> DeleteWorkoutResponse {
        var allowed = CharacterSet.urlPathAllowed
        allowed.remove(charactersIn: "/")
        let encodedId = workoutId.addingPercentEncoding(withAllowedCharacters: allowed) ?? workoutId
        let result = await performRequest(
            method: "DELETE",
            path: "/v1/workouts/manual/\(encodedId)",
            requiresAuth: true,
            body: Optional<Int>.none,
            timeoutInterval: 45,
            decode: DeleteWorkoutResponse.self
        )
        return try unwrapResult(result)
    }

    func recomputeMetrics(
        deviceId: String,
        startDay: String?,
        endDay: String?,
        tzOffsetMin: Int
    ) async throws -> RecomputeResponse {
        let req = RecomputeRequest(
            deviceId: deviceId,
            startDay: startDay,
            endDay: endDay,
            formulaVersion: nil,
            tzOffsetMin: tzOffsetMin
        )
        let result = await performRequest(
            method: "POST",
            path: "/v1/recompute",
            requiresAuth: true,
            body: req,
            timeoutInterval: 90,
            decode: RecomputeResponse.self
        )
        return try unwrapResult(result)
    }

    func fetchDailyMetrics(deviceId: String, limit: Int = 14) async throws -> DailyMetricsListResponse {
        let result = await performRequest(
            method: "GET",
            path: "/v1/metrics/daily",
            queryItems: [
                URLQueryItem(name: "device_id", value: deviceId),
                URLQueryItem(name: "limit", value: String(limit)),
            ],
            requiresAuth: true,
            body: Optional<Int>.none,
            timeoutInterval: 20,
            decode: DailyMetricsListResponse.self
        )
        return try unwrapResult(result)
    }

    func ingestPedometer(
        deviceId: String,
        buckets: [PedometerBucketPayload],
        tzOffsetMin: Int? = nil
    ) async -> EndpointCheckResult<PedometerIngestResponse> {
        await performRequest(
            method: "POST",
            path: "/v1/ingest/pedometer",
            requiresAuth: true,
            body: PedometerIngestRequest(
                deviceId: deviceId,
                buckets: buckets,
                tzOffsetMin: tzOffsetMin
            ),
            timeoutInterval: 25,
            decode: PedometerIngestResponse.self
        )
    }

    func fetchProfile(deviceId: String) async throws -> UserProfileResponse {
        let result = await performRequest(
            method: "GET",
            path: "/v1/profile",
            queryItems: [
                URLQueryItem(name: "device_id", value: deviceId),
            ],
            requiresAuth: true,
            body: Optional<Int>.none,
            timeoutInterval: 15,
            decode: UserProfileResponse.self
        )
        return try unwrapResult(result)
    }

    func fetchSleepDetail(deviceId: String, day: String) async throws -> SleepDetailPayload {
        let result = await performRequest(
            method: "GET",
            path: "/v1/sleep/detail",
            queryItems: [
                URLQueryItem(name: "device_id", value: deviceId),
                URLQueryItem(name: "day", value: day),
            ],
            requiresAuth: true,
            body: Optional<Int>.none,
            timeoutInterval: 20,
            decode: SleepDetailPayload.self
        )
        return try unwrapResult(result)
    }

    func fetchWorkouts(deviceId: String, limit: Int = 50) async throws -> WorkoutsListResponse {
        let result = await performRequest(
            method: "GET",
            path: "/v1/workouts",
            queryItems: [
                URLQueryItem(name: "device_id", value: deviceId),
                URLQueryItem(name: "limit", value: String(limit)),
            ],
            requiresAuth: true,
            body: Optional<Int>.none,
            timeoutInterval: 20,
            decode: WorkoutsListResponse.self
        )
        return try unwrapResult(result)
    }

    func fetchDevices() async throws -> DevicesListResponse {
        let result = await performRequest(
            method: "GET",
            path: "/v1/devices",
            requiresAuth: true,
            body: Optional<Int>.none,
            timeoutInterval: 15,
            decode: DevicesListResponse.self
        )
        return try unwrapResult(result)
    }

    func fetchHrIntraday(
        deviceId: String,
        day: String,
        bucketMin: Int = 5
    ) async throws -> HrIntradayPayload {
        let result = await performRequest(
            method: "GET",
            path: "/v1/metrics/hr-intraday",
            queryItems: [
                URLQueryItem(name: "device_id", value: deviceId),
                URLQueryItem(name: "day", value: day),
                URLQueryItem(name: "bucket_min", value: String(bucketMin)),
            ],
            requiresAuth: true,
            body: Optional<Int>.none,
            timeoutInterval: 15,
            maxTransientRetries: 0,
            decode: HrIntradayPayload.self
        )
        return try unwrapResult(result)
    }

    func fetchBaselines(
        deviceId: String,
        limit: Int = 30
    ) async throws -> BaselinesListResponse {
        let result = await performRequest(
            method: "GET",
            path: "/v1/metrics/baselines",
            queryItems: [
                URLQueryItem(name: "device_id", value: deviceId),
                URLQueryItem(name: "limit", value: String(limit)),
            ],
            requiresAuth: true,
            body: Optional<Int>.none,
            timeoutInterval: 15,
            maxTransientRetries: 0,
            decode: BaselinesListResponse.self
        )
        return try unwrapResult(result)
    }

    func fetchWorkoutSeries(
        workoutId: String,
        deviceId: String? = nil
    ) async throws -> WorkoutSeriesPayload {
        var allowed = CharacterSet.urlPathAllowed
        allowed.remove(charactersIn: "/")
        let encodedId = workoutId.addingPercentEncoding(withAllowedCharacters: allowed) ?? workoutId
        var query: [URLQueryItem] = []
        if let deviceId {
            query.append(URLQueryItem(name: "device_id", value: deviceId))
        }
        let result = await performRequest(
            method: "GET",
            path: "/v1/workouts/\(encodedId)/series",
            queryItems: query.isEmpty ? nil : query,
            requiresAuth: true,
            body: Optional<Int>.none,
            timeoutInterval: 15,
            maxTransientRetries: 0,
            decode: WorkoutSeriesPayload.self
        )
        return try unwrapResult(result)
    }

    private final class ISO8601Codec: @unchecked Sendable {
        private let lock = NSLock()
        private let utcFormatter: ISO8601DateFormatter
        private let fractionalParser: ISO8601DateFormatter
        private let standardParser: ISO8601DateFormatter

        init() {
            let utc = ISO8601DateFormatter()
            utc.formatOptions = [.withInternetDateTime]
            utc.timeZone = TimeZone(secondsFromGMT: 0)
            self.utcFormatter = utc

            let frac = ISO8601DateFormatter()
            frac.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
            self.fractionalParser = frac

            let std = ISO8601DateFormatter()
            std.formatOptions = [.withInternetDateTime]
            self.standardParser = std
        }

        func formatUTC(_ epochSeconds: TimeInterval) -> String {
            lock.lock()
            defer { lock.unlock() }
            return utcFormatter.string(from: Date(timeIntervalSince1970: epochSeconds))
        }

        func parse(_ value: String) -> TimeInterval? {
            lock.lock()
            defer { lock.unlock() }
            if let date = fractionalParser.date(from: value) {
                return date.timeIntervalSince1970
            }
            return standardParser.date(from: value)?.timeIntervalSince1970
        }
    }

    private static let iso8601Codec = ISO8601Codec()

    static func iso8601UTC(_ epochSeconds: TimeInterval) -> String {
        iso8601Codec.formatUTC(epochSeconds)
    }

    static func parseISO8601(_ value: String) -> TimeInterval? {
        iso8601Codec.parse(value)
    }

    private func unwrapResult<T: Sendable>(_ result: EndpointCheckResult<T>) throws -> T {
        if result.isCancelled {
            throw CancellationError()
        }
        if result.ok, let payload = result.payload {
            return payload
        }
        let message = result.errorMessage ?? "Unknown backend error"
        if let code = result.statusCode {
            throw BackendError.httpError(statusCode: code, message: message)
        }
        throw BackendError.transportError(message)
    }

    private func performRequest<Body: Encodable, T: Decodable & Sendable>(
        method: String,
        path: String,
        queryItems: [URLQueryItem]? = nil,
        requiresAuth: Bool,
        body: Body?,
        compressGzip: Bool = false,
        timeoutInterval: TimeInterval = 15,
        maxTransientRetries: Int = 1,
        decode type: T.Type
    ) async -> EndpointCheckResult<T> {
        let start = CFAbsoluteTimeGetCurrent()
        guard config.baseURL != nil else {
            return EndpointCheckResult(
                ok: false,
                statusCode: nil,
                latencyMs: 0,
                payload: nil,
                errorMessage: "Invalid backend URL configuration (check Secrets.xcconfig)."
            )
        }

        guard let url = makeURL(path: path, queryItems: queryItems) else {
            return EndpointCheckResult(
                ok: false,
                statusCode: nil,
                latencyMs: 0,
                payload: nil,
                errorMessage: "Invalid backend URL path (\(path))."
            )
        }

        var request = URLRequest(url: url)
        request.httpMethod = method
        request.timeoutInterval = timeoutInterval
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        if requiresAuth {
            request.setValue("Bearer \(config.apiToken)", forHTTPHeaderField: "Authorization")
        }

        if let body {
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
            do {
                let encoded = try JSONEncoder().encode(body)
                if compressGzip {
                    let (wireData, isGzipped) = GzipCompressor.compressIfBeneficial(encoded)
                    request.httpBody = wireData
                    if isGzipped {
                        request.setValue("gzip", forHTTPHeaderField: "Content-Encoding")
                    }
                } else {
                    request.httpBody = encoded
                }
            } catch {
                return EndpointCheckResult(
                    ok: false,
                    statusCode: nil,
                    latencyMs: 0,
                    payload: nil,
                    errorMessage: "JSON encoding failed: \(error.localizedDescription)"
                )
            }
        }

        var attempt = 0
        while true {
            if Task.isCancelled {
                let elapsedMs = Int(((CFAbsoluteTimeGetCurrent() - start) * 1000).rounded())
                return EndpointCheckResult(
                    ok: false,
                    statusCode: nil,
                    latencyMs: elapsedMs,
                    payload: nil,
                    errorMessage: nil,
                    isCancelled: true
                )
            }

            do {
                let (data, response) = try await session.data(for: request)
                let elapsedMs = Int(((CFAbsoluteTimeGetCurrent() - start) * 1000).rounded())
                let httpCode = (response as? HTTPURLResponse)?.statusCode

                guard let code = httpCode, (200...299).contains(code) else {
                    let serverHint = String(data: data, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines)
                    let message: String
                    if httpCode == 401 {
                        message = "401 Unauthorized — verifica WHOOP_API_TOKEN in Secrets.xcconfig."
                    } else {
                        message = "HTTP \(httpCode ?? -1)\(serverHint.map { ": \($0)" } ?? "")"
                    }
                    return EndpointCheckResult(
                        ok: false,
                        statusCode: httpCode,
                        latencyMs: elapsedMs,
                        payload: nil,
                        errorMessage: message
                    )
                }

                let decoded = try JSONDecoder().decode(T.self, from: data)
                return EndpointCheckResult(
                    ok: true,
                    statusCode: code,
                    latencyMs: elapsedMs,
                    payload: decoded,
                    errorMessage: nil
                )
            } catch is CancellationError {
                let elapsedMs = Int(((CFAbsoluteTimeGetCurrent() - start) * 1000).rounded())
                return EndpointCheckResult(
                    ok: false,
                    statusCode: nil,
                    latencyMs: elapsedMs,
                    payload: nil,
                    errorMessage: nil,
                    isCancelled: true
                )
            } catch {
                let nsError = error as NSError
                if nsError.domain == NSURLErrorDomain && nsError.code == NSURLErrorCancelled {
                    let elapsedMs = Int(((CFAbsoluteTimeGetCurrent() - start) * 1000).rounded())
                    return EndpointCheckResult(
                        ok: false,
                        statusCode: nil,
                        latencyMs: elapsedMs,
                        payload: nil,
                        errorMessage: nil,
                        isCancelled: true
                    )
                }

                if attempt < maxTransientRetries && Self.isTransientNetworkError(nsError) {
                    attempt += 1
                    try? await Task.sleep(nanoseconds: 1_000_000_000)
                    continue
                }

                let elapsedMs = Int(((CFAbsoluteTimeGetCurrent() - start) * 1000).rounded())
                return EndpointCheckResult(
                    ok: false,
                    statusCode: nil,
                    latencyMs: elapsedMs,
                    payload: nil,
                    errorMessage: friendlyNetworkError(error)
                )
            }
        }
    }

    private static func isTransientNetworkError(_ nsError: NSError) -> Bool {
        guard nsError.domain == NSURLErrorDomain else { return false }
        switch nsError.code {
        case NSURLErrorCannotFindHost,
             NSURLErrorCannotConnectToHost,
             NSURLErrorNetworkConnectionLost,
             NSURLErrorDNSLookupFailed,
             NSURLErrorNotConnectedToInternet:
            return true
        default:
            return false
        }
    }

    private func friendlyNetworkError(_ error: Error) -> String {
        let nsError = error as NSError
        if nsError.domain == NSURLErrorDomain {
            switch nsError.code {
            case NSURLErrorCannotFindHost, NSURLErrorCannotConnectToHost, NSURLErrorTimedOut:
                return "Server non raggiungibile (\(nsError.localizedDescription)). Verifica che Tailscale sia attivo su iPhone."
            case NSURLErrorSecureConnectionFailed, NSURLErrorServerCertificateUntrusted:
                return "Errore TLS/ATS: \(nsError.localizedDescription)"
            default:
                break
            }
        }
        return error.localizedDescription
    }
}
