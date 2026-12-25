import Foundation
import WhoopStore

/// Typed outcome for the Ring 2 single-owner outbox uploader.
struct OutboxUploadOutcome: Sendable {
    let rawBatchesSynced: Int
    let histBatchesSynced: Int
    let transientSkipped: Int
    let workoutsSynced: Int
    let workoutsDeleted: Int
    let pedometerBucketsSynced: Int
    let pedometerPositiveStepsUpserted: Bool
    let failedCount: Int
    let backendUnreachable: Bool
    let offlineReason: String?
    let probeLatencyMs: Int?
    let minWallClockRef: TimeInterval?
    let rawUploadSucceededAt: Date?
    let lastError: String?
    let wasCancelled: Bool

    static func offline(reason: String) -> OutboxUploadOutcome {
        OutboxUploadOutcome(
            rawBatchesSynced: 0,
            histBatchesSynced: 0,
            transientSkipped: 0,
            workoutsSynced: 0,
            workoutsDeleted: 0,
            pedometerBucketsSynced: 0,
            pedometerPositiveStepsUpserted: false,
            failedCount: 0,
            backendUnreachable: true,
            offlineReason: reason,
            probeLatencyMs: nil,
            minWallClockRef: nil,
            rawUploadSucceededAt: nil,
            lastError: nil,
            wasCancelled: false
        )
    }
}

/// Ring 2 — Single-Owner Uploader.
///
/// Serializes foreground and background outbox drains with `OutboxOwnershipCoordinator`,
/// applies the fast reachability gate in foreground, skips it in background so a slow
/// Tailscale wake from standby is never cut, and uploads diagnostics fail-silently.
final class OutboxSyncActor: @unchecked Sendable {
    let ownership = OutboxOwnershipCoordinator()
    let reachability: NetworkReachabilityGate

    init(reachability: NetworkReachabilityGate = NetworkReachabilityGate()) {
        self.reachability = reachability
    }

    /// Foreground outbox drain: runs the fast gate (`< 2.0s`) and then drains every local
    /// outbox through `SyncEngine.flushOutboxAndPedometer` (no recompute / GET pulls).
    func flushOutboxForeground(
        config: AppConfig,
        store: WhoopStore,
        deviceId: String,
        onProgress: (@Sendable (Int, Int) async -> Void)? = nil
    ) async -> OutboxUploadOutcome {
        await ownership.runExclusive(owner: .foreground) {
            let gate = await OutboxOwnershipCoordinator.evaluateFastGate(
                mode: .foreground,
                networkSatisfied: self.reachability.currentPath.isSatisfied
            ) {
                await self.reachability.probeBackendHealth(config: config)
            }

            var probeLatencyMs: Int?
            switch gate {
            case .offline(let reason):
                return OutboxUploadOutcome.offline(reason: reason)
            case .reachable(let latency):
                probeLatencyMs = latency
            case .skippedForBackground:
                probeLatencyMs = nil
            }

            // Cancel any pending BackgroundSyncCoordinator upload before foreground drain.
            let coordinator = BackgroundSyncCoordinator.shared
            coordinator.beginForegroundSync()
            defer { coordinator.endForegroundSync() }

            let engine = SyncEngine(client: BackendClient(config: config), store: store)
            let result = await engine.flushOutboxAndPedometer(
                deviceId: deviceId,
                batchLimit: SyncEngine.defaultBulkChunkSize,
                includeSecondaryOutbox: true,
                onProgress: onProgress.map { progress in
                    { uploaded, remaining, _ in
                        await progress(uploaded, remaining)
                    }
                }
            )

            return OutboxUploadOutcome(
                rawBatchesSynced: result.rawBatchesSynced,
                histBatchesSynced: result.histBatchesSynced,
                transientSkipped: result.transientSkipped,
                workoutsSynced: result.workoutsSynced,
                workoutsDeleted: result.workoutsDeleted,
                pedometerBucketsSynced: result.pedometerBucketsSynced,
                pedometerPositiveStepsUpserted: result.pedometerPositiveStepsUpserted,
                failedCount: result.failedCount,
                backendUnreachable: result.backendUnreachable,
                offlineReason: nil,
                probeLatencyMs: probeLatencyMs,
                minWallClockRef: result.minWallClockRef,
                rawUploadSucceededAt: result.rawUploadSucceededAt,
                lastError: result.lastError,
                wasCancelled: result.wasCancelled
            )
        }
    }

    /// Background outbox drain: bypasses the 2.0s foreground fast gate via
    /// `evaluateFastGate(mode: .background, ...)` and enqueues a background upload.
    func enqueueBackgroundOutboxDrain(coordinator: BackgroundSyncCoordinator) async {
        await ownership.runExclusive(owner: .background) {
            _ = await OutboxOwnershipCoordinator.evaluateFastGate(
                mode: .background,
                networkSatisfied: self.reachability.currentPath.isSatisfied
            ) {
                (false, nil, nil)
            }
            _ = coordinator.enqueueBackgroundUpload()
        }
    }

    /// Fail-silent diagnostics flush: never throws and never propagates upload errors.
    func flushDiagnosticsSilently(
        config: AppConfig,
        flightRecorder: FlightRecorder,
        deviceId: String
    ) async {
        do {
            let events = await flightRecorder.pendingUnsyncedEvents(limit: 200)
            guard !events.isEmpty else { return }
            let uploaded = await BackendClient(config: config).uploadDiagnostics(
                deviceId: deviceId,
                events: events
            )
            if uploaded, let maxId = events.compactMap(\.id).max() {
                await flightRecorder.markEventsSynced(upToId: maxId)
            }
        } catch {
            // Fail-silent by contract.
        }
    }
}
