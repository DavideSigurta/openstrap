import Foundation

/// Strict FIFO queue for `.withResponse` writes to the `cmdWriteChar` (61080002) characteristic.
/// Owns the single-write-in-flight invariant and a safety timeout so a lost CoreBluetooth callback
/// can never leave the queue deadlocked. CoreBluetooth-free for unit testing.
@MainActor
public final class GattCommandQueue {
    public struct QueuedWrite: Sendable {
        public let data: Data
        public let label: String
        public let timeoutSec: TimeInterval?

        public init(data: Data, label: String, timeoutSec: TimeInterval? = nil) {
            self.data = data
            self.label = label
            self.timeoutSec = timeoutSec
        }
    }

    public private(set) var hasWriteInFlight: Bool = false

    public var pendingCount: Int { pending.count }

    public var totalQueueDepth: Int { pending.count + (hasWriteInFlight ? 1 : 0) }

    private let safetyTimeoutSec: TimeInterval
    private let onDispatch: (QueuedWrite) -> Void
    private let onSafetyTimeout: ((QueuedWrite) -> Void)?

    private var pending: [QueuedWrite] = []
    private var current: QueuedWrite?
    private var safetyTimerTask: Task<Void, Never>?

    public init(
        safetyTimeoutSec: TimeInterval = 4.5,
        onDispatch: @escaping (QueuedWrite) -> Void,
        onSafetyTimeout: ((QueuedWrite) -> Void)? = nil
    ) {
        self.safetyTimeoutSec = safetyTimeoutSec
        self.onDispatch = onDispatch
        self.onSafetyTimeout = onSafetyTimeout
    }

    public func enqueue(_ data: Data, label: String, timeoutSec: TimeInterval? = nil) {
        let item = QueuedWrite(data: data, label: label, timeoutSec: timeoutSec)
        if !hasWriteInFlight {
            hasWriteInFlight = true
            current = item
            startSafetyTimer(for: item)
            onDispatch(item)
        } else {
            pending.append(item)
        }
    }

    /// Marks an external write (e.g. the first `getHelloHarvard` before `isBonded`) as in flight.
    public func markExternalWriteInFlight(label: String, timeoutSec: TimeInterval? = nil) {
        cancelSafetyTimer()
        hasWriteInFlight = true
        let item = QueuedWrite(data: Data(), label: label, timeoutSec: timeoutSec)
        current = item
        startSafetyTimer(for: item)
    }

    public func handleWriteCompleted(error: Error? = nil) {
        cancelSafetyTimer()
        if pending.isEmpty {
            current = nil
            hasWriteInFlight = false
        } else {
            let next = pending.removeFirst()
            hasWriteInFlight = true
            current = next
            startSafetyTimer(for: next)
            onDispatch(next)
        }
    }

    public func reset() {
        cancelSafetyTimer()
        pending.removeAll()
        current = nil
        hasWriteInFlight = false
    }

    private func startSafetyTimer(for item: QueuedWrite) {
        cancelSafetyTimer()
        let timeout = max(0, item.timeoutSec ?? safetyTimeoutSec)
        safetyTimerTask = Task { @MainActor [weak self] in
            let nanos = UInt64(timeout * 1_000_000_000)
            if nanos > 0 {
                try? await Task.sleep(nanoseconds: nanos)
            }
            guard !Task.isCancelled, let self, self.hasWriteInFlight else { return }
            self.safetyTimerTask = nil
            self.onSafetyTimeout?(item)
            // Release the slot and advance the FIFO so the queue can never deadlock.
            self.handleWriteCompleted(error: nil)
        }
    }

    private func cancelSafetyTimer() {
        safetyTimerTask?.cancel()
        safetyTimerTask = nil
    }
}
