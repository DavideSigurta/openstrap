import Combine
import Foundation
import WhoopStore

extension WorkoutCategory {
    /// Localized display label respecting iOS system language (EN base, IT translation).
    var localizedLabel: String {
        switch self {
        case .padel:    return String(localized: "Padel")
        case .strength: return String(localized: "Strength")
        case .cycling:  return String(localized: "Cycling")
        case .walking:  return String(localized: "Walking")
        case .hiit:     return String(localized: "HIIT")
        case .mobility: return String(localized: "Mobility")
        case .other:    return String(localized: "Other")
        case .running:  return String(localized: "Running")
        }
    }
}

/// 100% offline-capable manual workout engine (timer, local HR zone tracking from backend profile HRmax,
/// post-session sRPE/tags/notes & retroactive workout entry persisted in GRDB `manual_workouts` outbox).
@MainActor
final class WorkoutSessionManager: ObservableObject {
    static let quickTags = ["zone2", "outdoor", "indoor", "intervals", "recovery", "fasted", "tired", "peak"]

    @Published var selectedCategory: WorkoutCategory = .padel
    @Published private(set) var hrMax: Double = CachedProfileRecord.defaultHrMax

    @Published private(set) var isActive: Bool = false
    @Published private(set) var isPaused: Bool = false
    @Published private(set) var startDate: Date?
    @Published private(set) var elapsedSeconds: Int = 0
    @Published private(set) var currentHR: Int?
    @Published private(set) var peakHR: Int = 0
    @Published private(set) var hrSamplesSum: Int = 0
    @Published private(set) var hrSamplesCount: Int = 0
    @Published private(set) var zoneSeconds: [Int: Int] = [1: 0, 2: 0, 3: 0, 4: 0, 5: 0]

    // Post-session review state
    @Published var showSaveSheet: Bool = false
    @Published var srpe: Int = 6
    @Published var recoveryProtocol: String = "unknown"
    @Published var selectedTags: Set<String> = []
    @Published var notes: String = ""
    @Published private(set) var pendingEndDate: Date?

    private var timer: Timer?
    private var hrProvider: (() -> Int?)?

    init(store: WhoopStore? = nil, deviceId: String? = nil) {
        let resolvedId = deviceId ?? WhoopBLEManager.defaultDeviceId
        if let store,
           let profile = try? store.loadCachedProfile(deviceId: resolvedId) {
            self.hrMax = profile.effectiveHrMax
        } else {
            self.hrMax = CachedProfileRecord.defaultHrMax
        }
    }

    func syncHrMax(from store: WhoopStore?, deviceId: String? = nil) {
        let resolvedId = deviceId ?? WhoopBLEManager.defaultDeviceId
        let resolved = (try? store?.loadCachedProfile(deviceId: resolvedId))?.effectiveHrMax
            ?? CachedProfileRecord.defaultHrMax
        if hrMax != resolved {
            hrMax = resolved
        }
    }

    func updateHrMax(_ value: Double) {
        let clamped = (value >= 120 && value <= 230) ? value : CachedProfileRecord.defaultHrMax
        if hrMax != clamped {
            hrMax = clamped
        }
    }

    var averageHR: Int? {
        guard hrSamplesCount > 0 else { return nil }
        return Int((Double(hrSamplesSum) / Double(hrSamplesCount)).rounded())
    }

    var pendingWallDurationSeconds: Int {
        guard let start = startDate else { return elapsedSeconds }
        let rawEnd = pendingEndDate ?? Date()
        let end = max(rawEnd, start.addingTimeInterval(1))
        return max(elapsedSeconds, max(1, Int(end.timeIntervalSince1970 - start.timeIntervalSince1970)))
    }

    var pendingPausedSeconds: Int {
        max(0, pendingWallDurationSeconds - elapsedSeconds)
    }

    var currentZone: Int {
        guard let hr = currentHR else { return 0 }
        return Self.zone(forHR: hr, hrMax: hrMax)
    }

    var currentPercentHRMax: Double {
        guard let hr = currentHR, hrMax > 0 else { return 0 }
        return min(1.0, max(0.0, Double(hr) / hrMax))
    }

    /// Standard 5-zone %HRmax bands for local offline UI (50/60/70/80/90%).
    /// Authoritative TRIMP/Strain & Karvonen %HRR are computed server-side in Python (Gate 4).
    static func zone(forHR hr: Int, hrMax: Double) -> Int {
        guard hrMax > 0 else { return 0 }
        let pct = Double(hr) / hrMax
        switch pct {
        case 0.90...: return 5
        case 0.80..<0.90: return 4
        case 0.70..<0.80: return 3
        case 0.60..<0.70: return 2
        case 0.50..<0.60: return 1
        default: return 0
        }
    }

    static func zoneLabel(_ zone: Int) -> String {
        switch zone {
        case 1: return String(localized: "Z1 • Recovery")
        case 2: return String(localized: "Z2 • Aerobic")
        case 3: return String(localized: "Z3 • Tempo")
        case 4: return String(localized: "Z4 • Threshold")
        case 5: return String(localized: "Z5 • Max")
        default: return String(localized: "Rest (<50%)")
        }
    }

    static func srpeDescription(_ value: Int) -> String {
        switch value {
        case 1...2: return String(localized: "Very light")
        case 3...4: return String(localized: "Moderate")
        case 5...6: return String(localized: "Challenging")
        case 7...8: return String(localized: "Very hard")
        case 9...10: return String(localized: "Maximal")
        default: return ""
        }
    }

    func start(hrProvider: @escaping () -> Int?) {
        self.hrProvider = hrProvider
        startDate = Date()
        pendingEndDate = nil
        elapsedSeconds = 0
        peakHR = 0
        hrSamplesSum = 0
        hrSamplesCount = 0
        zoneSeconds = [1: 0, 2: 0, 3: 0, 4: 0, 5: 0]
        srpe = 6
        recoveryProtocol = "unknown"
        selectedTags = []
        notes = ""
        isPaused = false
        isActive = true

        timer?.invalidate()
        timer = Timer.scheduledTimer(withTimeInterval: 1.0, repeats: true) { [weak self] _ in
            Task { @MainActor in
                self?.tick()
            }
        }
    }

    func togglePause() {
        isPaused.toggle()
    }

    func finishAndPromptSave() {
        timer?.invalidate()
        timer = nil
        pendingEndDate = Date()
        isActive = false
        isPaused = false
        showSaveSheet = true
    }

    func discardSession() {
        timer?.invalidate()
        timer = nil
        isActive = false
        isPaused = false
        showSaveSheet = false
        startDate = nil
        pendingEndDate = nil
        recoveryProtocol = "unknown"
    }

    @discardableResult
    func saveToStore(_ store: WhoopStore?, deviceId: String? = nil) -> Bool {
        guard let store, let start = startDate else { return false }
        let resolvedDeviceId = deviceId ?? WhoopBLEManager.defaultDeviceId
        let rawEnd = pendingEndDate ?? Date()
        let minEnd = start.addingTimeInterval(1)
        let end = rawEnd >= minEnd ? rawEnd : minEnd
        let trimmedNotes = notes.trimmingCharacters(in: .whitespacesAndNewlines)
        let wallDurationS = max(1, Int(end.timeIntervalSince1970 - start.timeIntervalSince1970))
        let activeDurationS = max(1, min(elapsedSeconds, wallDurationS))
        let tzOffsetMin = TimeZone.current.secondsFromGMT() / 60

        do {
            let record = try ManualWorkoutRecord(
                deviceId: resolvedDeviceId,
                category: selectedCategory.rawValue,
                startTs: start.timeIntervalSince1970,
                endTs: end.timeIntervalSince1970,
                srpe: srpe,
                tags: Array(selectedTags).sorted(),
                notes: trimmedNotes.isEmpty ? nil : trimmedNotes,
                hrmaxUsed: hrMax,
                tzOffsetMin: tzOffsetMin,
                recoveryProtocol: recoveryProtocol,
                activeDurationS: activeDurationS
            )
            try store.upsertManualWorkout(record)
            showSaveSheet = false
            startDate = nil
            pendingEndDate = nil
            recoveryProtocol = "unknown"
            return true
        } catch {
            return false
        }
    }

    /// Persists a retroactive workout (e.g. Hevy weight session) offline-safely into GRDB `manual_workouts` outbox.
    /// `srpe` is strictly optional.
    @discardableResult
    func saveRetroactiveWorkout(
        store: WhoopStore?,
        deviceId: String? = nil,
        category: WorkoutCategory,
        startDate: Date,
        endDate: Date,
        srpe: Int?,
        tags: [String],
        notes: String?
    ) -> Bool {
        guard let store, endDate > startDate else { return false }
        let resolvedDeviceId = deviceId ?? WhoopBLEManager.defaultDeviceId
        let trimmedNotes = notes?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        let wallDurationS = max(1, Int(endDate.timeIntervalSince1970 - startDate.timeIntervalSince1970))
        let tzOffsetMin = TimeZone.current.secondsFromGMT() / 60

        do {
            let record = try ManualWorkoutRecord(
                deviceId: resolvedDeviceId,
                category: category.rawValue,
                startTs: startDate.timeIntervalSince1970,
                endTs: endDate.timeIntervalSince1970,
                srpe: srpe,
                tags: tags.sorted(),
                notes: trimmedNotes.isEmpty ? nil : trimmedNotes,
                hrmaxUsed: hrMax,
                tzOffsetMin: tzOffsetMin,
                recoveryProtocol: "unknown",
                activeDurationS: wallDurationS
            )
            try store.upsertManualWorkout(record)
            return true
        } catch {
            return false
        }
    }

    func formattedElapsed() -> String {
        Self.formatDuration(elapsedSeconds)
    }

    static func formatDuration(_ totalSeconds: Int) -> String {
        let clamped = max(0, totalSeconds)
        let h = clamped / 3600
        let m = (clamped % 3600) / 60
        let s = clamped % 60
        if h > 0 {
            return String(format: "%d:%02d:%02d", h, m, s)
        }
        return String(format: "%02d:%02d", m, s)
    }

    private func tick() {
        guard isActive, !isPaused else { return }
        elapsedSeconds += 1
        if let hr = hrProvider?(), hr > 25 && hr < 240 {
            currentHR = hr
            hrSamplesSum += hr
            hrSamplesCount += 1
            if hr > peakHR { peakHR = hr }
            let z = Self.zone(forHR: hr, hrMax: hrMax)
            if z >= 1 && z <= 5 {
                zoneSeconds[z, default: 0] += 1
            }
        }
    }
}
