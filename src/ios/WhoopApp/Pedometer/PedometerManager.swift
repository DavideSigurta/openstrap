import CoreMotion
import Foundation
import WhoopStore

/// Aggregated step count and optional distance returned for a single pedometer query window.
struct PedometerQueryResult: Equatable, Sendable {
    let steps: Int
    let distanceM: Double?
}

/// Abstraction over `CMPedometer` enabling deterministic testing and safe Simulator execution.
protocol PedometerProviding: Sendable {
    var isStepCountingAvailable: Bool { get }
    var isAuthorizationDeniedOrRestricted: Bool { get }
    func queryPedometerData(from start: Date, to end: Date) async throws -> PedometerQueryResult
}

/// Live `CoreMotion` pedometer provider backed by `CMPedometer`.
final class CoreMotionPedometerProvider: PedometerProviding, @unchecked Sendable {
    private let pedometer = CMPedometer()

    var isStepCountingAvailable: Bool {
        CMPedometer.isStepCountingAvailable()
    }

    var isAuthorizationDeniedOrRestricted: Bool {
        let status = CMPedometer.authorizationStatus()
        return status == .denied || status == .restricted
    }

    func queryPedometerData(from start: Date, to end: Date) async throws -> PedometerQueryResult {
        try await withCheckedThrowingContinuation { continuation in
            pedometer.queryPedometerData(from: start, to: end) { data, error in
                if let error {
                    continuation.resume(throwing: error)
                    return
                }
                let steps = max(0, data?.numberOfSteps.intValue ?? 0)
                let distanceM = data?.distance?.doubleValue
                continuation.resume(returning: PedometerQueryResult(steps: steps, distanceM: distanceM))
            }
        }
    }
}

/// Deterministic no-op/mock provider used on iOS Simulator where `CMPedometer` hardware is unavailable.
final class MockPedometerProvider: PedometerProviding, Sendable {
    let isStepCountingAvailable: Bool
    let isAuthorizationDeniedOrRestricted: Bool
    private let fixedSteps: Int
    private let fixedDistanceM: Double?

    init(
        isStepCountingAvailable: Bool = false,
        isAuthorizationDeniedOrRestricted: Bool = false,
        fixedSteps: Int = 0,
        fixedDistanceM: Double? = nil
    ) {
        self.isStepCountingAvailable = isStepCountingAvailable
        self.isAuthorizationDeniedOrRestricted = isAuthorizationDeniedOrRestricted
        self.fixedSteps = fixedSteps
        self.fixedDistanceM = fixedDistanceM
    }

    func queryPedometerData(from start: Date, to end: Date) async throws -> PedometerQueryResult {
        PedometerQueryResult(steps: fixedSteps, distanceM: fixedDistanceM)
    }
}

/// Collects 15-minute aligned iPhone step buckets into GRDB `pedometer_outbox`.
/// Enforces `PedometerWindowPlanner`'s closed-0 vs open->0 rule, gentle sequential pacing
/// to avoid `motiond` throttling, and silent degradation when unavailable or denied.
final class PedometerManager: Sendable {
    static let defaultSource = "iphone_coremotion"
    private static let interQueryDelayNs: UInt64 = 20_000_000 // 20 ms gentle pacing

    private let provider: any PedometerProviding

    init(provider: any PedometerProviding = PedometerManager.defaultProvider()) {
        self.provider = provider
    }

    static func defaultProvider() -> any PedometerProviding {
        #if targetEnvironment(simulator)
        return MockPedometerProvider(isStepCountingAvailable: false)
        #else
        return CoreMotionPedometerProvider()
        #endif
    }

    /// Queries CoreMotion for new 15-minute aligned windows and persists emittable buckets
    /// into `pedometer_outbox`. Degrades silently (returning 0) if unavailable, denied, or throttled.
    @discardableResult
    func collectNewBuckets(
        deviceId: String,
        store: WhoopStore,
        now: Date = Date(),
        calendar: Calendar = .current
    ) async -> Int {
        guard provider.isStepCountingAvailable, !provider.isAuthorizationDeniedOrRestricted else {
            return 0
        }

        let lastStartTs = try? store.latestPedometerBucketStartTs(
            deviceId: deviceId,
            source: Self.defaultSource
        )
        let windows = PedometerWindowPlanner.planWindows(
            lastBucketStartTs: lastStartTs,
            now: now,
            calendar: calendar
        )
        guard !windows.isEmpty else { return 0 }

        var records: [PedometerOutboxRecord] = []
        records.reserveCapacity(windows.count)

        for (index, window) in windows.enumerated() {
            if Task.isCancelled { break }
            if index > 0 {
                try? await Task.sleep(nanoseconds: Self.interQueryDelayNs)
                if Task.isCancelled { break }
            }

            let queryStart = Date(timeIntervalSince1970: TimeInterval(window.startTs))
            let queryEnd = Date(timeIntervalSince1970: TimeInterval(min(window.endTs, Int64(floor(now.timeIntervalSince1970)))))
            guard queryEnd > queryStart else { continue }

            do {
                let sample = try await provider.queryPedometerData(from: queryStart, to: queryEnd)
                if let record = PedometerWindowPlanner.makeRecordIfEmittable(
                    deviceId: deviceId,
                    window: window,
                    steps: sample.steps,
                    distanceM: sample.distanceM,
                    source: Self.defaultSource,
                    createdAt: now.timeIntervalSince1970
                ) {
                    records.append(record)
                }
            } catch {
                // Silent degradation on permission denial, restricted motion, or motiond throttling
                break
            }
        }

        guard !records.isEmpty else { return 0 }
        do {
            try store.upsertPedometerBuckets(records)
            return records.count
        } catch {
            return 0
        }
    }
}
