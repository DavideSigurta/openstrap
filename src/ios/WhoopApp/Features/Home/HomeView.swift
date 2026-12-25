import SwiftUI
import UIKit
import WhoopStore

/// OpenStrap daily overview (`Today` — Tab 0):
/// - 3 side-by-side biometric rings (`Sleep · Recovery · Strain`)
/// - 2 compact cards: `Health` (live HR) and `Steps & Calories`
/// - `My Day`: strictly filtered to sleep & workouts of the selected day using `WhoopActivityRow`
/// - Honest wrist data timestamp (`Wrist data: HH:mm`) + unified pull-to-refresh `syncAll(trigger: .pullToRefresh)`
struct HomeView: View {
    @ObservedObject var ble: WhoopBLEManager
    @ObservedObject var workout: WorkoutSessionManager
    let selectedDay: String
    let onSelectDay: (DailyMetricPayload) -> Void
    let onOpenWorkoutTab: () -> Void
    let onOpenHealthTab: () -> Void
    let onOpenSleepTab: () -> Void

    @State private var workoutPendingDeletion: ManualWorkoutRecord?
    @State private var selectedWorkoutDetail: WorkoutDetailItem?

    private var displayedDay: DailyMetricPayload? {
        ble.cachedDays.first(where: { $0.day == selectedDay })
    }

    private var activeDayKey: String {
        selectedDay
    }

    var body: some View {
        ZStack {
            WhoopCanvasBackground()

            ScrollView(showsIndicators: false) {
                VStack(alignment: .leading, spacing: WH.Space.s4) {
                    coreRingsSection(day: displayedDay)
                    compactSummaryRow(day: displayedDay)
                    myDaySection(day: displayedDay)
                    last7DaysSection
                    syncFooterStrip
                }
                .padding(.horizontal, WH.Space.s4)
                .padding(.top, WH.Space.s3)
                .padding(.bottom, 44)
            }
            .refreshable {
                await ble.syncAll(trigger: .pullToRefresh)
            }
        }
        .confirmationDialog(
            "Delete this activity?",
            isPresented: Binding(
                get: { workoutPendingDeletion != nil },
                set: { if !$0 { workoutPendingDeletion = nil } }
            ),
            titleVisibility: .visible
        ) {
            if let wk = workoutPendingDeletion {
                Button("Delete activity", role: .destructive) {
                    ble.deleteManualWorkout(workoutId: wk.workoutId)
                    workoutPendingDeletion = nil
                }
            }
            Button("Cancel", role: .cancel) {
                workoutPendingDeletion = nil
            }
        } message: {
            Text("This activity will be permanently removed on the next sync.")
        }
        .navigationDestination(
            isPresented: Binding(
                get: { selectedWorkoutDetail != nil },
                set: { if !$0 { selectedWorkoutDetail = nil } }
            )
        ) {
            if let detailItem = selectedWorkoutDetail {
                WorkoutDetailView(
                    ble: ble,
                    item: detailItem,
                    onDelete: {
                        ble.deleteManualWorkout(workoutId: detailItem.workoutId)
                    }
                )
            }
        }
        .task(id: ble.lastMetricsSyncAt) {
            await ble.refreshBaselines(limit: 30)
        }
        .toolbar(.hidden, for: .navigationBar)
    }

    // MARK: - 3 Biometric Rings (Sleep · Recovery · Strain)

    private func coreRingsSection(day: DailyMetricPayload?) -> some View {
        let isCalibrating = day.map {
            ($0.calibrating || $0.confidence == "calibrating") && $0.recovery == nil
        } ?? false

        let sleepPct = day?.sleepPerformancePct
        let sleepSubtitle = Self.formatDurationHM(day?.totalSleepMin)

        let recoveryValueText: String
        let recoveryProgress: Double
        let recoveryColor: Color
        if let rec = day?.recovery, !isCalibrating {
            recoveryValueText = "\(Int(rec.rounded()))%"
            recoveryProgress = rec / 100.0
            recoveryColor = WH.Color.recoveryColor(forBand: day?.recoveryBand, percent: rec)
        } else {
            recoveryValueText = "--%"
            recoveryProgress = 0
            recoveryColor = WH.Color.calibratingSlate
        }

        let strain = day?.strain

        return VStack(alignment: .leading, spacing: WH.Space.s3) {
            HStack(alignment: .top, spacing: WH.Space.s2) {
                Button {
                    onOpenSleepTab()
                } label: {
                    MetricRing(
                        title: String(localized: "Sleep"),
                        valueText: sleepPct.map { "\(Int($0.rounded()))%" } ?? "--%",
                        subtitle: sleepSubtitle,
                        progress: (sleepPct ?? 0) / 100.0,
                        accentColor: WH.Color.pillarSleep,
                        size: 98,
                        strokeWidth: WH.Ring.strokeWidth,
                        ringSlotHeight: 112
                    )
                    .frame(maxWidth: .infinity)
                }
                .buttonStyle(.plain)

                Button {
                    onOpenHealthTab()
                } label: {
                    MetricRing(
                        title: String(localized: "Recovery"),
                        valueText: recoveryValueText,
                        subtitle: day?.baselineStale == true ? String(localized: "Stale") : nil,
                        progress: recoveryProgress,
                        accentColor: recoveryColor,
                        size: 112,
                        strokeWidth: WH.Ring.strokeWidth,
                        isCalibrating: isCalibrating,
                        ringSlotHeight: 112
                    )
                    .frame(maxWidth: .infinity)
                }
                .buttonStyle(.plain)

                Button {
                    onOpenWorkoutTab()
                } label: {
                    MetricRing(
                        title: String(localized: "Strain"),
                        valueText: strain.map { String(format: "%.1f", $0) } ?? "--",
                        subtitle: nil,
                        progress: min(1.0, (strain ?? 0) / 21.0),
                        accentColor: WH.Color.pillarStrain,
                        size: 98,
                        strokeWidth: WH.Ring.strokeWidth,
                        badgeText: (day?.provisional == true) ? String(localized: "LIVE") : nil,
                        ringSlotHeight: 112
                    )
                    .frame(maxWidth: .infinity)
                }
                .buttonStyle(.plain)
            }
            .padding(.top, WH.Space.s1)

            if isCalibrating {
                HStack(spacing: WH.Space.s2) {
                    Image(systemName: "waveform.path.ecg")
                        .font(.caption)
                        .foregroundStyle(WH.Color.calibratingSlate)
                    Text("Calibrating HRV baseline (< 4 valid nights)")
                        .font(WH.Font.caption)
                        .foregroundStyle(WH.Color.textSecondary)
                }
                .padding(.horizontal, WH.Space.s3)
                .padding(.vertical, WH.Space.s2)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(WH.Color.bgSurfaceElevated, in: RoundedRectangle(cornerRadius: WH.Radius.chip, style: .continuous))
                .overlay(
                    RoundedRectangle(cornerRadius: WH.Radius.chip, style: .continuous)
                        .stroke(WH.Color.borderSubtle, lineWidth: 1)
                )
            } else if day == nil {
                Text("Pull down to sync data from your strap.")
                    .font(WH.Font.caption)
                    .foregroundStyle(WH.Color.textSecondary)
                    .frame(maxWidth: .infinity, alignment: .center)
            }
        }
        .whCard()
    }

    // MARK: - 2 Compact Cards (Health + Steps & Calories)

    private func compactSummaryRow(day: DailyMetricPayload?) -> some View {
        HStack(alignment: .top, spacing: WH.Space.s3) {
            Button {
                onOpenHealthTab()
            } label: {
                LiveHeartRateCard(
                    telemetry: ble.telemetry,
                    avgHrv: day?.avgHrv,
                    restingHr: day?.restingHr
                )
            }
            .buttonStyle(.plain)
            .frame(maxWidth: .infinity)

            stepsCaloriesCompactCard(day: day)
                .frame(maxWidth: .infinity)
        }
    }

    private func stepsCaloriesCompactCard(day: DailyMetricPayload?) -> some View {
        let stepsText = day?.hybridSteps.map { Self.formatInteger($0) } ?? "--"
        let kcalText = day?.caloriesKcal.map { "\(Self.formatInteger(Int($0.rounded())))" } ?? "--"
        let isProvisional = day?.provisional == true

        return VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 4) {
                Text("STEPS & CALORIES")
                    .whoopSectionLabel()
                    .lineLimit(1)
                    .minimumScaleFactor(0.85)
                Spacer(minLength: 2)
                if isProvisional {
                    Circle()
                        .fill(WH.Color.pillarStrain)
                        .frame(width: 6, height: 6)
                }
            }

            VStack(alignment: .leading, spacing: 6) {
                HStack(alignment: .firstTextBaseline, spacing: 5) {
                    Text(stepsText)
                        .font(WH.Font.numeric(20, bold: true))
                        .foregroundStyle(WH.Color.textPrimary)
                        .lineLimit(1)
                        .minimumScaleFactor(0.8)
                    Text("steps")
                        .font(WH.Font.caption)
                        .foregroundStyle(WH.Color.textSecondary)
                }

                HStack(alignment: .firstTextBaseline, spacing: 5) {
                    Text(kcalText)
                        .font(WH.Font.numeric(16, bold: true))
                        .foregroundStyle(WH.Color.textPrimary)
                        .lineLimit(1)
                        .minimumScaleFactor(0.8)
                    Text("kcal")
                        .font(WH.Font.caption)
                        .foregroundStyle(WH.Color.textSecondary)
                }
            }

            Spacer(minLength: 0)

            Text(isProvisional ? "Partial • today" : "Daily total")
                .font(WH.Font.sans(10, weight: .medium))
                .foregroundStyle(WH.Color.textTertiary)
        }
        .frame(maxWidth: .infinity, minHeight: 112, alignment: .leading)
        .whCard()
    }

    // MARK: - La mia giornata (Strictly Filtered to Selected Day)

    private struct DayWorkoutItem: Identifiable {
        let id: String
        let category: WorkoutCategory
        let startTs: TimeInterval
        let endTs: TimeInterval
        let strain: Double?
        let srpe: Int?
        let avgHr: Double?
        let localRecord: ManualWorkoutRecord?
        let serverSummary: DailyWorkoutSummaryPayload?
    }

    private func workoutsForSelectedDay(day: DailyMetricPayload?) -> [DayWorkoutItem] {
        let targetDay = activeDayKey
        var items: [DayWorkoutItem] = []
        var seenIds = Set<String>()
        let localLookup = Dictionary(uniqueKeysWithValues: ble.recentWorkouts.map { ($0.workoutId, $0) })

        if let day {
            for wk in day.workouts {
                guard !seenIds.contains(wk.workoutId) else { continue }
                let start = BackendClient.parseISO8601(wk.startTs) ?? localLookup[wk.workoutId]?.startTs ?? 0
                let end = BackendClient.parseISO8601(wk.endTs) ?? localLookup[wk.workoutId]?.endTs ?? start
                items.append(
                    DayWorkoutItem(
                        id: wk.workoutId,
                        category: WorkoutCategory(rawOrLegacy: wk.category),
                        startTs: start,
                        endTs: end,
                        strain: wk.strain ?? localLookup[wk.workoutId]?.strain,
                        srpe: wk.srpe ?? localLookup[wk.workoutId]?.srpe,
                        avgHr: wk.avgHr ?? localLookup[wk.workoutId]?.avgHr,
                        localRecord: localLookup[wk.workoutId],
                        serverSummary: wk
                    )
                )
                seenIds.insert(wk.workoutId)
            }
        }

        // Include unsynced or freshly logged local workouts whose local calendar date matches targetDay
        for local in ble.recentWorkouts where !seenIds.contains(local.workoutId) {
            let localDayKey = Self.dayString(from: Date(timeIntervalSince1970: local.startTs))
            guard localDayKey == targetDay else { continue }
            items.append(
                DayWorkoutItem(
                    id: local.workoutId,
                    category: WorkoutCategory(rawOrLegacy: local.category),
                    startTs: local.startTs,
                    endTs: local.endTs,
                    strain: local.strain,
                    srpe: local.srpe,
                    avgHr: local.avgHr,
                    localRecord: local,
                    serverSummary: nil
                )
            )
            seenIds.insert(local.workoutId)
        }

        return items.sorted { $0.startTs > $1.startTs }
    }

    private func myDaySection(day: DailyMetricPayload?) -> some View {
        let dayWorkouts = workoutsForSelectedDay(day: day)
        let sleepSessions = day?.sleepSessions ?? []
        let hasFallbackSleep = sleepSessions.isEmpty && (day?.totalSleepMin ?? 0) > 0

        return VStack(alignment: .leading, spacing: WH.Space.s3) {
            HStack {
                Text("MY DAY")
                    .whoopSectionLabel()
                Spacer()
                Button {
                    onOpenWorkoutTab()
                } label: {
                    Image(systemName: "plus")
                        .font(.system(size: 12, weight: .bold))
                        .foregroundStyle(WH.Color.pillarStrain)
                        .frame(width: 28, height: 28)
                        .background(WH.Color.pillarStrain.opacity(0.12), in: Circle())
                        .overlay(Circle().stroke(WH.Color.pillarStrain.opacity(0.28), lineWidth: 1))
                }
                .buttonStyle(.plain)
                .accessibilityLabel("Open Workouts")
            }

            if sleepSessions.isEmpty && !hasFallbackSleep && dayWorkouts.isEmpty {
                VStack(alignment: .leading, spacing: 6) {
                    Text("No activities for this day")
                        .font(WH.Font.bodySemibold)
                        .foregroundStyle(WH.Color.textPrimary)
                    Text("Sleep and workouts recorded on this date will appear here.")
                        .font(WH.Font.caption)
                        .foregroundStyle(WH.Color.textSecondary)
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .whCard()
            } else {
                // Sleep rows for selected day (#7BA1BB)
                ForEach(sleepSessions) { session in
                    let durationText = Self.formatDurationHM(session.tstMin) ?? "--"
                    let effText = session.efficiency.map { String(format: String(localized: "Efficiency %d%%"), Int($0.rounded())) }
                    Button {
                        onOpenSleepTab()
                    } label: {
                        WhoopActivityRow(
                            accentColor: WH.Color.pillarSleep,
                            icon: session.isNap ? "powersleep" : "moon.fill",
                            badgeText: durationText,
                            title: session.isNap ? String(localized: "Nap") : String(localized: "Sleep"),
                            subtitle: effText,
                            timeRange: Self.formatTimeRange(startISO: session.startTs, endISO: session.endTs),
                            secondaryTag: day?.sleepPerformancePct.map { String(format: String(localized: "%d%% perf."), Int($0.rounded())) }
                        )
                    }
                    .buttonStyle(.plain)
                }

                if hasFallbackSleep, let day {
                    let durationText = Self.formatDurationHM(day.totalSleepMin) ?? "--"
                    let effText = day.efficiency.map { String(format: String(localized: "Efficiency %d%%"), Int($0.rounded())) }
                    Button {
                        onOpenSleepTab()
                    } label: {
                        WhoopActivityRow(
                            accentColor: WH.Color.pillarSleep,
                            icon: "moon.fill",
                            badgeText: durationText,
                            title: String(localized: "Sleep"),
                            subtitle: effText,
                            timeRange: Self.formatTimeRange(startISO: day.sleepStart, endISO: day.sleepEnd),
                            secondaryTag: day.sleepPerformancePct.map { String(format: String(localized: "%d%% perf."), Int($0.rounded())) }
                        )
                    }
                    .buttonStyle(.plain)
                }

                // Workout rows strictly for selected day (#0093E7)
                ForEach(dayWorkouts) { item in
                    let badge = item.strain.map { String(format: "%.1f", $0) }
                        ?? item.srpe.map { "RPE \($0)" }
                        ?? Self.formatShortDuration(seconds: max(60, Int(item.endTs - item.startTs)))
                    let subtitleParts: [String] = [
                        item.avgHr.map { String(format: String(localized: "Avg HR %d bpm"), Int($0.rounded())) },
                        item.srpe.map { "sRPE \($0)" },
                    ].compactMap { $0 }

                    Button {
                        if let server = item.serverSummary {
                            selectedWorkoutDetail = WorkoutDetailItem(
                                serverSummary: server,
                                localRecord: item.localRecord
                            )
                        } else if let local = item.localRecord {
                            selectedWorkoutDetail = WorkoutDetailItem(
                                workout: local,
                                serverSummary: nil
                            )
                        }
                    } label: {
                        WhoopActivityRow(
                            accentColor: WH.Color.pillarStrain,
                            icon: item.category.icon,
                            badgeText: badge,
                            title: item.category.localizedLabel,
                            subtitle: subtitleParts.isEmpty ? Self.formatShortDuration(seconds: max(60, Int(item.endTs - item.startTs))) : subtitleParts.joined(separator: " • "),
                            timeRange: Self.formatTimeRange(startTs: item.startTs, endTs: item.endTs),
                            secondaryTag: item.localRecord?.syncedAt == nil && item.localRecord != nil ? String(localized: "Pending") : nil
                        )
                    }
                    .buttonStyle(.plain)
                    .contextMenu {
                        if let local = item.localRecord {
                            Button(role: .destructive) {
                                workoutPendingDeletion = local
                            } label: {
                                Label("Delete activity", systemImage: "trash")
                            }
                        }
                    }
                }
            }
        }
    }

    // MARK: - LAST 7 DAYS (Compact Weekly Strip)

    private var last7DaysSection: some View {
        let recentDays = Array(ble.cachedDays.prefix(7).reversed())

        let sleepValues = recentDays.compactMap(\.totalSleepMin).filter { $0 > 0 }
        let strainValues = recentDays.compactMap(\.strain)

        let avgSleepText = sleepValues.isEmpty
            ? "--"
            : (Self.formatDurationHM(sleepValues.reduce(0, +) / Double(sleepValues.count)) ?? "--")
        let avgStrainText = strainValues.isEmpty
            ? "--"
            : String(format: "%.1f", strainValues.reduce(0, +) / Double(strainValues.count))

        return VStack(alignment: .leading, spacing: WH.Space.s3) {
            Text("LAST 7 DAYS")
                .whoopSectionLabel()

            if recentDays.isEmpty {
                Text("No recent data available")
                    .font(WH.Font.caption)
                    .foregroundStyle(WH.Color.textSecondary)
                    .frame(maxWidth: .infinity, alignment: .center)
            } else {
                HStack(alignment: .top, spacing: WH.Space.s2) {
                    ForEach(recentDays) { day in
                        Button {
                            UIImpactFeedbackGenerator(style: .light).impactOccurred()
                            onSelectDay(day)
                        } label: {
                            last7DayColumn(day: day, isSelected: day.day == selectedDay)
                        }
                        .buttonStyle(.plain)
                        .accessibilityLabel(String(format: String(localized: "Select %@ %@"), Self.formatWeekdayLetter(day.day), day.day))
                    }
                }

                Rectangle()
                    .fill(WH.Color.borderSubtle)
                    .frame(height: 1)

                HStack(spacing: 4) {
                    Text("7d Avg")
                        .font(WH.Font.sans(WH.Font.sizeCaption, weight: .semibold))
                        .foregroundStyle(WH.Color.textSecondary)
                    Text("·")
                        .font(WH.Font.sans(WH.Font.sizeCaption, weight: .regular))
                        .foregroundStyle(WH.Color.textTertiary)
                    Text("Sleep")
                        .font(WH.Font.sans(WH.Font.sizeCaption, weight: .medium))
                        .foregroundStyle(WH.Color.textSecondary)
                    Text(avgSleepText)
                        .font(WH.Font.numeric(12, bold: true))
                        .foregroundStyle(WH.Color.textPrimary)
                    Text("·")
                        .font(WH.Font.sans(WH.Font.sizeCaption, weight: .regular))
                        .foregroundStyle(WH.Color.textTertiary)
                    Text("Strain")
                        .font(WH.Font.sans(WH.Font.sizeCaption, weight: .medium))
                        .foregroundStyle(WH.Color.textSecondary)
                    Text(avgStrainText)
                        .font(WH.Font.numeric(12, bold: true))
                        .foregroundStyle(WH.Color.textPrimary)
                }
                .lineLimit(1)
                .minimumScaleFactor(0.8)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .whCard()
        .compositingGroup()
        .transaction { $0.animation = nil }
    }

    private func last7DayColumn(day: DailyMetricPayload, isSelected: Bool) -> some View {
        let isCalibrating = (day.calibrating || day.confidence == "calibrating") && day.recovery == nil
        let recovery = (day.recovery == nil || day.calibrating || day.confidence == "calibrating") ? nil : day.recovery
        let isMissing = recovery == nil
        let ringColor = recovery.map { WH.Color.recoveryColor(for: $0) } ?? WH.Color.calibratingSlate
        let progress = min(1.0, max(0.0, (recovery ?? 0) / 100.0))
        let valueText = recovery.map { "\(Int($0.rounded()))" } ?? "--"

        return VStack(spacing: 6) {
            Text(Self.formatWeekdayLetter(day.day))
                .font(WH.Font.sans(10, weight: .semibold))
                .tracking(WH.Tracking.label)
                .foregroundStyle(isSelected ? WH.Color.textPrimary : WH.Color.textTertiary)

            ZStack {
                Circle()
                    .stroke(
                        isCalibrating ? WH.Color.calibratingSlate.opacity(0.35) : WH.Color.ringTrack,
                        lineWidth: 3
                    )

                if progress > 0 {
                    MiniRingArc(progress: progress)
                        .stroke(
                            ringColor,
                            style: StrokeStyle(lineWidth: 3, lineCap: .round)
                        )
                }

                Text(valueText)
                    .font(WH.Font.numeric(10, bold: true))
                    .foregroundStyle(isMissing ? WH.Color.textSecondary : WH.Color.textPrimary)
                    .minimumScaleFactor(0.7)
                    .lineLimit(1)
            }
            .frame(width: 31, height: 31)
        }
        .frame(maxWidth: .infinity)
        .padding(.vertical, 7)
        .background(
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .fill(isSelected ? WH.Color.bgSurfaceElevated : Color.clear)
        )
        .overlay(
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .stroke(isSelected ? WH.Color.textPrimary.opacity(0.55) : Color.clear, lineWidth: 1)
        )
    }

    private static let weekdayFormatter: DateFormatter = {
        var calendar = Calendar(identifier: .gregorian)
        calendar.locale = Locale.autoupdatingCurrent
        calendar.timeZone = .current
        let formatter = DateFormatter()
        formatter.calendar = calendar
        formatter.locale = Locale.autoupdatingCurrent
        formatter.timeZone = .current
        formatter.dateFormat = "EEEEE"
        return formatter
    }()

    @MainActor
    private static func formatWeekdayLetter(_ dayString: String) -> String {
        guard let date = WH.Format.dayYMD.date(from: dayString) else { return "-" }
        return weekdayFormatter.string(from: date).uppercased()
    }

    // MARK: - Single Human Sync Timestamp Footer

    private var syncFooterStrip: some View {
        SyncFooterStrip(
            telemetry: ble.telemetry,
            lastWristDataAt: ble.lastWristDataAt,
            onManualSync: {
                Task {
                    await ble.syncAll(trigger: .manualButton)
                }
            },
            onContextualAction: {
                Task {
                    await ble.performContextualSyncAction()
                }
            }
        )
    }

    // MARK: - Formatting Helpers

    @MainActor
    private static func dayString(from date: Date) -> String {
        WH.Format.dayYMD.string(from: date)
    }

    private static func formatDurationHM(_ minutes: Double?) -> String? {
        guard let minutes, minutes > 0 else { return nil }
        let total = Int(minutes.rounded())
        let h = total / 60
        let m = total % 60
        return h > 0 ? "\(h)h \(m)m" : "\(m)m"
    }

    private static func formatShortDuration(seconds: Int) -> String {
        let mins = max(1, seconds / 60)
        if mins >= 60 {
            return "\(mins / 60)h \(mins % 60)m"
        }
        return "\(mins) min"
    }

    @MainActor
    private static func formatInteger(_ value: Int) -> String {
        WH.Format.integer.string(from: NSNumber(value: value)) ?? "\(value)"
    }

    @MainActor
    private static func formatTimeRange(startISO: String?, endISO: String?) -> String {
        guard let startISO, let endISO,
              let s = BackendClient.parseISO8601(startISO),
              let e = BackendClient.parseISO8601(endISO) else {
            return "--:--"
        }
        return formatTimeRange(startTs: s, endTs: e)
    }

    @MainActor
    private static func formatTimeRange(startTs: TimeInterval, endTs: TimeInterval) -> String {
        let s = WH.Format.italianTimeHHmm.string(from: Date(timeIntervalSince1970: startTs))
        let e = WH.Format.italianTimeHHmm.string(from: Date(timeIntervalSince1970: endTs))
        return "\(s)–\(e)"
    }
}

// MARK: - Isolated Leaf Subviews & Shapes

/// Flat arc shape starting at 12 o'clock (-90°) without `.rotationEffect`,
/// preventing CoreAnimation from promoting a separate transformed sublayer on day switch.
private struct MiniRingArc: Shape {
    let progress: Double

    func path(in rect: CGRect) -> Path {
        var path = Path()
        let clamped = min(1.0, max(0.0, progress))
        guard clamped > 0 else { return path }
        let center = CGPoint(x: rect.midX, y: rect.midY)
        let radius = min(rect.width, rect.height) / 2
        path.addArc(
            center: center,
            radius: radius,
            startAngle: .degrees(-90),
            endAngle: .degrees(-90 + 360 * clamped),
            clockwise: false
        )
        return path
    }
}

/// Isolated leaf card for live HR (`Salute`).
/// Observes `LiveTelemetryStore` directly so only this compact card redraws on live HR ticks.
private struct LiveHeartRateCard: View {
    @ObservedObject var telemetry: LiveTelemetryStore
    let avgHrv: Double?
    let restingHr: Double?

    var body: some View {
        let rawHr = telemetry.isConnected ? telemetry.snapshot.heartRate : nil
        let liveHr = (rawHr ?? 0) > 0 ? rawHr : nil
        let isStreaming = liveHr != nil
        let hrvText = avgHrv.map { "\(Int($0.rounded())) ms" } ?? "--"
        let rhrText = restingHr.map { "\(Int($0.rounded())) bpm" } ?? "--"

        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 4) {
                Text("HEALTH")
                    .whoopSectionLabel()
                Spacer()
                Image(systemName: "chevron.right")
                    .font(.system(size: 10, weight: .semibold))
                    .foregroundStyle(WH.Color.textTertiary)
            }

            HStack(alignment: .firstTextBaseline, spacing: 6) {
                Image(systemName: isStreaming ? "heart.fill" : "heart")
                    .font(.system(size: 12, weight: .semibold))
                    .foregroundStyle(isStreaming ? WH.Color.recoveryLow : WH.Color.textTertiary)
                Text(liveHr.map { "\($0)" } ?? "--")
                    .font(WH.Font.numeric(22, bold: true))
                    .foregroundStyle(isStreaming ? WH.Color.textPrimary : WH.Color.textTertiary)
                    .lineLimit(1)
                    .minimumScaleFactor(0.8)
                Text("bpm")
                    .font(WH.Font.caption)
                    .foregroundStyle(WH.Color.textSecondary)
            }

            Spacer(minLength: 0)

            if isStreaming {
                Text("HRV \(hrvText) · RHR \(rhrText)")
                    .font(WH.Font.sans(10.5, weight: .medium))
                    .foregroundStyle(WH.Color.textTertiary)
                    .lineLimit(1)
                    .minimumScaleFactor(0.8)
            } else {
                Text("Strap not connected")
                    .font(WH.Font.sans(10.5, weight: .medium))
                    .foregroundStyle(WH.Color.textTertiary)
                    .lineLimit(1)
            }
        }
        .frame(maxWidth: .infinity, minHeight: 112, alignment: .leading)
        .whCard()
    }
}

/// Isolated leaf footer for sync progress, catch-up window status, offline outbox pending state,
/// honest wrist data timestamp (`Wrist data: HH:mm`), and manual refresh CTA.
/// Observes `LiveTelemetryStore` directly so `HomeView.body` stays immune to sync progress ticks.
private struct SyncFooterStrip: View {
    @ObservedObject var telemetry: LiveTelemetryStore
    let lastWristDataAt: Date?
    let onManualSync: () -> Void
    let onContextualAction: () -> Void

    private var activeSyncPhaseLabel: String? {
        guard telemetry.isSyncing || telemetry.snapshot.isBackfilling else { return nil }
        switch telemetry.syncStatusPhase {
        case .readingStrap:
            return telemetry.catchUpProgressLabel ?? String(localized: "Reading from strap...")
        case .uploading:
            return String(localized: "Uploading data...")
        case .recomputing:
            return String(localized: "Updating metrics...")
        case .idle, .offlineSavedOnPhone:
            if telemetry.snapshot.isBackfilling {
                return telemetry.catchUpProgressLabel ?? String(localized: "Reading from strap...")
            }
            return String(localized: "Uploading data...")
        }
    }

    private var isOfflinePending: Bool {
        if telemetry.pendingOutboxCount > 0 { return true }
        if case .offlineSavedOnPhone(let pending) = telemetry.syncStatusPhase, pending > 0 {
            return true
        }
        return false
    }

    private var localizedWristStatus: String {
        let raw = WhoopBLEManager.formatWristDataStatus(lastWristDataAt)
            .replacingOccurrences(of: "Dati polso: ", with: "")
        return String(format: String(localized: "Wrist data: %@"), raw)
    }

    private var humanSyncStatusText: String {
        if let active = activeSyncPhaseLabel {
            return telemetry.catchUpProgressLabel ?? active
        }
        if telemetry.chainSnapshot.strap.severity == .error || telemetry.chainSnapshot.strap.severity == .warning {
            return telemetry.chainSnapshot.strap.summary
        }

        let pending: Int
        if case .offlineSavedOnPhone(let phasePending) = telemetry.syncStatusPhase {
            pending = max(phasePending, telemetry.pendingOutboxCount)
        } else {
            pending = telemetry.pendingOutboxCount
        }
        if pending > 0 {
            if lastWristDataAt != nil {
                return String(format: String(localized: "Offline · %@"), localizedWristStatus)
            }
            return String(localized: "Offline · data saved on iPhone")
        }
        return localizedWristStatus
    }

    private var strapSeverity: RingSeverity {
        telemetry.chainSnapshot.strap.severity
    }

    private var isStrapError: Bool {
        strapSeverity == .error
    }

    private var isStrapWarning: Bool {
        strapSeverity == .warning
    }

    private var statusDotColor: Color {
        if isStrapError { return WH.Color.recoveryLow }
        if isStrapWarning { return WH.Color.recoveryMid }
        if isOfflinePending { return WH.Color.recoveryMid }
        return WH.Color.accentTeal
    }

    private var statusTextColor: Color {
        if isStrapError { return WH.Color.recoveryLow }
        if isStrapWarning { return WH.Color.recoveryMid }
        return WH.Color.textSecondary
    }

    private var statusCardBorderColor: Color {
        if isStrapError { return WH.Color.recoveryLow.opacity(0.45) }
        if isStrapWarning { return WH.Color.recoveryMid.opacity(0.45) }
        return WH.Color.borderSubtle
    }

    private var footerActionLabel: String {
        if isStrapError { return String(localized: "Recover") }
        if isStrapWarning { return String(localized: "Retry") }
        return isOfflinePending ? String(localized: "Retry") : String(localized: "Refresh")
    }

    private var usesContextualAction: Bool {
        isStrapError || isStrapWarning
    }

    var body: some View {
        VStack(alignment: .leading, spacing: WH.Space.s2) {
            HStack(spacing: WH.Space.s2) {
                if activeSyncPhaseLabel != nil {
                    ProgressView()
                        .controlSize(.small)
                        .tint(WH.Color.pillarStrain)
                } else {
                    Circle()
                        .fill(statusDotColor)
                        .frame(width: 7, height: 7)
                }

                Text(humanSyncStatusText)
                    .font(WH.Font.captionMedium)
                    .foregroundStyle(statusTextColor)

                Spacer()

                if activeSyncPhaseLabel == nil {
                    Button(action: usesContextualAction ? onContextualAction : onManualSync) {
                        Text(footerActionLabel)
                            .font(WH.Font.sans(11, weight: .semibold))
                            .foregroundStyle(WH.Color.textPrimary)
                            .padding(.horizontal, 11)
                            .padding(.vertical, 5)
                            .background(WH.Color.bgSurfaceElevated, in: Capsule())
                            .overlay(Capsule().stroke(WH.Color.borderDefault, lineWidth: 1))
                    }
                    .buttonStyle(.plain)
                    .disabled(telemetry.isSyncing)
                }
            }

            if case .uploading(let done, let total) = telemetry.syncStatusPhase, activeSyncPhaseLabel != nil {
                let fraction = total > 0 ? min(1.0, max(0.0, Double(done) / Double(total))) : 0.0
                ProgressView(value: fraction)
                    .progressViewStyle(.linear)
                    .tint(WH.Color.pillarStrain)
            }
        }
        .whCard(borderColor: statusCardBorderColor)
    }
}
