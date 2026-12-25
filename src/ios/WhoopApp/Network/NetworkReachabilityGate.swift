import Foundation
import Network
import WhoopStore

/// Immutable snapshot of the current `NWPath` used by the outbox/metrics rings.
public struct NetworkPathSnapshot: Equatable, Sendable {
    public let isSatisfied: Bool
    public let summary: String
    public let hasTunnel: Bool

    public init(isSatisfied: Bool, summary: String, hasTunnel: Bool) {
        self.isSatisfied = isSatisfied
        self.summary = summary
        self.hasTunnel = hasTunnel
    }

    public static let offline = NetworkPathSnapshot(
        isSatisfied: false,
        summary: "offline",
        hasTunnel: false
    )
}

/// Thread-safe network reachability gate backed by a single `NWPathMonitor`.
///
/// - `currentPath` is a 0 ms, non-blocking, lock-protected snapshot.
/// - `onPathBecameSatisfiedOrTunnelChanged` is debounced by 2.0s so a flapping
///   Wi-Fi/cellular/Tailscale path never triggers a burst of outbox drains.
/// - `probeBackendHealth` performs a fast, non-blocking micro-probe with a 5.0s cache
///   that is invalidated on every `NWPath` change.
final class NetworkReachabilityGate: @unchecked Sendable {
    private struct ProbeResult: Sendable {
        let reachable: Bool
        let latencyMs: Int?
        let reason: String?
    }

    private struct CachedProbe {
        let result: ProbeResult
        let timestamp: TimeInterval
        let generation: UInt64
    }

    private let monitor = NWPathMonitor()
    private let monitorQueue = DispatchQueue(
        label: "\(Bundle.main.bundleIdentifier ?? "com.example.openstrap").netmonitor"
    )
    private let lock = NSLock()
    private let probeSession: URLSession

    private var snapshot: NetworkPathSnapshot
    private var probeCache: CachedProbe?
    private var pathGeneration: UInt64 = 0
    private var debounceWorkItem: DispatchWorkItem?
    private var _onPathBecameSatisfiedOrTunnelChanged: (() -> Void)?

    private let probeCacheTTL: TimeInterval = 5.0
    private let callbackDebounce: TimeInterval = 2.0

    /// Optional callback invoked (debounced by 2.0s) when the path becomes satisfied or the
    /// tunnel interface state changes while satisfied. Called on the monitor queue.
    var onPathBecameSatisfiedOrTunnelChanged: (() -> Void)? {
        get {
            lock.lock()
            defer { lock.unlock() }
            return _onPathBecameSatisfiedOrTunnelChanged
        }
        set {
            lock.lock()
            _onPathBecameSatisfiedOrTunnelChanged = newValue
            lock.unlock()
        }
    }

    /// Thread-safe, 0 ms non-blocking snapshot of the latest network path.
    var currentPath: NetworkPathSnapshot {
        lock.lock()
        defer { lock.unlock() }
        return snapshot
    }

    init() {
        let urlConfig = URLSessionConfiguration.ephemeral
        urlConfig.waitsForConnectivity = false
        urlConfig.timeoutIntervalForRequest = 2.0
        urlConfig.timeoutIntervalForResource = 2.5
        urlConfig.requestCachePolicy = .reloadIgnoringLocalCacheData
        urlConfig.urlCache = nil
        self.probeSession = URLSession(configuration: urlConfig)
        self.snapshot = Self.makeSnapshot(from: monitor.currentPath)

        monitor.pathUpdateHandler = { [weak self] path in
            self?.handlePathUpdate(path)
        }
        monitor.start(queue: monitorQueue)
    }

    deinit {
        debounceWorkItem?.cancel()
        monitor.cancel()
        probeSession.invalidateAndCancel()
    }

    /// Fast micro-probe of `GET /health` with a 5.0s cache invalidated on path changes.
    /// Never throws and returns immediately when the network path is not satisfied.
    func probeBackendHealth(
        config: AppConfig,
        forceRefresh: Bool = false
    ) async -> (reachable: Bool, latencyMs: Int?, reason: String?) {
        let path = currentPath
        guard path.isSatisfied else {
            return (false, nil, "Rete assente")
        }

        let now = Date().timeIntervalSince1970
        var cachedResult: ProbeResult?
        var generation: UInt64 = 0

        lock.lock()
        generation = pathGeneration
        if !forceRefresh,
           let cached = probeCache,
           cached.generation == generation,
           (now - cached.timestamp) < probeCacheTTL {
            cachedResult = cached.result
        }
        lock.unlock()

        if let cachedResult {
            return (cachedResult.reachable, cachedResult.latencyMs, cachedResult.reason)
        }

        guard let baseURL = config.baseURL else {
            let result = ProbeResult(reachable: false, latencyMs: nil, reason: "Backend non configurato")
            storeProbeResult(result, generation: generation)
            return (result.reachable, result.latencyMs, result.reason)
        }

        let url = baseURL.appendingPathComponent("health")
        var request = URLRequest(url: url)
        request.httpMethod = "GET"
        request.timeoutInterval = 2.0
        request.cachePolicy = .reloadIgnoringLocalCacheData
        request.setValue("application/json", forHTTPHeaderField: "Accept")

        let start = CFAbsoluteTimeGetCurrent()
        do {
            let (_, response) = try await probeSession.data(for: request)
            let elapsedMs = Int(((CFAbsoluteTimeGetCurrent() - start) * 1000).rounded())
            guard let http = response as? HTTPURLResponse else {
                let result = ProbeResult(reachable: false, latencyMs: elapsedMs, reason: "Risposta non HTTP")
                storeProbeResult(result, generation: generation)
                return (false, elapsedMs, result.reason)
            }
            if http.statusCode == 200 {
                let result = ProbeResult(reachable: true, latencyMs: elapsedMs, reason: nil)
                storeProbeResult(result, generation: generation)
                return (true, elapsedMs, nil)
            }
            let result = ProbeResult(
                reachable: false,
                latencyMs: elapsedMs,
                reason: "HTTP \(http.statusCode)"
            )
            storeProbeResult(result, generation: generation)
            return (false, elapsedMs, result.reason)
        } catch is CancellationError {
            let result = ProbeResult(reachable: false, latencyMs: nil, reason: "Probe annullato")
            return (false, nil, result.reason)
        } catch {
            let elapsedMs = Int(((CFAbsoluteTimeGetCurrent() - start) * 1000).rounded())
            let result = ProbeResult(
                reachable: false,
                latencyMs: elapsedMs,
                reason: Self.shortReason(for: error)
            )
            storeProbeResult(result, generation: generation)
            return (false, elapsedMs, result.reason)
        }
    }

    // MARK: - Private

    private func storeProbeResult(_ result: ProbeResult, generation: UInt64) {
        lock.lock()
        // Only cache if the path did not change while the probe was in flight.
        if generation == pathGeneration {
            probeCache = CachedProbe(
                result: result,
                timestamp: Date().timeIntervalSince1970,
                generation: generation
            )
        }
        lock.unlock()
    }

    private func handlePathUpdate(_ path: NWPath) {
        let newSnapshot = Self.makeSnapshot(from: path)
        var shouldScheduleCallback = false

        lock.lock()
        let oldSnapshot = snapshot
        snapshot = newSnapshot
        probeCache = nil
        pathGeneration &+= 1

        if newSnapshot.isSatisfied &&
            (!oldSnapshot.isSatisfied || oldSnapshot.hasTunnel != newSnapshot.hasTunnel) {
            shouldScheduleCallback = true
        }

        debounceWorkItem?.cancel()
        debounceWorkItem = nil
        if shouldScheduleCallback {
            let item = DispatchWorkItem { [weak self] in
                self?.fireDebouncedCallback()
            }
            debounceWorkItem = item
            monitorQueue.asyncAfter(deadline: .now() + callbackDebounce, execute: item)
        }
        lock.unlock()
    }

    private func fireDebouncedCallback() {
        lock.lock()
        debounceWorkItem = nil
        let callback = _onPathBecameSatisfiedOrTunnelChanged
        lock.unlock()
        callback?()
    }

    private static func makeSnapshot(from path: NWPath) -> NetworkPathSnapshot {
        let isSatisfied = path.status == .satisfied
        let hasTunnel = path.availableInterfaces.contains { iface in
            let name = iface.name.lowercased()
            return name.hasPrefix("utun") || iface.type == .other
        }

        var parts: [String] = []
        if path.usesInterfaceType(.wifi) {
            parts.append("wifi")
        } else if path.usesInterfaceType(.cellular) {
            parts.append("cellular")
        } else if path.usesInterfaceType(.wiredEthernet) {
            parts.append("wired")
        } else if path.usesInterfaceType(.other) && !hasTunnel {
            parts.append("other")
        }

        if hasTunnel {
            parts.append("utun")
        }

        let summary: String
        if !isSatisfied {
            summary = "offline"
        } else if parts.isEmpty {
            summary = "unknown"
        } else {
            summary = parts.joined(separator: "+")
        }

        return NetworkPathSnapshot(
            isSatisfied: isSatisfied,
            summary: summary,
            hasTunnel: hasTunnel
        )
    }

    private static func shortReason(for error: Error) -> String {
        let nsError = error as NSError
        guard nsError.domain == NSURLErrorDomain else {
            return String(localized: "Server unreachable")
        }
        switch nsError.code {
        case NSURLErrorTimedOut:
            return String(localized: "Server timeout")
        case NSURLErrorCannotConnectToHost, NSURLErrorCannotFindHost, NSURLErrorDNSLookupFailed:
            return "Host non raggiungibile"
        case NSURLErrorNotConnectedToInternet:
            return "Rete assente"
        case NSURLErrorSecureConnectionFailed, NSURLErrorServerCertificateUntrusted:
            return "Errore TLS"
        default:
            return String(localized: "Server unreachable")
        }
    }
}
