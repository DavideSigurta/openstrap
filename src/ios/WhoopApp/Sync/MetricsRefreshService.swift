import Foundation
import WhoopStore

/// Typed outcome for the Ring 3 conditional recompute + parallel GET pull.
struct MetricsRefreshOutcome: Sendable {
    let recomputeAttempted: Bool
    let recomputeSucceeded: Bool
    let metricsRefreshed: Int
    let metricsSyncedAt: Date?
    let latestWristDataAt: Date?
    let backendUnreachable: Bool
    let lastError: String?
    let wasCancelled: Bool
}

/// Ring 3 — Conditional Recompute + Parallel GET.
///
/// Runs `POST /v1/recompute` ONLY when `shouldRecompute == true`, then performs the parallel
/// GET pulls (`dailyMetrics`, `profile`, `workouts`, `devices` latest_hr_ts) and the
/// incremental `pullRecentSleepDetails` by reusing the clean `SyncEngine` helpers.
final class MetricsRefreshService: Sendable {
    init() {}

    func refreshMetrics(
        config: AppConfig,
        store: WhoopStore,
        deviceId: String,
        shouldRecompute: Bool,
        minWallClockRef: TimeInterval?,
        onRecomputing: (@Sendable () async -> Void)? = nil
    ) async -> MetricsRefreshOutcome {
        let engine = SyncEngine(
            client: BackendClient(config: config),
            store: store
        )
        return await engine.recomputeAndPullMetrics(
            deviceId: deviceId,
            shouldRecompute: shouldRecompute,
            minWallClockRef: minWallClockRef,
            forceMetricsPull: true,
            onRecomputing: onRecomputing
        )
    }
}
