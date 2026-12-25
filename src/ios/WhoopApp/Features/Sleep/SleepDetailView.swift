import SwiftUI
import WhoopStore

/// OpenStrap Sleep tab (`Sleep` — Tab 1).
/// Loads immediately from GRDB `cached_sleep_details` (7-night offline cache) and
/// opportunistically refreshes from `GET /v1/sleep/detail` when online.
struct SleepDetailView: View {
    @ObservedObject var ble: WhoopBLEManager
    let selectedDay: String

    @State private var detail: SleepDetailPayload?
    @State private var isRefreshing = false
    @State private var prepared = PreparedSleepData.empty

    private var currentSummary: DailyMetricPayload? {
        ble.cachedDays.first(where: { $0.day == selectedDay })
    }

    private var activeDay: String {
        selectedDay.isEmpty ? (currentSummary?.day ?? Self.todayDayString()) : selectedDay
    }

    var body: some View {
        ZStack {
            WhoopCanvasBackground()

            ScrollView(showsIndicators: false) {
                VStack(alignment: .leading, spacing: WH.Space.s4) {
                    performanceHeaderCard
                    kpiRow
                    InteractiveHypnogramCard(
                        stages: prepared.stages,
                        segments: prepared.mergedSegments,
                        windowStart: prepared.windowStart,
                        windowEnd: prepared.windowEnd,
                        hrPoints: prepared.nocturnalHrPoints,
                        startLabel: prepared.hypnoStartLabel,
                        midLabel: prepared.hypnoMidLabel,
                        endLabel: prepared.hypnoEndLabel
                    )
                    stageBreakdownCard
                    nocturnalHrCard
                }
                .padding(.horizontal, WH.Space.s4)
                .padding(.top, WH.Space.s3)
                .padding(.bottom, 96)
            }
            .refreshable {
                await refreshFromBackend(for: activeDay)
            }
        }
        .toolbar(.hidden, for: .navigationBar)
        .onAppear {
            if detail == nil {
                detail = ble.loadCachedSleepDetail(day: activeDay)
                rebuildPreparedSleepData()
            }
        }
        .task(id: activeDay) {
            detail = ble.loadCachedSleepDetail(day: activeDay)
            rebuildPreparedSleepData()
            await refreshFromBackend(for: activeDay)
        }
        .onChange(of: currentSummary?.sleepStart) { _ in
            rebuildPreparedSleepData()
        }
        .onChange(of: currentSummary?.sleepEnd) { _ in
            rebuildPreparedSleepData()
        }
    }

    // MARK: - Sleep Ring / Performance Header

    private var performanceHeaderCard: some View {
        let perfPct = currentSummary?.sleepPerformancePct
        let tstMin = detail?.tstMin ?? currentSummary?.totalSleepMin
        let targetMin = currentSummary?.sleepTargetMin
        let disturbances = detail?.disturbances ?? currentSummary?.disturbances

        return HStack(spacing: WH.Space.s4) {
            MetricRing(
                title: String(localized: "Performance"),
                valueText: perfPct.map { "\(Int($0.rounded()))%" } ?? "--%",
                subtitle: nil,
                progress: (perfPct ?? 0) / 100.0,
                accentColor: WH.Color.pillarSleep,
                size: 102,
                strokeWidth: WH.Ring.strokeWidth
            )

            VStack(alignment: .leading, spacing: 8) {
                HStack {
                    Text("ACTUAL SLEEP")
                        .whoopSectionLabel()
                    Spacer()
                    if isRefreshing {
                        ProgressView()
                            .controlSize(.mini)
                            .tint(WH.Color.pillarSleep)
                    }
                }

                HStack(alignment: .firstTextBaseline, spacing: 6) {
                    Text(Self.formatDurationHM(tstMin) ?? "--")
                        .font(WH.Font.numeric(WH.Font.sizeKpi, bold: true))
                        .foregroundStyle(WH.Color.textPrimary)
                    if let targetMin {
                        Text("/ \(Self.formatDurationHM(Double(targetMin)) ?? "")")
                            .font(WH.Font.numeric(13, bold: false))
                            .foregroundStyle(WH.Color.textSecondary)
                    }
                }

                if let windowText = prepared.sleepWindowText {
                    HStack(spacing: 6) {
                        Image(systemName: "bed.double")
                            .font(.system(size: 11, weight: .medium))
                            .foregroundStyle(WH.Color.pillarSleep)
                        Text(windowText)
                            .font(WH.Font.numeric(12, bold: false))
                            .foregroundStyle(WH.Color.textSecondary)
                    }
                }

                if let disturbances {
                    Text(String(format: String(localized: "%d awakenings detected"), disturbances))
                        .font(WH.Font.caption)
                        .foregroundStyle(WH.Color.textTertiary)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .whCard()
    }

    // MARK: - 3 D-DIN-Bold KPIs (Duration, Restorative, Efficiency)

    private var kpiRow: some View {
        let tst = detail?.tstMin ?? currentSummary?.totalSleepMin
        let deep = max(0, detail?.deepMin ?? currentSummary?.deepMin ?? 0)
        let rem = max(0, detail?.remMin ?? currentSummary?.remMin ?? 0)
        let restorativeMin: Double? = (deep + rem) > 0 ? (deep + rem) : nil
        let restorativePct: Int? = {
            guard let r = restorativeMin, let t = tst, t > 0 else { return nil }
            return Int(((r / t) * 100).rounded())
        }()
        let efficiency = detail?.efficiency ?? currentSummary?.efficiency

        return HStack(spacing: WH.Space.s3) {
            kpiTile(
                label: String(localized: "DURATION"),
                value: Self.formatDurationHM(tst) ?? "--",
                footnote: (detail?.sptMin ?? currentSummary?.sptMin).flatMap { "SPT \(Self.formatDurationHM($0) ?? "")" } ?? String(localized: "In bed --"),
                accent: WH.Color.pillarSleep
            )
            kpiTile(
                label: String(localized: "RESTORATIVE"),
                value: Self.formatDurationHM(restorativeMin) ?? "--",
                footnote: restorativePct.map { "\($0)% Deep+REM" } ?? "Deep + REM",
                accent: WH.Color.sleepRem
            )
            kpiTile(
                label: String(localized: "EFFICIENCY"),
                value: efficiency.map { "\(Int($0.rounded()))%" } ?? "--",
                footnote: (detail?.wasoMin ?? currentSummary?.wasoMin).flatMap { "WASO \(Self.formatMinutes($0) ?? "")" } ?? "WASO --",
                accent: WH.Color.accentTeal
            )
        }
    }

    private func kpiTile(label: String, value: String, footnote: String, accent: Color) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(label)
                .font(WH.Font.sans(9.5, weight: .semibold))
                .tracking(WH.Tracking.label)
                .foregroundStyle(WH.Color.textSecondary)
                .lineLimit(1)
                .minimumScaleFactor(0.8)

            Text(value)
                .font(WH.Font.numeric(20, bold: true))
                .foregroundStyle(WH.Color.textPrimary)
                .lineLimit(1)
                .minimumScaleFactor(0.75)

            Text(footnote)
                .font(WH.Font.sans(10, weight: .medium))
                .foregroundStyle(WH.Color.textTertiary)
                .lineLimit(1)
                .minimumScaleFactor(0.8)

            Capsule()
                .fill(accent)
                .frame(width: 24, height: 2.5)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(WH.Space.s3)
        .background(WH.Color.bgSurface, in: RoundedRectangle(cornerRadius: WH.Radius.card, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: WH.Radius.card, style: .continuous)
                .stroke(WH.Color.borderDefault, lineWidth: 1)
        )
    }

    // MARK: - Prepared Sleep Cache (Zero Per-Frame Work in body)

    private struct MergedHypnogramSegment: Equatable {
        let stage: String
        let startIndex: Int
        let endIndex: Int
        let startDate: Int64
        let endDate: Int64
    }

    private struct NocturnalHrPoint: Identifiable, Equatable {
        let id: Double
        let epoch: Double
        let bpm: Double
    }

    private struct PreparedSleepData {
        let stages: [SleepStageEpochPayload]
        let mergedSegments: [MergedHypnogramSegment]
        let windowStart: Int64
        let windowEnd: Int64
        let nocturnalHrPoints: [NocturnalHrPoint]
        let hrMin: Double?
        let hrAvg: Double?
        let hrMax: Double?
        let sleepWindowText: String?
        let hypnoStartLabel: String?
        let hypnoMidLabel: String?
        let hypnoEndLabel: String?
        let hrStartLabel: String?
        let hrMidLabel: String?
        let hrEndLabel: String?

        static let empty = PreparedSleepData(
            stages: [],
            mergedSegments: [],
            windowStart: 0,
            windowEnd: 0,
            nocturnalHrPoints: [],
            hrMin: nil,
            hrAvg: nil,
            hrMax: nil,
            sleepWindowText: nil,
            hypnoStartLabel: nil,
            hypnoMidLabel: nil,
            hypnoEndLabel: nil,
            hrStartLabel: nil,
            hrMidLabel: nil,
            hrEndLabel: nil
        )
    }

    /// Static, lossless canvas for the 4 sleep-stage bands. Equatable over the
    /// merged segments + time window only, so scrubbing never redraws it.
    private struct StaticHypnogramCanvas: View, Equatable {
        let segments: [MergedHypnogramSegment]
        let epochCount: Int
        let windowStart: Int64
        let windowEnd: Int64

        static func == (lhs: Self, rhs: Self) -> Bool {
            lhs.segments == rhs.segments
                && lhs.epochCount == rhs.epochCount
                && lhs.windowStart == rhs.windowStart
                && lhs.windowEnd == rhs.windowEnd
        }

        var body: some View {
            Canvas { context, size in
                guard epochCount > 0, size.width > 0, size.height > 0 else { return }

                let laneCount = 4
                let laneHeight = size.height / CGFloat(laneCount)
                let insetY: CGFloat = 6
                let barHeight = max(4, laneHeight - insetY * 2)

                for idx in 1..<laneCount {
                    let y = CGFloat(idx) * laneHeight
                    var path = Path()
                    path.move(to: CGPoint(x: 0, y: y))
                    path.addLine(to: CGPoint(x: size.width, y: y))
                    context.stroke(path, with: .color(WH.Color.chartGridline), lineWidth: 1)
                }

                let epochWidth = size.width / CGFloat(epochCount)
                for segment in segments {
                    let laneIdx = SleepDetailView.laneIndex(for: segment.stage)
                    let color = SleepDetailView.stageColor(for: segment.stage)
                    let x = CGFloat(segment.startIndex) * epochWidth
                    let w = max(1.0, CGFloat(segment.endIndex - segment.startIndex) * epochWidth)
                    let y = CGFloat(laneIdx) * laneHeight + insetY
                    let rect = CGRect(x: x, y: y, width: w, height: barHeight)
                    let rounded = Path(roundedRect: rect, cornerRadius: min(WH.Chart.barRadius, w / 2))
                    context.fill(rounded, with: .color(color))
                }
            }
        }
    }

    /// Self-contained 120fps hypnogram card owning `scrubbedEpochIndex` internally,
    /// so horizontal scrubbing NEVER invalidates `SleepDetailView` or sibling cards.
    private struct InteractiveHypnogramCard: View {
        let stages: [SleepStageEpochPayload]
        let segments: [MergedHypnogramSegment]
        let windowStart: Int64
        let windowEnd: Int64
        let hrPoints: [NocturnalHrPoint]
        let startLabel: String?
        let midLabel: String?
        let endLabel: String?

        @State private var scrubbedEpochIndex: Int?

        var body: some View {
            let scrubbedStage: SleepStageEpochPayload? = {
                guard let idx = scrubbedEpochIndex, stages.indices.contains(idx) else { return nil }
                return stages[idx]
            }()
            let scrubbedHr: Double? = scrubbedStage.flatMap { epoch in
                SleepDetailView.nearestHr(to: Double(epoch.ts), in: hrPoints)
            }

            VStack(alignment: .leading, spacing: WH.Space.s3) {
                HStack {
                    if let scrubbedStage {
                        let stageKey = scrubbedStage.stage.lowercased()
                        Text(SleepDetailView.formatClock(epoch: scrubbedStage.ts))
                            .font(WH.Font.numeric(15, bold: true))
                            .foregroundStyle(WH.Color.textPrimary)

                        HStack(spacing: 5) {
                            Circle()
                                .fill(SleepDetailView.stageColor(for: stageKey))
                                .frame(width: 7, height: 7)
                            Text(SleepDetailView.stageName(for: stageKey))
                                .font(WH.Font.sans(11, weight: .semibold))
                                .foregroundStyle(SleepDetailView.stageColor(for: stageKey))
                        }

                        Spacer()

                        if let scrubbedHr {
                            Text("\(Int(scrubbedHr.rounded())) bpm")
                                .font(WH.Font.numeric(15, bold: true))
                                .foregroundStyle(WH.Color.accentRecoveryBlue)
                        }
                    } else {
                        Text("HYPNOGRAM")
                            .whoopSectionLabel()
                        Spacer()
                        if !stages.isEmpty {
                            Text("30s epochs")
                                .font(WH.Font.caption)
                                .foregroundStyle(WH.Color.textTertiary)
                        }
                    }
                }

                if stages.isEmpty {
                    VStack(alignment: .leading, spacing: 6) {
                        Text("Hypnogram unavailable offline")
                            .font(WH.Font.bodySemibold)
                            .foregroundStyle(WH.Color.textPrimary)
                        Text("Pull down to download 30-second sleep stages from the server.")
                            .font(WH.Font.caption)
                            .foregroundStyle(WH.Color.textSecondary)
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.vertical, WH.Space.s2)
                } else {
                    VStack(spacing: 6) {
                        StaticHypnogramCanvas(
                            segments: segments,
                            epochCount: stages.count,
                            windowStart: windowStart,
                            windowEnd: windowEnd
                        )
                        .equatable()
                        .frame(height: 136)
                        .background(
                            WH.Color.bgCanvasBottom.opacity(0.65),
                            in: RoundedRectangle(cornerRadius: WH.Radius.sm, style: .continuous)
                        )
                        .overlay(
                            RoundedRectangle(cornerRadius: WH.Radius.sm, style: .continuous)
                                .stroke(WH.Color.borderSubtle, lineWidth: 1)
                        )
                        .overlay {
                            if let idx = scrubbedEpochIndex, !stages.isEmpty {
                                GeometryReader { geo in
                                    let width = max(1, geo.size.width)
                                    let epochWidth = width / CGFloat(stages.count)
                                    let x = (CGFloat(idx) + 0.5) * epochWidth
                                    Rectangle()
                                        .fill(WH.Color.textPrimary.opacity(0.75))
                                        .frame(width: 1.2, height: geo.size.height)
                                        .position(x: x, y: geo.size.height / 2)
                                }
                                .allowsHitTesting(false)
                            }
                        }
                        .overlay {
                            HorizontalScrubOverlay(
                                onScrubChanged: { fraction in
                                    guard !stages.isEmpty else { return }
                                    let idx = min(stages.count - 1, max(0, Int(fraction * CGFloat(stages.count))))
                                    if idx != scrubbedEpochIndex {
                                        scrubbedEpochIndex = idx
                                    }
                                },
                                onScrubEnded: {
                                    if scrubbedEpochIndex != nil {
                                        scrubbedEpochIndex = nil
                                    }
                                }
                            )
                        }
                        .clipShape(RoundedRectangle(cornerRadius: WH.Radius.sm, style: .continuous))

                        if let startLabel, let midLabel, let endLabel {
                            HStack {
                                Text(startLabel)
                                Spacer()
                                Text(midLabel)
                                Spacer()
                                Text(endLabel)
                            }
                            .font(WH.Font.numeric(11, bold: false))
                            .foregroundStyle(WH.Color.textTertiary)
                        }
                    }
                }
            }
            .whCard()
            .onChange(of: windowStart) { _ in
                if scrubbedEpochIndex != nil {
                    scrubbedEpochIndex = nil
                }
            }
        }
    }

    private static func mergeSegments(stages: [SleepStageEpochPayload]) -> [MergedHypnogramSegment] {
        guard !stages.isEmpty else { return [] }
        var merged: [MergedHypnogramSegment] = []
        var runStart = 0
        let count = stages.count
        while runStart < count {
            let stageKey = stages[runStart].stage.lowercased()
            var runEnd = runStart + 1
            while runEnd < count && stages[runEnd].stage.lowercased() == stageKey {
                runEnd += 1
            }
            let startDate = stages[runStart].ts
            let endDate = stages[runEnd - 1].ts + 30
            merged.append(
                MergedHypnogramSegment(
                    stage: stageKey,
                    startIndex: runStart,
                    endIndex: runEnd,
                    startDate: startDate,
                    endDate: endDate
                )
            )
            runStart = runEnd
        }
        return merged
    }

    private static func nocturnalHrPoints(from series: [SleepHrPointPayload]) -> [NocturnalHrPoint] {
        guard !series.isEmpty else { return [] }
        return series.compactMap { point in
            guard let ts = BackendClient.parseISO8601(point.ts), point.avgBpm > 0 else { return nil }
            return NocturnalHrPoint(id: ts, epoch: ts, bpm: point.avgBpm)
        }
        .sorted { $0.epoch < $1.epoch }
    }

    @MainActor
    private func rebuildPreparedSleepData() {
        let stages = detail?.stages ?? []
        let segments = Self.mergeSegments(stages: stages)
        let windowStart = segments.first?.startDate ?? 0
        let windowEnd = segments.last?.endDate ?? 0

        let hrPoints = Self.nocturnalHrPoints(from: detail?.hrSeries1m ?? [])
        var hrMin: Double?
        var hrMax: Double?
        var hrSum = 0.0
        for pt in hrPoints {
            hrMin = hrMin.map { min($0, pt.bpm) } ?? pt.bpm
            hrMax = hrMax.map { max($0, pt.bpm) } ?? pt.bpm
            hrSum += pt.bpm
        }
        let hrAvg: Double? = hrPoints.isEmpty ? nil : hrSum / Double(hrPoints.count)

        let startStr = detail?.startTs ?? currentSummary?.sleepStart
        let endStr = detail?.endTs ?? currentSummary?.sleepEnd
        let sleepWindowText = Self.formatSleepWindow(start: startStr, end: endStr)

        let hypnoStartLabel: String?
        let hypnoMidLabel: String?
        let hypnoEndLabel: String?
        if let firstTs = stages.first?.ts, let lastTs = stages.last?.ts, lastTs > firstTs {
            let midTs = firstTs + (lastTs - firstTs) / 2
            hypnoStartLabel = Self.formatClock(epoch: firstTs)
            hypnoMidLabel = Self.formatClock(epoch: midTs)
            hypnoEndLabel = Self.formatClock(epoch: lastTs)
        } else {
            hypnoStartLabel = nil
            hypnoMidLabel = nil
            hypnoEndLabel = nil
        }

        let hrStartLabel: String?
        let hrMidLabel: String?
        let hrEndLabel: String?
        if let firstEpoch = hrPoints.first?.epoch, let lastEpoch = hrPoints.last?.epoch {
            let firstTs = Int64(firstEpoch.rounded())
            let lastTs = Int64(lastEpoch.rounded())
            hrStartLabel = Self.formatClock(epoch: firstTs)
            hrMidLabel = lastTs > firstTs ? Self.formatClock(epoch: firstTs + (lastTs - firstTs) / 2) : nil
            hrEndLabel = Self.formatClock(epoch: lastTs)
        } else {
            hrStartLabel = nil
            hrMidLabel = nil
            hrEndLabel = nil
        }

        prepared = PreparedSleepData(
            stages: stages,
            mergedSegments: segments,
            windowStart: windowStart,
            windowEnd: windowEnd,
            nocturnalHrPoints: hrPoints,
            hrMin: hrMin,
            hrAvg: hrAvg,
            hrMax: hrMax,
            sleepWindowText: sleepWindowText,
            hypnoStartLabel: hypnoStartLabel,
            hypnoMidLabel: hypnoMidLabel,
            hypnoEndLabel: hypnoEndLabel,
            hrStartLabel: hrStartLabel,
            hrMidLabel: hrMidLabel,
            hrEndLabel: hrEndLabel
        )
    }

    // MARK: - Horizontal Rounded Stage Breakdown Bars (Wake, Light, REM, Deep)

    private var stageBreakdownCard: some View {
        let wake = max(0, detail?.wasoMin ?? currentSummary?.wasoMin ?? 0)
        let light = max(0, detail?.lightMin ?? currentSummary?.lightMin ?? 0)
        let rem = max(0, detail?.remMin ?? currentSummary?.remMin ?? 0)
        let deep = max(0, detail?.deepMin ?? currentSummary?.deepMin ?? 0)
        let sum = wake + light + rem + deep
        let total = max(1, sum)

        let rows: [(String, Double, Color)] = [
            (String(localized: "Wake"), wake, WH.Color.sleepWake),
            (String(localized: "Light"), light, WH.Color.sleepLight),
            (String(localized: "REM"), rem, WH.Color.sleepRem),
            (String(localized: "Deep"), deep, WH.Color.sleepDeep),
        ]

        return VStack(alignment: .leading, spacing: WH.Space.s3) {
            Text("SLEEP STAGES")
                .whoopSectionLabel()

            ForEach(rows, id: \.0) { label, mins, color in
                let pct = sum > 0 ? (mins / total) : 0
                VStack(spacing: 6) {
                    HStack {
                        HStack(spacing: 8) {
                            Circle()
                                .fill(color)
                                .frame(width: 8, height: 8)
                            Text(label.uppercased())
                                .font(WH.Font.sans(11, weight: .semibold))
                                .tracking(WH.Tracking.label)
                                .foregroundStyle(WH.Color.textPrimary)
                        }
                        Spacer()
                        Text(Self.formatDurationHM(mins) ?? "0m")
                            .font(WH.Font.numeric(13, bold: true))
                            .foregroundStyle(WH.Color.textPrimary)
                        Text("\(Int((pct * 100).rounded()))%")
                            .font(WH.Font.numeric(12, bold: false))
                            .foregroundStyle(WH.Color.textSecondary)
                            .frame(width: 34, alignment: .trailing)
                    }

                    GeometryReader { geo in
                        ZStack(alignment: .leading) {
                            RoundedRectangle(cornerRadius: WH.Chart.barRadius, style: .continuous)
                                .fill(WH.Color.bgSurfaceElevated)
                            RoundedRectangle(cornerRadius: WH.Chart.barRadius, style: .continuous)
                                .fill(color)
                                .frame(width: max(0, geo.size.width * pct))
                        }
                    }
                    .frame(height: 8)
                }
            }
        }
        .whCard()
    }

    // MARK: - Dedicated Nocturnal HR Mini-Card

    private struct NocturnalHrCanvas: View, Equatable {
        let points: [NocturnalHrPoint]

        static func == (lhs: Self, rhs: Self) -> Bool {
            lhs.points == rhs.points
        }

        var body: some View {
            Canvas { context, size in
                guard let first = points.first, let last = points.last,
                      size.width > 0, size.height > 0 else { return }

                let values = points.map(\.bpm)
                guard let lo = values.min(), let hi = values.max() else { return }

                let padY: CGFloat = 6
                let usableH = max(1, size.height - padY * 2)
                let hrSpan = max(6.0, hi - lo)
                let timeSpan = max(1.0, last.epoch - first.epoch)

                var line = Path()
                var area = Path()
                var firstPoint: CGPoint?

                for (index, point) in points.enumerated() {
                    let ratio = (point.epoch - first.epoch) / timeSpan
                    let x = size.width * CGFloat(ratio)
                    let norm = (point.bpm - lo) / hrSpan
                    let y = size.height - padY - CGFloat(norm) * usableH
                    let cgPoint = CGPoint(x: x, y: y)
                    if index == 0 {
                        line.move(to: cgPoint)
                        area.move(to: CGPoint(x: x, y: size.height))
                        area.addLine(to: cgPoint)
                        firstPoint = cgPoint
                    } else {
                        line.addLine(to: cgPoint)
                        area.addLine(to: cgPoint)
                    }
                }

                if let lastPoint = line.currentPoint {
                    area.addLine(to: CGPoint(x: lastPoint.x, y: size.height))
                    area.closeSubpath()
                    context.fill(
                        area,
                        with: .linearGradient(
                            Gradient(colors: [
                                WH.Color.accentRecoveryBlue.opacity(0.22),
                                WH.Color.accentRecoveryBlue.opacity(0.0),
                            ]),
                            startPoint: CGPoint(x: 0, y: 0),
                            endPoint: CGPoint(x: 0, y: size.height)
                        )
                    )
                }

                context.stroke(
                    line,
                    with: .color(WH.Color.accentRecoveryBlue),
                    style: StrokeStyle(lineWidth: 1.8, lineCap: .round, lineJoin: .round)
                )

                if points.count == 1, let dot = firstPoint {
                    let rect = CGRect(x: dot.x - 2, y: dot.y - 2, width: 4, height: 4)
                    context.fill(Path(ellipseIn: rect), with: .color(WH.Color.accentRecoveryBlue))
                }
            }
        }
    }

    private var nocturnalHrCard: some View {
        VStack(alignment: .leading, spacing: WH.Space.s3) {
            Text("NOCTURNAL HEART RATE")
                .whoopSectionLabel()

            if prepared.nocturnalHrPoints.isEmpty {
                Text("Nocturnal heart rate unavailable")
                    .font(WH.Font.caption)
                    .foregroundStyle(WH.Color.textSecondary)
                    .padding(.vertical, WH.Space.s2)
            } else {
                HStack(spacing: WH.Space.s3) {
                    hrStat(label: String(localized: "MIN"), value: prepared.hrMin)
                    hrStat(label: String(localized: "AVG"), value: prepared.hrAvg)
                    hrStat(label: String(localized: "MAX"), value: prepared.hrMax)
                }

                NocturnalHrCanvas(points: prepared.nocturnalHrPoints)
                    .equatable()
                    .frame(height: 76)
                    .background(
                        WH.Color.bgCanvasBottom.opacity(0.45),
                        in: RoundedRectangle(cornerRadius: WH.Radius.sm, style: .continuous)
                    )
                    .overlay(
                        RoundedRectangle(cornerRadius: WH.Radius.sm, style: .continuous)
                            .stroke(WH.Color.borderSubtle, lineWidth: 1)
                    )

                if let startLabel = prepared.hrStartLabel, let endLabel = prepared.hrEndLabel {
                    HStack {
                        Text(startLabel)
                        Spacer()
                        if let midLabel = prepared.hrMidLabel {
                            Text(midLabel)
                            Spacer()
                        }
                        Text(endLabel)
                    }
                    .font(WH.Font.numeric(11, bold: false))
                    .foregroundStyle(WH.Color.textTertiary)
                }
            }
        }
        .whCard()
    }

    private func hrStat(label: String, value: Double?) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(label)
                .font(WH.Font.sans(9.5, weight: .semibold))
                .tracking(WH.Tracking.label)
                .foregroundStyle(WH.Color.textSecondary)
            HStack(alignment: .firstTextBaseline, spacing: 3) {
                Text(value.map { "\(Int($0.rounded()))" } ?? "--")
                    .font(WH.Font.numeric(15, bold: true))
                    .foregroundStyle(WH.Color.textPrimary)
                Text("bpm")
                    .font(WH.Font.sans(9, weight: .semibold))
                    .foregroundStyle(WH.Color.textTertiary)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private static func nearestHr(to epoch: Double, in points: [NocturnalHrPoint]) -> Double? {
        guard !points.isEmpty else { return nil }
        var lo = 0
        var hi = points.count - 1
        while lo < hi {
            let mid = (lo + hi) / 2
            if points[mid].epoch < epoch {
                lo = mid + 1
            } else {
                hi = mid
            }
        }
        var best = points[lo]
        if lo > 0 {
            let previous = points[lo - 1]
            if abs(previous.epoch - epoch) < abs(best.epoch - epoch) {
                best = previous
            }
        }
        let nearest = best
        guard abs(nearest.epoch - epoch) <= 120 else { return nil }
        return nearest.bpm
    }

    private static func stageName(for stage: String) -> String {
        switch stage {
        case "wake": return String(localized: "Wake")
        case "rem": return String(localized: "REM")
        case "light": return String(localized: "Light")
        case "deep": return String(localized: "Deep")
        default: return String(localized: "Sleep")
        }
    }

    // MARK: - Networking & Helpers

    @MainActor
    private func refreshFromBackend(for targetDay: String) async {
        guard !isRefreshing else { return }
        isRefreshing = true
        defer { isRefreshing = false }
        if let updated = await ble.refreshSleepDetail(day: targetDay), targetDay == activeDay {
            detail = updated
            rebuildPreparedSleepData()
        }
    }

    private static func laneIndex(for stage: String) -> Int {
        switch stage {
        case "wake": return 0
        case "rem": return 1
        case "light": return 2
        case "deep": return 3
        default: return 2
        }
    }

    private static func stageColor(for stage: String) -> Color {
        switch stage {
        case "wake": return WH.Color.sleepWake
        case "rem": return WH.Color.sleepRem
        case "light": return WH.Color.sleepLight
        case "deep": return WH.Color.sleepDeep
        default: return WH.Color.sleepUnknown
        }
    }

    @MainActor
    private static func todayDayString() -> String {
        WH.Format.dayYMD.string(from: Date())
    }

    @MainActor
    private static func formatSleepWindow(start: String?, end: String?) -> String? {
        guard let start, let end,
              let s = BackendClient.parseISO8601(start),
              let e = BackendClient.parseISO8601(end) else {
            return nil
        }
        let sText = formatClock(epoch: Int64(s.rounded()))
        let eText = formatClock(epoch: Int64(e.rounded()))
        return "\(sText) → \(eText)"
    }

    @MainActor
    private static func formatClock(epoch: Int64) -> String {
        WH.Format.italianTimeHHmm.string(from: Date(timeIntervalSince1970: TimeInterval(epoch)))
    }

    private static func formatDurationHM(_ minutes: Double?) -> String? {
        guard let minutes, minutes > 0 else { return nil }
        let total = Int(minutes.rounded())
        let h = total / 60
        let m = total % 60
        if h > 0 {
            return "\(h)h \(m)m"
        }
        return "\(m)m"
    }

    private static func formatMinutes(_ minutes: Double?) -> String? {
        guard let minutes else { return nil }
        let total = max(0, Int(minutes.rounded()))
        if total >= 60 {
            return "\(total / 60)h \(total % 60)m"
        }
        return "\(total) min"
    }
}
