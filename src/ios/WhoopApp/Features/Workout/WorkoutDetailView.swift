import Charts
import SwiftUI
import WhoopStore

/// Unified navigation payload for opening `WorkoutDetailView` from either `Workouts` or `Today`.
struct WorkoutDetailItem: Identifiable, Hashable {
    var id: String { workoutId }

    let workoutId: String
    let category: WorkoutCategory
    let startTs: TimeInterval
    let endTs: TimeInterval
    let activeDurationS: Int?
    let strain: Double?
    let caloriesKcal: Double?
    let avgHr: Double?
    let peakHr: Int?
    let srpe: Int?
    let hrr1Min: Double?
    let hrr2Min: Double?
    let recoveryProtocol: String
    let zoneTimePct: [String: Double]
    let tags: [String]
    let notes: String?
    let isSynced: Bool

    init(
        workout: ManualWorkoutRecord,
        serverSummary: DailyWorkoutSummaryPayload?
    ) {
        self.workoutId = workout.workoutId
        self.category = WorkoutCategory(rawOrLegacy: serverSummary?.category ?? workout.category)
        self.startTs = workout.startTs
        self.endTs = workout.endTs
        self.activeDurationS = workout.activeDurationS ?? serverSummary?.activeDurationS
        self.strain = serverSummary?.strain ?? workout.strain
        self.caloriesKcal = serverSummary?.caloriesKcal ?? workout.caloriesKcal
        self.avgHr = serverSummary?.avgHr ?? workout.avgHr
        self.peakHr = serverSummary?.peakHr
        self.srpe = workout.srpe ?? serverSummary?.srpe
        self.hrr1Min = serverSummary?.hrr1Min
        self.hrr2Min = serverSummary?.hrr2Min
        self.recoveryProtocol = serverSummary?.recoveryProtocol ?? workout.recoveryProtocol
        self.zoneTimePct = serverSummary?.zoneTimePct ?? [:]
        self.tags = (try? workout.decodedTags()) ?? serverSummary?.tags ?? []
        self.notes = workout.notes ?? serverSummary?.notes
        self.isSynced = workout.syncedAt != nil || serverSummary != nil
    }

    init(
        serverSummary: DailyWorkoutSummaryPayload,
        localRecord: ManualWorkoutRecord? = nil
    ) {
        self.workoutId = serverSummary.workoutId
        self.category = WorkoutCategory(rawOrLegacy: serverSummary.category)
        self.startTs = BackendClient.parseISO8601(serverSummary.startTs) ?? localRecord?.startTs ?? 0
        self.endTs = BackendClient.parseISO8601(serverSummary.endTs) ?? localRecord?.endTs ?? self.startTs
        self.activeDurationS = serverSummary.activeDurationS ?? localRecord?.activeDurationS
        self.strain = serverSummary.strain ?? localRecord?.strain
        self.caloriesKcal = serverSummary.caloriesKcal ?? localRecord?.caloriesKcal
        self.avgHr = serverSummary.avgHr ?? localRecord?.avgHr
        self.peakHr = serverSummary.peakHr
        self.srpe = serverSummary.srpe ?? localRecord?.srpe
        self.hrr1Min = serverSummary.hrr1Min
        self.hrr2Min = serverSummary.hrr2Min
        self.recoveryProtocol = serverSummary.recoveryProtocol
        self.zoneTimePct = serverSummary.zoneTimePct
        self.tags = serverSummary.tags.isEmpty ? ((try? localRecord?.decodedTags()) ?? []) : serverSummary.tags
        self.notes = serverSummary.notes ?? localRecord?.notes
        self.isSynced = true
    }
}

/// OpenStrap clickable workout detail view:
/// - Sport header with date/time window, duration, and `#0093E7` Strain pill
/// - Naked Swift Charts HR waveform (`#67AEE6` line + vertical area gradient fade)
/// - Horizontal rounded `Z1–Z5` HR zone breakdown bars (`WH.Color.zoneZ1..Z5`)
/// - Clean `D-DIN-Bold` KPI grid (Strain, Calories, Avg/Max HR, HRR 1'/2', sRPE)
struct WorkoutDetailView: View {
    @ObservedObject var ble: WhoopBLEManager
    let item: WorkoutDetailItem
    var onDelete: (() -> Void)? = nil

    @Environment(\.dismiss) private var dismiss
    @State private var series: WorkoutSeriesPayload?
    @State private var isLoading = false
    @State private var didFinishFetch = false
    @State private var showDeleteConfirm = false

    private let kpiColumns = [
        GridItem(.flexible(), spacing: WH.Space.s3),
        GridItem(.flexible(), spacing: WH.Space.s3),
    ]

    private var summary: DailyWorkoutSummaryPayload? {
        series?.workout
    }

    private var effectiveDurationS: Int {
        let wall = max(60, Int((item.endTs - item.startTs).rounded()))
        if let active = summary?.activeDurationS ?? item.activeDurationS, active > 0 {
            return min(active, wall)
        }
        return wall
    }

    private var effectiveStrain: Double? {
        summary?.strain ?? item.strain
    }

    private var effectiveCalories: Double? {
        series?.caloriesKcal ?? summary?.caloriesKcal ?? item.caloriesKcal
    }

    private var effectiveAvgHr: Double? {
        summary?.avgHr ?? item.avgHr
    }

    private var effectivePeakHr: Int? {
        summary?.peakHr ?? item.peakHr
    }

    private var effectiveHrr1: Double? {
        summary?.hrr1Min ?? item.hrr1Min
    }

    private var effectiveHrr2: Double? {
        summary?.hrr2Min ?? item.hrr2Min
    }

    private var effectiveSrpe: Int? {
        summary?.srpe ?? item.srpe
    }

    private var effectiveZones: [String: Double] {
        if let serverZones = summary?.zoneTimePct, !serverZones.isEmpty {
            return serverZones
        }
        return item.zoneTimePct
    }

    var body: some View {
        ZStack {
            WhoopCanvasBackground()

            ScrollView(showsIndicators: false) {
                VStack(alignment: .leading, spacing: WH.Space.s4) {
                    headerCard
                    hrWaveformCard
                    zonesCard
                    kpiGridSection
                    if !item.tags.isEmpty || (item.notes?.isEmpty == false) {
                        notesAndTagsCard
                    }
                }
                .padding(.horizontal, WH.Space.s4)
                .padding(.top, WH.Space.s3)
                .padding(.bottom, 48)
            }
        }
        .navigationBarTitleDisplayMode(.inline)
        .toolbarBackground(WH.Color.bgCanvasTop, for: .navigationBar)
        .toolbarColorScheme(.dark, for: .navigationBar)
        .toolbar {
            if onDelete != nil {
                ToolbarItem(placement: .topBarTrailing) {
                    Button(role: .destructive) {
                        showDeleteConfirm = true
                    } label: {
                        Image(systemName: "trash")
                            .font(.system(size: 14, weight: .medium))
                            .foregroundStyle(WH.Color.textSecondary)
                    }
                    .accessibilityLabel("Delete workout")
                }
            }
        }
        .confirmationDialog(
            "Delete this workout?",
            isPresented: $showDeleteConfirm,
            titleVisibility: .visible
        ) {
            Button("Delete activity", role: .destructive) {
                onDelete?()
                dismiss()
            }
            Button("Cancel", role: .cancel) {}
        } message: {
            Text("This activity will be permanently removed on the next sync.")
        }
        .task(id: item.workoutId) {
            series = ble.cachedWorkoutSeries(workoutId: item.workoutId)
            guard item.isSynced else {
                didFinishFetch = true
                return
            }
            isLoading = true
            let fetched = await ble.fetchWorkoutSeries(workoutId: item.workoutId)
            if let fetched {
                series = fetched
            }
            isLoading = false
            didFinishFetch = true
        }
    }

    // MARK: - Header Card

    private var headerCard: some View {
        HStack(alignment: .center, spacing: WH.Space.s3) {
            VStack(alignment: .leading, spacing: 6) {
                HStack(spacing: 8) {
                    Image(systemName: item.category.icon)
                        .font(.system(size: 14, weight: .semibold))
                        .foregroundStyle(WH.Color.pillarStrain)
                    Text(item.category.localizedLabel)
                        .whoopSectionLabel(color: WH.Color.textPrimary)
                }

                Text(Self.formatDateHeadline(item.startTs))
                    .font(WH.Font.subtitle)
                    .foregroundStyle(WH.Color.textPrimary)

                HStack(spacing: 10) {
                    Text(Self.formatTimeRange(startTs: item.startTs, endTs: item.endTs))
                        .font(WH.Font.numeric(13, bold: false))
                        .foregroundStyle(WH.Color.textSecondary)

                    Text("•")
                        .foregroundStyle(WH.Color.textTertiary)

                    Text(WorkoutHistoryRow.formatActiveDuration(effectiveDurationS))
                        .font(WH.Font.numeric(13, bold: true))
                        .foregroundStyle(WH.Color.textPrimary)
                }
            }

            Spacer(minLength: 8)

            // Strain Pill
            VStack(spacing: 2) {
                Text("STRAIN")
                    .font(WH.Font.sans(9.5, weight: .semibold))
                    .tracking(WH.Tracking.label)
                    .foregroundStyle(WH.Color.pillarStrain)
                Text(effectiveStrain.map { String(format: "%.1f", $0) } ?? "--")
                    .font(WH.Font.numeric(24, bold: true))
                    .foregroundStyle(WH.Color.textPrimary)
            }
            .padding(.horizontal, 14)
            .padding(.vertical, 10)
            .background(
                WH.Color.pillarStrain.opacity(0.14),
                in: RoundedRectangle(cornerRadius: WH.Radius.inner, style: .continuous)
            )
            .overlay(
                RoundedRectangle(cornerRadius: WH.Radius.inner, style: .continuous)
                    .stroke(WH.Color.pillarStrain.opacity(0.32), lineWidth: 1)
            )
        }
        .whCard()
    }

    // MARK: - Naked Swift Charts HR Waveform

    private struct ChartSamplePoint: Identifiable {
        let id: Int
        let minute: Double
        let bpm: Double
    }

    private var waveformPoints: [ChartSamplePoint] {
        let raw = (series?.samples ?? []).filter { $0.bpm >= 30 && $0.bpm <= 230 }
        guard !raw.isEmpty else { return [] }

        // Downsample smoothly to ~140 buckets for crisp, lag-free Swift Charts rendering
        let targetBuckets = 140
        if raw.count <= targetBuckets {
            return raw.enumerated().map { idx, pt in
                ChartSamplePoint(id: idx, minute: Double(pt.elapsedS) / 60.0, bpm: pt.bpm)
            }
        }

        let bucketSize = Double(raw.count) / Double(targetBuckets)
        var points: [ChartSamplePoint] = []
        points.reserveCapacity(targetBuckets)
        for i in 0..<targetBuckets {
            let start = Int(Double(i) * bucketSize)
            let end = min(raw.count, Int(Double(i + 1) * bucketSize))
            guard start < end else { continue }
            let slice = raw[start..<end]
            let avgBpm = slice.map(\.bpm).reduce(0, +) / Double(slice.count)
            let midElapsed = slice[slice.startIndex + slice.count / 2].elapsedS
            points.append(ChartSamplePoint(id: i, minute: Double(midElapsed) / 60.0, bpm: avgBpm))
        }
        return points
    }

    private var hrWaveformCard: some View {
        let points = waveformPoints
        let workoutEndMin: Double? = {
            guard let samples = series?.samples,
                  let firstRecovery = samples.first(where: { $0.phase == "recovery" }) else {
                return nil
            }
            return Double(firstRecovery.elapsedS) / 60.0
        }()

        return VStack(alignment: .leading, spacing: WH.Space.s3) {
            HStack {
                Text("HEART RATE")
                    .whoopSectionLabel()
                Spacer()
                if isLoading {
                    ProgressView()
                        .controlSize(.mini)
                        .tint(WH.Color.accentRecoveryBlue)
                } else if let avg = effectiveAvgHr {
                    HStack(spacing: 10) {
                        Text(String(format: String(localized: "AVG %d"), Int(avg.rounded())))
                            .font(WH.Font.numeric(12, bold: true))
                            .foregroundStyle(WH.Color.textPrimary)
                        if let peak = effectivePeakHr {
                            Text(String(format: String(localized: "MAX %d"), peak))
                                .font(WH.Font.numeric(12, bold: false))
                                .foregroundStyle(WH.Color.textSecondary)
                        }
                    }
                }
            }

            if points.count >= 2 {
                let minVal = max(40.0, floor((points.map(\.bpm).min() ?? 60) / 10.0) * 10.0 - 5.0)
                let maxVal = min(225.0, ceil((points.map(\.bpm).max() ?? 160) / 10.0) * 10.0 + 5.0)
                let totalMin = max(1.0, points.last?.minute ?? Double(effectiveDurationS) / 60.0)
                let tickValues: [Double] = [0, (totalMin / 2.0).rounded(), totalMin.rounded()]

                Chart {
                    ForEach(points) { point in
                        AreaMark(
                            x: .value("Min", point.minute),
                            yStart: .value("Base", minVal),
                            yEnd: .value("BPM", point.bpm)
                        )
                        .interpolationMethod(.monotone)
                        .foregroundStyle(
                            LinearGradient(
                                colors: [
                                    WH.Color.accentRecoveryBlue.opacity(0.24),
                                    WH.Color.accentRecoveryBlue.opacity(0.0),
                                ],
                                startPoint: .top,
                                endPoint: .bottom
                            )
                        )

                        LineMark(
                            x: .value("Min", point.minute),
                            y: .value("BPM", point.bpm)
                        )
                        .interpolationMethod(.monotone)
                        .lineStyle(StrokeStyle(lineWidth: WH.Chart.lineWidth, lineCap: .round, lineJoin: .round))
                        .foregroundStyle(WH.Color.accentRecoveryBlue)
                    }

                    if let endMin = workoutEndMin, endMin > 0, endMin < totalMin {
                        RuleMark(x: .value("End", endMin))
                            .lineStyle(StrokeStyle(lineWidth: 1, dash: [3, 3]))
                            .foregroundStyle(WH.Color.borderStrong)
                    }
                }
                .chartYScale(domain: minVal...maxVal)
                .chartXScale(domain: 0...totalMin)
                .chartYAxis {
                    AxisMarks(position: .trailing, values: .automatic(desiredCount: 3)) { value in
                        AxisGridLine(stroke: StrokeStyle(lineWidth: 1))
                            .foregroundStyle(WH.Color.chartGridline)
                        AxisValueLabel {
                            if let bpm = value.as(Double.self) {
                                Text("\(Int(bpm.rounded()))")
                                    .font(WH.Font.numeric(10, bold: false))
                                    .foregroundStyle(WH.Color.textTertiary)
                            }
                        }
                    }
                }
                .chartXAxis {
                    AxisMarks(values: tickValues) { value in
                        AxisValueLabel {
                            if let m = value.as(Double.self) {
                                Text("\(Int(m.rounded()))m")
                                    .font(WH.Font.numeric(10, bold: false))
                                    .foregroundStyle(WH.Color.textTertiary)
                            }
                        }
                    }
                }
                .chartPlotStyle { plot in
                    plot.background(Color.clear)
                }
                .frame(height: 168)
            } else if isLoading {
                HStack(spacing: 10) {
                    ProgressView()
                        .tint(WH.Color.accentRecoveryBlue)
                    Text("Loading HR trace...")
                        .font(WH.Font.caption)
                        .foregroundStyle(WH.Color.textSecondary)
                }
                .frame(maxWidth: .infinity, minHeight: 92, alignment: .center)
            } else {
                VStack(alignment: .leading, spacing: 6) {
                    Text(item.isSynced ? "HR trace unavailable" : "Pending sync")
                        .font(WH.Font.bodySemibold)
                        .foregroundStyle(WH.Color.textPrimary)
                    Text(
                        item.isSynced
                            ? "Connect to the server to download the session HR curve, or wait for strap packets to sync."
                            : "The HR curve will appear here once the workout and strap telemetry have synced."
                    )
                    .font(WH.Font.caption)
                    .foregroundStyle(WH.Color.textSecondary)
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.vertical, WH.Space.s2)
            }
        }
        .whCard()
    }

    // MARK: - Horizontal Rounded Z1–Z5 HR Zone Bars

    private struct ZoneRowModel: Identifiable {
        let id: Int
        let code: String
        let name: String
        let pct: Double
        let seconds: Int
        let color: Color
    }

    private var zoneRows: [ZoneRowModel] {
        let specs: [(Int, String, String, Color)] = [
            (5, "Z5", String(localized: "Max"), WH.Color.zoneZ5),
            (4, "Z4", String(localized: "Threshold"), WH.Color.zoneZ4),
            (3, "Z3", String(localized: "Aerobic"), WH.Color.zoneZ3),
            (2, "Z2", String(localized: "Base"), WH.Color.zoneZ2),
            (1, "Z1", String(localized: "Light"), WH.Color.zoneZ1),
        ]

        return specs.map { z, code, name, color in
            let pct = effectiveZones["\(z)"]
                ?? effectiveZones["z\(z)"]
                ?? effectiveZones["Z\(z)"]
                ?? 0
            let clampedPct = max(0, min(100, pct))
            let secs = Int((Double(effectiveDurationS) * (clampedPct / 100.0)).rounded())
            return ZoneRowModel(id: z, code: code, name: name, pct: clampedPct, seconds: secs, color: color)
        }
    }

    private var zonesCard: some View {
        let rows = zoneRows
        let hasZoneData = rows.contains { $0.pct > 0.1 }

        return VStack(alignment: .leading, spacing: WH.Space.s3) {
            HStack {
                Text("HEART RATE ZONES")
                    .whoopSectionLabel()
                Spacer()
                Text("Z1–Z5")
                    .font(WH.Font.numeric(11, bold: false))
                    .foregroundStyle(WH.Color.textTertiary)
            }

            if hasZoneData {
                VStack(spacing: WH.Space.s3) {
                    ForEach(rows) { row in
                        VStack(spacing: 6) {
                            HStack(spacing: 8) {
                                Text(row.code)
                                    .font(WH.Font.numeric(12, bold: true))
                                    .foregroundStyle(row.color)
                                    .frame(width: 22, alignment: .leading)

                                Text(row.name.uppercased())
                                    .font(WH.Font.sans(10.5, weight: .semibold))
                                    .tracking(WH.Tracking.label)
                                    .foregroundStyle(WH.Color.textSecondary)

                                Spacer()

                                Text(Self.formatZoneMinutes(row.seconds))
                                    .font(WH.Font.numeric(13, bold: true))
                                    .foregroundStyle(WH.Color.textPrimary)

                                Text("\(Int(row.pct.rounded()))%")
                                    .font(WH.Font.numeric(12, bold: false))
                                    .foregroundStyle(WH.Color.textSecondary)
                                    .frame(width: 34, alignment: .trailing)
                            }

                            GeometryReader { geo in
                                ZStack(alignment: .leading) {
                                    RoundedRectangle(cornerRadius: WH.Chart.barRadius, style: .continuous)
                                        .fill(WH.Color.bgSurfaceElevated)
                                    RoundedRectangle(cornerRadius: WH.Chart.barRadius, style: .continuous)
                                        .fill(row.color)
                                        .frame(width: max(0, geo.size.width * (row.pct / 100.0)))
                                }
                            }
                            .frame(height: 8)
                        }
                    }
                }
            } else {
                Text(didFinishFetch ? "Zone breakdown available after server HR analysis." : "Loading zones...")
                    .font(WH.Font.caption)
                    .foregroundStyle(WH.Color.textSecondary)
            }
        }
        .whCard()
    }

    // MARK: - Clean D-DIN-Bold KPI Grid

    private var kpiGridSection: some View {
        let hrrAvailable = effectiveHrr1 != nil || effectiveHrr2 != nil
        let hrrValue: String = {
            let h1 = effectiveHrr1.map { Self.formatSignedDrop($0) } ?? "--"
            let h2 = effectiveHrr2.map { Self.formatSignedDrop($0) } ?? "--"
            return "\(h1) / \(h2)"
        }()

        let hrAvgMaxValue: String = {
            let avg = effectiveAvgHr.map { "\(Int($0.rounded()))" } ?? "--"
            let peak = effectivePeakHr.map(String.init) ?? "--"
            return "\(avg) / \(peak)"
        }()

        return LazyVGrid(columns: kpiColumns, spacing: WH.Space.s3) {
            kpiTile(
                label: String(localized: "STRAIN"),
                value: effectiveStrain.map { String(format: "%.1f", $0) } ?? "--",
                unit: "/ 21",
                footnote: String(localized: "Cardiovascular load"),
                accent: WH.Color.pillarStrain
            )

            kpiTile(
                label: String(localized: "CALORIES"),
                value: effectiveCalories.map { Self.formatInteger(Int($0.rounded())) } ?? "--",
                unit: "kcal",
                footnote: String(localized: "Session estimate"),
                accent: WH.Color.textSecondary
            )

            kpiTile(
                label: String(localized: "AVG / MAX HR"),
                value: hrAvgMaxValue,
                unit: "bpm",
                footnote: String(localized: "Heart rate"),
                accent: WH.Color.accentRecoveryBlue
            )

            kpiTile(
                label: String(localized: "ACTIVE DURATION"),
                value: WorkoutHistoryRow.formatActiveDuration(effectiveDurationS),
                unit: "",
                footnote: Self.formatTimeRange(startTs: item.startTs, endTs: item.endTs),
                accent: WH.Color.textSecondary
            )

            if hrrAvailable {
                kpiTile(
                    label: "HRR 1' / 2'",
                    value: hrrValue,
                    unit: "bpm",
                    footnote: Self.recoveryProtocolCaption(item.recoveryProtocol),
                    accent: WH.Color.accentTeal
                )
            }

            if let srpe = effectiveSrpe {
                kpiTile(
                    label: "sRPE",
                    value: "\(srpe)/10",
                    unit: "",
                    footnote: WorkoutSessionManager.srpeDescription(srpe),
                    accent: WH.Color.pillarStrain
                )
            }
        }
    }

    private func kpiTile(
        label: String,
        value: String,
        unit: String,
        footnote: String,
        accent: Color
    ) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(label)
                .font(WH.Font.sans(10, weight: .semibold))
                .tracking(WH.Tracking.label)
                .foregroundStyle(WH.Color.textSecondary)
                .lineLimit(1)

            HStack(alignment: .firstTextBaseline, spacing: 4) {
                Text(value)
                    .font(WH.Font.numeric(22, bold: true))
                    .foregroundStyle(WH.Color.textPrimary)
                    .lineLimit(1)
                    .minimumScaleFactor(0.75)

                if !unit.isEmpty {
                    Text(unit)
                        .font(WH.Font.sans(11, weight: .medium))
                        .foregroundStyle(WH.Color.textSecondary)
                }
            }

            Spacer(minLength: 0)

            Text(footnote)
                .font(WH.Font.sans(10.5, weight: .medium))
                .foregroundStyle(WH.Color.textTertiary)
                .lineLimit(1)

            Capsule()
                .fill(accent)
                .frame(width: 24, height: 2.5)
        }
        .frame(maxWidth: .infinity, minHeight: 92, alignment: .leading)
        .whCard()
    }

    // MARK: - Notes & Tags

    private var notesAndTagsCard: some View {
        VStack(alignment: .leading, spacing: WH.Space.s2) {
            Text("SESSION DETAILS")
                .whoopSectionLabel()

            if !item.tags.isEmpty {
                HStack(spacing: 6) {
                    ForEach(item.tags.prefix(5), id: \.self) { tag in
                        Text("#\(tag)")
                            .font(WH.Font.sans(11, weight: .semibold))
                            .foregroundStyle(WH.Color.accentTeal)
                            .padding(.horizontal, 9)
                            .padding(.vertical, 4)
                            .background(WH.Color.accentTealSoft, in: Capsule())
                            .overlay(Capsule().stroke(WH.Color.accentTealBorder, lineWidth: 1))
                    }
                }
            }

            if let notes = item.notes, !notes.isEmpty {
                Text(notes)
                    .font(WH.Font.body)
                    .foregroundStyle(WH.Color.textSecondary)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .whCard()
    }

    // MARK: - Formatting Helpers

    private static let clockFormatter: DateFormatter = {
        let formatter = DateFormatter()
        formatter.calendar = Calendar(identifier: .gregorian)
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.dateFormat = "HH:mm"
        return formatter
    }()

    private static func formatTimeRange(startTs: TimeInterval, endTs: TimeInterval) -> String {
        let s = clockFormatter.string(from: Date(timeIntervalSince1970: startTs))
        let e = clockFormatter.string(from: Date(timeIntervalSince1970: endTs))
        return "\(s)–\(e)"
    }

    private static func formatDateHeadline(_ ts: TimeInterval) -> String {
        Date(timeIntervalSince1970: ts)
            .formatted(.dateTime.weekday(.wide).day().month(.abbreviated))
            .capitalized
    }

    private static func formatZoneMinutes(_ seconds: Int) -> String {
        if seconds <= 0 { return "0m" }
        let mins = seconds / 60
        let rem = seconds % 60
        if mins == 0 {
            return "\(rem)s"
        }
        return "\(mins)m"
    }

    private static func formatSignedDrop(_ drop: Double) -> String {
        let rounded = Int(abs(drop).rounded())
        return drop >= 0 ? "-\(rounded)" : "+\(rounded)"
    }

    private static func recoveryProtocolCaption(_ protocolKey: String) -> String {
        switch protocolKey.lowercased() {
        case "active": return String(localized: "Active cooldown")
        case "passive": return String(localized: "Passive recovery")
        default: return String(localized: "Post-session recovery")
        }
    }

    private static func formatInteger(_ value: Int) -> String {
        let formatter = NumberFormatter()
        formatter.numberStyle = .decimal
        formatter.locale = Locale.autoupdatingCurrent
        return formatter.string(from: NSNumber(value: value)) ?? "\(value)"
    }
}
