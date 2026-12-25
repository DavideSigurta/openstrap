import Foundation

/// Typed, Sendable models for the three pipeline rings:
/// Strap (Wrist → iPhone), Outbox (iPhone → Backend), Metrics (Metrics & Charts).

public enum RingSeverity: String, Codable, Equatable, Sendable {
    case ok
    case working
    case warning
    case error
}

public enum StrapPullOutcome: Equatable, Sendable {
    case idle
    case upToDate(wristTs: Date?)
    case downloaded(chunks: Int, frames: Int, maxSampleTs: Date?)
    case skippedThrottled
    case notConnected
    case clockNotValidated
    case failedWatchdog(started: Bool, recoveryAttempted: Bool)
    case cancelled
}

public struct StrapRingState: Equatable, Sendable {
    public var severity: RingSeverity
    public var summary: String
    public var detail: String?
    public var wristDataAt: Date?
    public var lastOutcome: StrapPullOutcome

    public init(
        severity: RingSeverity,
        summary: String,
        detail: String? = nil,
        wristDataAt: Date? = nil,
        lastOutcome: StrapPullOutcome
    ) {
        self.severity = severity
        self.summary = summary
        self.detail = detail
        self.wristDataAt = wristDataAt
        self.lastOutcome = lastOutcome
    }
}

public struct OutboxRingState: Equatable, Sendable {
    public var severity: RingSeverity
    public var summary: String
    public var detail: String?
    public var pendingCount: Int
    public var failedCount: Int
    public var netPath: String
    public var backendReachable: Bool?
    public var backendProbeMs: Int?

    public init(
        severity: RingSeverity,
        summary: String,
        detail: String? = nil,
        pendingCount: Int,
        failedCount: Int,
        netPath: String,
        backendReachable: Bool? = nil,
        backendProbeMs: Int? = nil
    ) {
        self.severity = severity
        self.summary = summary
        self.detail = detail
        self.pendingCount = pendingCount
        self.failedCount = failedCount
        self.netPath = netPath
        self.backendReachable = backendReachable
        self.backendProbeMs = backendProbeMs
    }
}

public struct MetricsRingState: Equatable, Sendable {
    public var severity: RingSeverity
    public var summary: String
    public var detail: String?
    public var lastMetricsAt: Date?
    public var isRecomputing: Bool

    public init(
        severity: RingSeverity,
        summary: String,
        detail: String? = nil,
        lastMetricsAt: Date? = nil,
        isRecomputing: Bool
    ) {
        self.severity = severity
        self.summary = summary
        self.detail = detail
        self.lastMetricsAt = lastMetricsAt
        self.isRecomputing = isRecomputing
    }
}

public enum ContextualSyncAction: Equatable, Sendable {
    case syncNow(label: String)
    case recoverStrap(label: String)
    case retryUpload(label: String)
    case working(label: String)
}

public struct PipelineChainSnapshot: Equatable, Sendable {
    public var strap: StrapRingState
    public var outbox: OutboxRingState
    public var metrics: MetricsRingState

    public init(
        strap: StrapRingState,
        outbox: OutboxRingState,
        metrics: MetricsRingState
    ) {
        self.strap = strap
        self.outbox = outbox
        self.metrics = metrics
    }

    /// True only when no ring is in `.error` or `.warning` and the strap watchdog has not failed.
    public var overallHealthy: Bool {
        let rings = [strap.severity, outbox.severity, metrics.severity]
        if rings.contains(.error) || rings.contains(.warning) {
            return false
        }
        if case .failedWatchdog = strap.lastOutcome {
            return false
        }
        return true
    }

    public var recommendedAction: ContextualSyncAction {
        if strap.severity == .working || outbox.severity == .working || metrics.severity == .working {
            return .working(label: "Sincronizzazione…")
        }
        if strap.severity == .error {
            return .recoverStrap(label: "Sblocca e riprova fascia")
        }
        if outbox.severity == .error || (outbox.pendingCount > 0 && outbox.backendReachable == false) {
            return .retryUpload(label: "Riprova invio al server")
        }
        return .syncNow(label: "Sincronizza ora")
    }
}

public enum OutboxRunMode: String, Sendable {
    case foreground
    case background
}

public enum ReachabilityGateResult: Equatable, Sendable {
    case reachable(latencyMs: Int?)
    case offline(reason: String)
    case skippedForBackground
}

/// Single-owner coordinator for the `raw_outbox` upload flow.
/// Serializes concurrent foreground/background runs through a FIFO waiter queue (no busy-waiting).
public actor OutboxOwnershipCoordinator {
    private var isActive = false
    private var waiters: [CheckedContinuation<Void, Never>] = []

    public init() {}

    public func runExclusive<T: Sendable>(
        owner: OutboxRunMode,
        work: @Sendable () async throws -> T
    ) async rethrows -> T {
        await acquire()
        defer { release() }
        return try await work()
    }

    public static func evaluateFastGate(
        mode: OutboxRunMode,
        networkSatisfied: Bool,
        probe: @Sendable () async -> (reachable: Bool, latencyMs: Int?, reason: String?)
    ) async -> ReachabilityGateResult {
        switch mode {
        case .background:
            // Never cut a slow Tailscale tunnel from standby before URLSession.background can work.
            return .skippedForBackground
        case .foreground:
            guard networkSatisfied else {
                return .offline(reason: "Rete assente")
            }
            let result = await probe()
            if result.reachable {
                return .reachable(latencyMs: result.latencyMs)
            }
            return .offline(reason: result.reason ?? "Server non raggiungibile")
        }
    }

    private func acquire() async {
        if !isActive {
            isActive = true
            return
        }
        await withCheckedContinuation { (continuation: CheckedContinuation<Void, Never>) in
            waiters.append(continuation)
        }
    }

    private func release() {
        if waiters.isEmpty {
            isActive = false
        } else {
            let next = waiters.removeFirst()
            // Ownership transfers directly; isActive stays true.
            next.resume()
        }
    }
}
