import SwiftUI
import WhoopStore

/// OpenStrap `Health` (*Health Monitor* — Tab 2):
/// - pull-to-refresh `syncAll(trigger: .pullToRefresh)`
/// - Top Card: 24h native 120fps Canvas HR waveform (`#67AEE6` smooth curve + vertical gradient fade, `00 · 06 · 12 · 18 · 24` ticks)
/// - 2-Column Biometric Grid: RHR, HRV (RMSSD), Respiratory Rate, Skin Temperature, Calories, Steps
/// - Zero `SpO2` or internal calorie method strings in consumer views.
struct HealthView: View {
    @ObservedObject var ble: WhoopBLEManager
    let selectedDay: String

    @State private var intraday: HrIntradayPayload?
    @State private var isLoadingIntraday = false
    @State private var preparedIntraday = PreparedHr24hData.empty

    private let gridColumns = [
        GridItem(.flexible(), spacing: WH.Space.s3),
        GridItem(.flexible(), spacing: WH.Space.s3),
    ]

    private var displayedDay: DailyMetricPayload? {
        ble.cachedDays.first(where: { $0.day == selectedDay })
    }

    private var activeDay: String {
        selectedDay.isEmpty ? (displayedDay?.day ?? Self.todayDayString()) : selectedDay
    }

    private var intradayTaskKey: String {
        "\(activeDay)-\(ble.lastMetricsSyncAt?.timeIntervalSince1970 ?? 0)"
    }

    var body: some View {
        ZStack {
            WhoopCanvasBackground()

            ScrollView(showsIndicators: false) {
                VStack(alignment: .leading, spacing: WH.Space.s4) {
                    InteractiveHr24hCard(
                        data: preparedIntraday,
                        isLoading: isLoadingIntraday
                    )
                    biometricGridSection
                }
                .padding(.horizontal, WH.Space.s4)
                .padding(.top, WH.Space.s3)
                .padding(.bottom, 96)
            }
            .refreshable {
                await ble.syncAll(trigger: .pullToRefresh)
                await ble.refreshBaselines(limit: 30)
                await loadIntraday(for: activeDay)
            }
        }
        .toolbar(.hidden, for: .navigationBar)
        .task(id: intradayTaskKey) {
            intraday = ble.cachedHrIntraday(day: activeDay)
            rebuildPreparedIntraday()
            if ble.cachedBaselines.isEmpty {
                await ble.refreshBaselines(limit: 30)
            }
            await loadIntraday(for: activeDay)
        }
    }

    // MARK: - Top Card: 24h HR Curve (Native 120fps Canvas + Isolated Scrubber)

    private struct PreparedHr24hPoint: Equatable {
        let x: CGFloat
        let hour: Double
        let bpm: Double
        let clockText: String
    }

    private struct PreparedHr24hData: Equatable {
        let points: [PreparedHr24hPoint]
        let minBpm: Int?
        let avgBpm: Int?
        let maxBpm: Int?
        let yMin: Double
        let yMax: Double
        let coveragePct: Int?

        static let empty = PreparedHr24hData(
            points: [],
            minBpm: nil,
            avgBpm: nil,
            maxBpm: nil,
            yMin: 40,
            yMax: 150,
            coveragePct: nil
        )
    }

    private enum Hr24hPlotLayout {
        static let height: CGFloat = 152
        static let leading: CGFloat = 2
        static let trailing: CGFloat = 28
        static let top: CGFloat = 10
        static let bottom: CGFloat = 22
    }

    /// Static, rasterized-once 24h HR Canvas. Equatable over `PreparedHr24hData`
    /// only so scrubbing never invalidates or redraws the curve.
    private struct StaticHr24hCanvas: View, Equatable {
        let data: PreparedHr24hData

        static func == (lhs: Self, rhs: Self) -> Bool {
            lhs.data == rhs.data
        }

        var body: some View {
            Canvas { context, size in
                let points = data.points
                guard points.count >= 2, size.width > 0, size.height > 0 else { return }

                let plotLeft = Hr24hPlotLayout.leading
                let plotRight = max(plotLeft + 1, size.width - Hr24hPlotLayout.trailing)
                let plotWidth = plotRight - plotLeft
                let plotTop = Hr24hPlotLayout.top
                let plotBottom = max(plotTop + 1, size.height - Hr24hPlotLayout.bottom)
                let plotHeight = plotBottom - plotTop
                let ySpan = max(1.0, data.yMax - data.yMin)

                // Subtle horizontal gridlines + trailing Y-axis BPM labels (max, mid, min)
                let yMid = (data.yMin + data.yMax) * 0.5
                let yTicks: [(Double, CGFloat)] = [
                    (data.yMax, plotTop),
                    (yMid, plotTop + plotHeight * 0.5),
                    (data.yMin, plotBottom),
                ]
                for (bpmValue, y) in yTicks {
                    var grid = Path()
                    grid.move(to: CGPoint(x: plotLeft, y: y))
                    grid.addLine(to: CGPoint(x: plotRight, y: y))
                    context.stroke(grid, with: .color(WH.Color.chartGridline), lineWidth: 1)

                    let label = Text("\(Int(bpmValue.rounded()))")
                        .font(WH.Font.numeric(10, bold: false))
                        .foregroundColor(WH.Color.textTertiary)
                    context.draw(
                        context.resolve(label),
                        at: CGPoint(x: size.width - 2, y: y),
                        anchor: .trailing
                    )
                }

                // X-axis ticks: 00 · 06 · 12 · 18 · 24
                let xTicks: [(String, CGFloat, UnitPoint)] = [
                    ("00", 0.0, .leading),
                    ("06", 0.25, .center),
                    ("12", 0.5, .center),
                    ("18", 0.75, .center),
                    ("24", 1.0, .trailing),
                ]
                let xLabelY = size.height - 6
                for (labelText, frac, anchor) in xTicks {
                    let x = plotLeft + plotWidth * frac
                    let resolved = context.resolve(
                        Text(labelText)
                            .font(WH.Font.numeric(10, bold: false))
                            .foregroundColor(WH.Color.textTertiary)
                    )
                    context.draw(resolved, at: CGPoint(x: x, y: xLabelY), anchor: anchor)
                }

                // Map data points to Canvas coordinates
                let coords: [CGPoint] = points.map { pt in
                    let px = plotLeft + plotWidth * pt.x
                    let normY = min(1.0, max(0.0, (pt.bpm - data.yMin) / ySpan))
                    let py = plotBottom - plotHeight * CGFloat(normY)
                    return CGPoint(x: px, y: py)
                }

                let linePath = Self.monotonePath(through: coords)

                var areaPath = linePath
                if let last = coords.last, let first = coords.first {
                    areaPath.addLine(to: CGPoint(x: last.x, y: plotBottom))
                    areaPath.addLine(to: CGPoint(x: first.x, y: plotBottom))
                    areaPath.closeSubpath()

                    context.fill(
                        areaPath,
                        with: .linearGradient(
                            Gradient(colors: [
                                WH.Color.accentRecoveryBlue.opacity(0.22),
                                WH.Color.accentRecoveryBlue.opacity(0.0),
                            ]),
                            startPoint: CGPoint(x: 0, y: plotTop),
                            endPoint: CGPoint(x: 0, y: plotBottom)
                        )
                    )
                }

                context.stroke(
                    linePath,
                    with: .color(WH.Color.accentRecoveryBlue),
                    style: StrokeStyle(lineWidth: 2, lineCap: .round, lineJoin: .round)
                )
            }
        }

        /// Monotone cubic Hermite spline (Fritsch-Carlson) for smooth, zero-overshoot curves.
        private static func monotonePath(through pts: [CGPoint]) -> Path {
            var path = Path()
            let n = pts.count
            guard n >= 2 else { return path }
            path.move(to: pts[0])
            if n == 2 {
                path.addLine(to: pts[1])
                return path
            }

            var dx = [CGFloat](repeating: 0, count: n - 1)
            var dy = [CGFloat](repeating: 0, count: n - 1)
            var slope = [CGFloat](repeating: 0, count: n - 1)
            for i in 0..<(n - 1) {
                dx[i] = max(1e-4, pts[i + 1].x - pts[i].x)
                dy[i] = pts[i + 1].y - pts[i].y
                slope[i] = dy[i] / dx[i]
            }

            var tangent = [CGFloat](repeating: 0, count: n)
            tangent[0] = slope[0]
            tangent[n - 1] = slope[n - 2]
            for i in 1..<(n - 1) {
                if slope[i - 1] * slope[i] <= 0 {
                    tangent[i] = 0
                } else {
                    let w1 = 2 * dx[i] + dx[i - 1]
                    let w2 = dx[i] + 2 * dx[i - 1]
                    tangent[i] = (w1 + w2) / (w1 / slope[i - 1] + w2 / slope[i])
                }
            }

            for i in 0..<(n - 1) {
                let h = dx[i]
                let c1 = CGPoint(x: pts[i].x + h / 3, y: pts[i].y + tangent[i] * h / 3)
                let c2 = CGPoint(x: pts[i + 1].x - h / 3, y: pts[i + 1].y - tangent[i + 1] * h / 3)
                path.addCurve(to: pts[i + 1], control1: c1, control2: c2)
            }
            return path
        }
    }

    /// Self-contained 120fps 24h HR card owning `scrubbedIndex` internally,
    /// so scrubbing NEVER invalidates `HealthView` or the 6 biometric tiles below.
    private struct InteractiveHr24hCard: View {
        let data: PreparedHr24hData
        let isLoading: Bool

        @State private var scrubbedIndex: Int?

        var body: some View {
            let scrubbedPoint: PreparedHr24hPoint? = {
                guard let idx = scrubbedIndex, data.points.indices.contains(idx) else { return nil }
                return data.points[idx]
            }()

            VStack(alignment: .leading, spacing: WH.Space.s3) {
                HStack(alignment: .top) {
                    VStack(alignment: .leading, spacing: 3) {
                        Text("24H HR CURVE")
                            .whoopSectionLabel()
                        if let cov = data.coveragePct {
                            Text(String(format: String(localized: "Coverage %d%%"), cov))
                                .font(WH.Font.sans(11, weight: .medium))
                                .foregroundStyle(WH.Color.textTertiary)
                        }
                    }

                    Spacer()

                    if isLoading && data.points.isEmpty {
                        ProgressView()
                            .controlSize(.mini)
                            .tint(WH.Color.accentRecoveryBlue)
                    } else if let scrubbedPoint {
                        HStack(spacing: 12) {
                            hrHeaderStat(label: String(localized: "TIME"), value: scrubbedPoint.clockText, tint: WH.Color.textPrimary)
                            hrHeaderStat(
                                label: String(localized: "HR"),
                                value: "\(Int(scrubbedPoint.bpm.rounded())) bpm",
                                tint: WH.Color.accentRecoveryBlue
                            )
                        }
                    } else {
                        HStack(spacing: 12) {
                            hrHeaderStat(label: String(localized: "MIN"), value: data.minBpm.map(String.init) ?? "--", tint: WH.Color.textPrimary)
                            hrHeaderStat(label: String(localized: "AVG"), value: data.avgBpm.map(String.init) ?? "--", tint: WH.Color.textPrimary)
                            hrHeaderStat(label: String(localized: "MAX"), value: data.maxBpm.map(String.init) ?? "--", tint: WH.Color.textPrimary)
                        }
                    }
                }

                if data.points.count >= 2 {
                    ZStack {
                        StaticHr24hCanvas(data: data)
                            .equatable()

                        if let scrubbedPoint {
                            GeometryReader { geo in
                                let plotLeft = Hr24hPlotLayout.leading
                                let plotRight = max(plotLeft + 1, geo.size.width - Hr24hPlotLayout.trailing)
                                let plotWidth = plotRight - plotLeft
                                let plotTop = Hr24hPlotLayout.top
                                let plotBottom = max(plotTop + 1, geo.size.height - Hr24hPlotLayout.bottom)
                                let plotHeight = plotBottom - plotTop
                                let ySpan = max(1.0, data.yMax - data.yMin)

                                let px = plotLeft + plotWidth * scrubbedPoint.x
                                let normY = min(1.0, max(0.0, (scrubbedPoint.bpm - data.yMin) / ySpan))
                                let py = plotBottom - plotHeight * CGFloat(normY)

                                ZStack {
                                    Rectangle()
                                        .fill(WH.Color.textPrimary.opacity(0.55))
                                        .frame(width: 1, height: plotHeight)
                                        .position(x: px, y: plotTop + plotHeight * 0.5)

                                    Circle()
                                        .fill(WH.Color.accentRecoveryBlue.opacity(0.32))
                                        .frame(width: 16, height: 16)
                                        .position(x: px, y: py)

                                    Circle()
                                        .fill(WH.Color.accentRecoveryBlue)
                                        .frame(width: 9, height: 9)
                                        .position(x: px, y: py)

                                    Circle()
                                        .fill(WH.Color.textPrimary)
                                        .frame(width: 4.5, height: 4.5)
                                        .position(x: px, y: py)
                                }
                            }
                            .allowsHitTesting(false)
                        }

                        HorizontalScrubOverlay(
                            onScrubChanged: { fraction in
                                guard !data.points.isEmpty else { return }
                                let idx = Self.nearestIndex(to: fraction, in: data.points)
                                if idx != scrubbedIndex {
                                    scrubbedIndex = idx
                                }
                            },
                            onScrubEnded: {
                                if scrubbedIndex != nil {
                                    scrubbedIndex = nil
                                }
                            }
                        )
                        .padding(.leading, Hr24hPlotLayout.leading)
                        .padding(.trailing, Hr24hPlotLayout.trailing)
                    }
                    .frame(height: Hr24hPlotLayout.height)
                } else if isLoading {
                    HStack(spacing: 8) {
                        ProgressView()
                            .tint(WH.Color.accentRecoveryBlue)
                        Text("Loading HR curve...")
                            .font(WH.Font.caption)
                            .foregroundStyle(WH.Color.textSecondary)
                    }
                    .frame(maxWidth: .infinity, minHeight: 88, alignment: .center)
                } else {
                    VStack(alignment: .leading, spacing: 5) {
                        Text("24h HR curve unavailable offline")
                            .font(WH.Font.bodySemibold)
                            .foregroundStyle(WH.Color.textPrimary)
                        Text("Pull down when connected to the server to view intraday heart rate.")
                            .font(WH.Font.caption)
                            .foregroundStyle(WH.Color.textSecondary)
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.vertical, WH.Space.s2)
                }
            }
            .whCard()
            .onChange(of: data) { _ in
                if scrubbedIndex != nil {
                    scrubbedIndex = nil
                }
            }
        }

        private func hrHeaderStat(label: String, value: String, tint: Color) -> some View {
            VStack(alignment: .trailing, spacing: 1) {
                Text(label)
                    .font(WH.Font.sans(9, weight: .semibold))
                    .tracking(WH.Tracking.label)
                    .foregroundStyle(WH.Color.textTertiary)
                Text(value)
                    .font(WH.Font.numeric(15, bold: true))
                    .foregroundStyle(tint)
            }
        }

        /// O(log N) binary search for the point whose normalized `x` is closest to `fraction`.
        private static func nearestIndex(to fraction: CGFloat, in points: [PreparedHr24hPoint]) -> Int {
            var lo = 0
            var hi = points.count - 1
            while lo < hi {
                let mid = (lo + hi) / 2
                if points[mid].x < fraction {
                    lo = mid + 1
                } else {
                    hi = mid
                }
            }
            if lo > 0, abs(points[lo - 1].x - fraction) < abs(points[lo].x - fraction) {
                return lo - 1
            }
            return lo
        }
    }

    @MainActor
    private func rebuildPreparedIntraday() {
        guard let payload = intraday, !payload.points.isEmpty else {
            preparedIntraday = .empty
            return
        }

        let dayStartEpoch = Self.dayStartEpoch(for: payload.day, tzOffsetMin: payload.tzOffsetMin)
        var points: [PreparedHr24hPoint] = []
        points.reserveCapacity(payload.points.count)

        var rawMin = Double.greatestFiniteMagnitude
        var rawMax = -Double.greatestFiniteMagnitude

        for pt in payload.points {
            guard let ts = BackendClient.parseISO8601(pt.ts),
                  pt.avgBpm >= 30, pt.avgBpm <= 230 else { continue }
            let rawHour = (ts - dayStartEpoch) / 3600.0
            guard rawHour >= 0, rawHour <= 24.05 else { continue }
            let hour = min(24.0, rawHour)
            let totalMinutes = min(23 * 60 + 59, max(0, Int((hour * 60.0).rounded())))
            let clockText = String(format: "%02d:%02d", totalMinutes / 60, totalMinutes % 60)
            points.append(
                PreparedHr24hPoint(
                    x: CGFloat(hour / 24.0),
                    hour: hour,
                    bpm: pt.avgBpm,
                    clockText: clockText
                )
            )
            if pt.avgBpm < rawMin { rawMin = pt.avgBpm }
            if pt.avgBpm > rawMax { rawMax = pt.avgBpm }
        }

        points.sort { $0.hour < $1.hour }

        let yMin = points.isEmpty ? 40.0 : max(35.0, floor(rawMin / 10.0) * 10.0 - 5.0)
        let yMax = points.isEmpty ? 150.0 : max(yMin + 10.0, min(220.0, ceil(rawMax / 10.0) * 10.0 + 5.0))

        preparedIntraday = PreparedHr24hData(
            points: points,
            minBpm: payload.minBpm,
            avgBpm: payload.avgBpm.map { Int($0.rounded()) },
            maxBpm: payload.maxBpm,
            yMin: yMin,
            yMax: yMax,
            coveragePct: payload.coveragePct > 0 ? Int(payload.coveragePct.rounded()) : nil
        )
    }

    // MARK: - 2-Column Biometric Grid (Zero SpO2)

    private var biometricGridSection: some View {
        VStack(alignment: .leading, spacing: WH.Space.s3) {
            Text("DAILY BIOMETRICS")
                .whoopSectionLabel()

            LazyVGrid(columns: gridColumns, spacing: WH.Space.s3) {
                rhrTile(day: displayedDay)
                hrvTile(day: displayedDay)
                respRateTile(day: displayedDay)
                skinTempTile(day: displayedDay)
                caloriesTile(day: displayedDay)
                stepsTile(day: displayedDay)
            }
        }
    }

    // 1. Resting HR (RHR)
    private func rhrTile(day: DailyMetricPayload?) -> some View {
        let value = day?.restingHr
        let base = ble.baseline(for: "rhr", day: activeDay)
        let eval = evaluateLinearRange(value: value, baseline: base, floor: 1.5)
        let band = linearBand(baseline: base, floor: 1.5)
        let bandCaption: String? = {
            guard let mean = base?.ewmaMean, base?.confidence != "calibrating" else { return nil }
            return String(format: String(localized: "Avg %d bpm"), Int(mean.rounded()))
        }()
        let rangeText: String? = band.map {
            String(format: String(localized: "Range %d–%d bpm"), Int($0.low.rounded()), Int($0.high.rounded()))
        }

        return rangeBiometricCard(
            title: String(localized: "RESTING HR"),
            value: value.map { "\(Int($0.rounded()))" } ?? "--",
            unit: "bpm",
            rangeText: rangeText,
            positionValue: value,
            band: band,
            status: eval,
            caption: bandCaption
        )
    }

    // 2. HRV (RMSSD)
    private func hrvTile(day: DailyMetricPayload?) -> some View {
        let hrv = day?.avgHrv
        let lnVal = day?.lnRmssd ?? hrv.flatMap { $0 > 0 ? log($0) : nil }
        let base = ble.baseline(for: "ln_rmssd", day: activeDay)
        let eval = evaluateLinearRange(value: lnVal, baseline: base, floor: 0.08)
        let band = linearBand(baseline: base, floor: 0.08)
        let bandCaption: String? = {
            guard let mean = base?.ewmaMean, base?.confidence != "calibrating" else { return nil }
            let centerMs = Int(exp(mean).rounded())
            return String(format: String(localized: "Avg %d ms"), centerMs)
        }()
        let rangeText: String? = band.map {
            String(format: String(localized: "Range %d–%d ms"), Int(exp($0.low).rounded()), Int(exp($0.high).rounded()))
        }

        return rangeBiometricCard(
            title: String(localized: "HRV (RMSSD)"),
            value: hrv.map { "\(Int($0.rounded()))" } ?? "--",
            unit: "ms",
            rangeText: rangeText,
            positionValue: lnVal,
            band: band,
            status: eval,
            caption: bandCaption
        )
    }

    // 3. Respiratory Rate
    private func respRateTile(day: DailyMetricPayload?) -> some View {
        let value = day?.respRateBpm
        let base = ble.baseline(for: "resp_rate", day: activeDay)
        let eval = evaluateLinearRange(value: value, baseline: base, floor: 0.5)
        let band = linearBand(baseline: base, floor: 0.5)
        let bandCaption: String? = {
            guard let mean = base?.ewmaMean, base?.confidence != "calibrating" else { return nil }
            return String(format: String(localized: "Avg %.1f"), mean)
        }()
        let rangeText: String? = band.map {
            String(format: String(localized: "Range %.1f–%.1f"), $0.low, $0.high)
        }

        return rangeBiometricCard(
            title: String(localized: "RESPIRATORY RATE"),
            value: value.map { String(format: "%.1f", $0) } ?? "--",
            unit: String(localized: "breaths/min"),
            rangeText: rangeText,
            positionValue: value,
            band: band,
            status: eval,
            caption: bandCaption
        )
    }

    // 4. Skin temperature (calm consumer status; zero SpO2)
    private func skinTempTile(day: DailyMetricPayload?) -> some View {
        let z = day?.skinTempDevZ
        let base = ble.baseline(for: "skin_temp", day: activeDay)
        let confidence = base?.confidence.lowercased() ?? "low"

        let headlineStatus: String
        let pillState: RangeStatus
        if z == nil || confidence == "calibrating" {
            headlineStatus = String(localized: "Calibrating")
            pillState = .calibrating
        } else if let z {
            if confidence == "low" {
                if abs(z) <= 1.8 {
                    headlineStatus = String(localized: "Within norm")
                    pillState = .inRange
                } else {
                    headlineStatus = String(localized: "Slight deviation")
                    pillState = .outsideCalm(String(localized: "Refining"))
                }
            } else {
                if abs(z) <= 1.0 {
                    headlineStatus = String(localized: "Within norm")
                    pillState = .inRange
                } else if abs(z) <= 1.5 {
                    headlineStatus = String(localized: "Slight var.")
                    pillState = .inRange
                } else if z > 1.5 {
                    headlineStatus = String(localized: "Above avg")
                    pillState = .outsideCalm(String(localized: "Above range"))
                } else {
                    headlineStatus = String(localized: "Below avg")
                    pillState = .outsideCalm(String(localized: "Below range"))
                }
            }
        } else {
            headlineStatus = String(localized: "Calibrating")
            pillState = .calibrating
        }

        let subtleDetail: String? = {
            guard let z else { return String(localized: "Calibrating range") }
            let sign = z >= 0 ? "+" : ""
            if confidence == "low" {
                return String(format: String(localized: "z %@%.1f • initial"), sign, z)
            }
            return String(format: "z %@%.1f", sign, z)
        }()

        return VStack(alignment: .leading, spacing: 8) {
            Text("SKIN TEMP")
                .font(WH.Font.sans(10, weight: .semibold))
                .tracking(WH.Tracking.label)
                .foregroundStyle(WH.Color.textSecondary)
                .lineLimit(1)

            Text(headlineStatus)
                .font(WH.Font.sans(18, weight: .bold))
                .foregroundStyle(WH.Color.textPrimary)
                .lineLimit(1)
                .minimumScaleFactor(0.8)

            rangePillView(for: pillState)

            Spacer(minLength: 0)

            if let subtleDetail {
                Text(subtleDetail)
                    .font(WH.Font.numeric(11, bold: false))
                    .foregroundStyle(WH.Color.textTertiary)
                    .lineLimit(1)
            }
        }
        .frame(maxWidth: .infinity, minHeight: 130, alignment: .leading)
        .whCard()
    }

    // 5. Calories (zero internal calorie method strings)
    private func caloriesTile(day: DailyMetricPayload?) -> some View {
        let total = day?.caloriesKcal
        let isProvisional = day?.provisional == true
        let bmr = Self.metadataNumber(day?.metadata, key: "calories_bmr_kcal")
        let activeTotal = Self.metadataNumber(day?.metadata, key: "calories_active_kcal")
        let workouts = Self.metadataNumber(day?.metadata, key: "calories_workouts_kcal")

        let dailyValue = max(0, (activeTotal ?? 0) - max(0, workouts ?? 0))
        let workoutValue = max(0, workouts ?? 0)
        let compositionSegments: [CompositionSegment] = {
            guard let bmr else { return [] }
            var segments: [CompositionSegment] = []
            if bmr > 0 {
                segments.append(CompositionSegment(value: bmr, color: WH.Color.sleepLight))
            }
            if dailyValue > 0 {
                segments.append(CompositionSegment(value: dailyValue, color: WH.Color.accentTeal))
            }
            if workoutValue > 0 {
                segments.append(CompositionSegment(value: workoutValue, color: WH.Color.accentRecoveryBlue))
            }
            return segments
        }()

        let breakdownCaption: String? = {
            guard let bmr else { return nil }
            let wk = max(0, workouts ?? 0)
            let daily = max(0, (activeTotal ?? 0) - wk)
            var parts = [String(format: String(localized: "BMR %d"), Int(bmr.rounded()))]
            if daily >= 1 {
                parts.append(String(format: String(localized: "Daily %d"), Int(daily.rounded())))
            }
            if wk >= 1 {
                parts.append(String(format: String(localized: "Workout %d"), Int(wk.rounded())))
            }
            return parts.joined(separator: " · ")
        }()

        return VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 4) {
                Text("CALORIES")
                    .font(WH.Font.sans(10, weight: .semibold))
                    .tracking(WH.Tracking.label)
                    .foregroundStyle(WH.Color.textSecondary)
                Spacer(minLength: 2)
                if isProvisional {
                    Text("Partial")
                        .font(WH.Font.sans(9.5, weight: .semibold))
                        .foregroundStyle(WH.Color.pillarStrain)
                        .padding(.horizontal, 7)
                        .padding(.vertical, 2)
                        .background(WH.Color.pillarStrain.opacity(0.14), in: Capsule())
                }
            }

            HStack(alignment: .firstTextBaseline, spacing: 4) {
                Text(total.map { Self.formatInteger(Int($0.rounded())) } ?? "--")
                    .font(WH.Font.numeric(24, bold: true))
                    .foregroundStyle(WH.Color.textPrimary)
                    .lineLimit(1)
                    .minimumScaleFactor(0.75)
                Text("kcal")
                    .font(WH.Font.sans(11, weight: .medium))
                    .foregroundStyle(WH.Color.textSecondary)
            }

            Spacer(minLength: 0)

            compositionBar(compositionSegments, height: 5)

            Text(breakdownCaption ?? (isProvisional ? String(localized: "Updating") : String(localized: "Daily total")))
                .font(WH.Font.sans(10.5, weight: .medium))
                .foregroundStyle(WH.Color.textTertiary)
                .lineLimit(2)
        }
        .frame(maxWidth: .infinity, minHeight: 130, alignment: .leading)
        .whCard()
    }

    // 6. Steps (hybrid_steps + transparent iPhone + Strap caption)
    private func stepsTile(day: DailyMetricPayload?) -> some View {
        let steps = day?.hybridSteps
        let iphoneSteps = Self.metadataNumber(day?.metadata, key: "steps_coremotion")
        let whoopSteps = Self.metadataNumber(day?.metadata, key: "steps_whoop_aux")
        let iphoneValue = max(0, iphoneSteps ?? 0)
        let whoopValue = max(0, whoopSteps ?? 0)
        let compositionSegments: [CompositionSegment] = {
            var segments: [CompositionSegment] = []
            if iphoneValue > 0 {
                segments.append(CompositionSegment(value: iphoneValue, color: WH.Color.accentTeal))
            }
            if whoopValue > 0 {
                segments.append(CompositionSegment(value: whoopValue, color: WH.Color.accentRecoveryBlue))
            }
            return segments
        }()

        let sourceCaption: String = {
            let hasPhone = (iphoneSteps ?? 0) > 0
            let hasWhoop = (whoopSteps ?? 0) > 0
            if hasPhone && hasWhoop {
                return String(localized: "iPhone + Strap")
            } else if hasPhone {
                return "iPhone (CoreMotion)"
            } else if hasWhoop {
                return String(localized: "Wrist Strap")
            }
            return steps != nil ? String(localized: "iPhone + Strap") : String(localized: "Waiting for data")
        }()

        return VStack(alignment: .leading, spacing: 8) {
            Text("STEPS")
                .font(WH.Font.sans(10, weight: .semibold))
                .tracking(WH.Tracking.label)
                .foregroundStyle(WH.Color.textSecondary)

            HStack(alignment: .firstTextBaseline, spacing: 4) {
                Text(steps.map { Self.formatInteger($0) } ?? "--")
                    .font(WH.Font.numeric(24, bold: true))
                    .foregroundStyle(WH.Color.textPrimary)
                    .lineLimit(1)
                    .minimumScaleFactor(0.75)
                Text("steps")
                    .font(WH.Font.sans(11, weight: .medium))
                    .foregroundStyle(WH.Color.textSecondary)
            }

            Spacer(minLength: 0)

            compositionBar(compositionSegments, height: 5)

            HStack(spacing: 5) {
                Image(systemName: "figure.walk")
                    .font(.system(size: 10, weight: .semibold))
                    .foregroundStyle(WH.Color.accentTeal)
                Text(sourceCaption)
                    .font(WH.Font.sans(10.5, weight: .medium))
                    .foregroundStyle(WH.Color.textTertiary)
                    .lineLimit(1)
            }
        }
        .frame(maxWidth: .infinity, minHeight: 130, alignment: .leading)
        .whCard()
    }

    // MARK: - Reusable Biometric Card & Range Pill

    private enum RangeStatus {
        case inRange
        case outsideCalm(String)
        case calibrating
        case unavailable
    }

    private struct CompositionSegment {
        let value: Double
        let color: Color
    }

    private func linearBand(
        baseline: BaselineItemPayload?,
        floor: Double
    ) -> (low: Double, high: Double)? {
        guard let baseline, let mean = baseline.ewmaMean, baseline.confidence != "calibrating" else {
            return nil
        }
        let sigma = max(floor, baseline.madSigma ?? floor)
        let delta = 1.5 * sigma
        return (mean - delta, mean + delta)
    }

    private func rangeBiometricCard(
        title: String,
        value: String,
        unit: String,
        rangeText: String?,
        positionValue: Double?,
        band: (low: Double, high: Double)?,
        status: RangeStatus,
        caption: String?
    ) -> some View {
        VStack(alignment: .leading, spacing: 7) {
            Text(title)
                .font(WH.Font.sans(10, weight: .semibold))
                .tracking(WH.Tracking.label)
                .foregroundStyle(WH.Color.textSecondary)
                .lineLimit(1)

            HStack(alignment: .firstTextBaseline, spacing: 4) {
                Text(value)
                    .font(WH.Font.numeric(24, bold: true))
                    .foregroundStyle(WH.Color.textPrimary)
                    .lineLimit(1)
                    .minimumScaleFactor(0.75)
                Text(unit)
                    .font(WH.Font.sans(11, weight: .medium))
                    .foregroundStyle(WH.Color.textSecondary)
                    .lineLimit(1)
            }

            personalRangeBar(value: positionValue, band: band)

            if let rangeText {
                Text(rangeText)
                    .font(WH.Font.numeric(11, bold: false))
                    .foregroundStyle(WH.Color.textSecondary)
                    .lineLimit(1)
                    .minimumScaleFactor(0.8)
            }

            Spacer(minLength: 0)

            statusCaption(for: status)

            if let caption {
                Text(caption)
                    .font(WH.Font.numeric(11, bold: false))
                    .foregroundStyle(WH.Color.textTertiary)
                    .lineLimit(1)
            }
        }
        .frame(maxWidth: .infinity, minHeight: 130, alignment: .leading)
        .whCard()
    }

    private func personalRangeBar(
        value: Double?,
        band: (low: Double, high: Double)?
    ) -> some View {
        GeometryReader { geo in
            let width = max(1, geo.size.width)
            let barHeight: CGFloat = 6
            ZStack(alignment: .leading) {
                Capsule()
                    .fill(WH.Color.bgSurfaceSubtle)
                    .frame(height: barHeight)

                if let band {
                    let span = max(1e-6, band.high - band.low)
                    let domainSpan = span * 2.5
                    let domainLow = band.low - 0.75 * span
                    RoundedRectangle(cornerRadius: 3, style: .continuous)
                        .fill(WH.Color.accentTeal.opacity(0.32))
                        .overlay(
                            RoundedRectangle(cornerRadius: 3, style: .continuous)
                                .stroke(WH.Color.accentTeal.opacity(0.28), lineWidth: 1)
                        )
                        .frame(width: width * 0.4, height: barHeight)
                        .offset(x: width * 0.3)

                    if let value {
                        let inside = value >= band.low && value <= band.high
                        let raw = (value - domainLow) / domainSpan
                        let clamped = min(0.96, max(0.04, raw))
                        Circle()
                            .fill(inside ? WH.Color.textPrimary : WH.Color.recoveryMid)
                            .frame(width: 8, height: 8)
                            .overlay(
                                Circle()
                                    .stroke(
                                        inside ? WH.Color.accentTeal : WH.Color.recoveryMid.opacity(0.55),
                                        lineWidth: 1.2
                                    )
                            )
                            .position(x: width * CGFloat(clamped), y: barHeight / 2)
                    }
                }
            }
            .frame(width: width, height: barHeight, alignment: .leading)
        }
        .frame(height: 6)
    }

    @ViewBuilder
    private func statusCaption(for status: RangeStatus) -> some View {
        switch status {
        case .inRange:
            statusCaptionRow(text: String(localized: "In range"), color: WH.Color.accentTeal)
        case .outsideCalm(let label):
            statusCaptionRow(text: label, color: WH.Color.recoveryMid)
        case .calibrating:
            statusCaptionRow(text: String(localized: "Calibrating"), color: WH.Color.textSecondary)
        case .unavailable:
            EmptyView()
        }
    }

    private func statusCaptionRow(text: String, color: Color) -> some View {
        HStack(spacing: 5) {
            Circle()
                .fill(color)
                .frame(width: 5, height: 5)
            Text(text)
                .font(WH.Font.sans(10.5, weight: .semibold))
                .foregroundStyle(color)
                .lineLimit(1)
        }
    }

    private func compositionBar(_ segments: [CompositionSegment], height: CGFloat) -> some View {
        let total = max(1e-6, segments.reduce(0) { $0 + max(0, $1.value) })
        return GeometryReader { geo in
            let gap: CGFloat = 2
            let usable = max(1, geo.size.width - gap * CGFloat(max(0, segments.count - 1)))
            ZStack(alignment: .leading) {
                Capsule()
                    .fill(WH.Color.bgSurfaceSubtle)
                    .frame(height: height)
                if !segments.isEmpty {
                    HStack(spacing: gap) {
                        ForEach(segments.indices, id: \.self) { index in
                            let segment = segments[index]
                            RoundedRectangle(cornerRadius: height / 2, style: .continuous)
                                .fill(segment.color)
                                .frame(width: usable * CGFloat(max(0, segment.value) / total))
                        }
                    }
                }
            }
            .frame(width: geo.size.width, height: height, alignment: .leading)
        }
        .frame(height: height)
    }

    private func evaluateLinearRange(
        value: Double?,
        baseline: BaselineItemPayload?,
        floor: Double
    ) -> RangeStatus {
        guard let value else { return .unavailable }
        guard let baseline, let mean = baseline.ewmaMean else { return .unavailable }
        if baseline.confidence == "calibrating" {
            return .calibrating
        }
        let sigma = max(floor, baseline.madSigma ?? floor)
        let diff = value - mean
        if abs(diff) <= 1.5 * sigma {
            return .inRange
        }
        return .outsideCalm(diff > 0 ? String(localized: "Above range") : String(localized: "Below range"))
    }

    private func biometricCard(
        title: String,
        value: String,
        unit: String,
        status: RangeStatus,
        caption: String?
    ) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(title)
                .font(WH.Font.sans(10, weight: .semibold))
                .tracking(WH.Tracking.label)
                .foregroundStyle(WH.Color.textSecondary)
                .lineLimit(1)

            HStack(alignment: .firstTextBaseline, spacing: 4) {
                Text(value)
                    .font(WH.Font.numeric(24, bold: true))
                    .foregroundStyle(WH.Color.textPrimary)
                    .lineLimit(1)
                    .minimumScaleFactor(0.75)
                Text(unit)
                    .font(WH.Font.sans(11, weight: .medium))
                    .foregroundStyle(WH.Color.textSecondary)
                    .lineLimit(1)
            }

            rangePillView(for: status)

            Spacer(minLength: 0)

            if let caption {
                Text(caption)
                    .font(WH.Font.numeric(11, bold: false))
                    .foregroundStyle(WH.Color.textTertiary)
                    .lineLimit(1)
            }
        }
        .frame(maxWidth: .infinity, minHeight: 130, alignment: .leading)
        .whCard()
    }

    @ViewBuilder
    private func rangePillView(for status: RangeStatus) -> some View {
        switch status {
        case .inRange:
            WhoopInRangePill()
        case .outsideCalm(let label):
            calmStatusPill(
                text: label,
                tint: WH.Color.recoveryMid,
                bg: WH.Color.recoveryMidBg,
                border: WH.Color.recoveryMid.opacity(0.28)
            )
        case .calibrating:
            calmStatusPill(
                text: String(localized: "Calibrating"),
                tint: WH.Color.textSecondary,
                bg: WH.Color.bgSurfaceElevated,
                border: WH.Color.borderDefault
            )
        case .unavailable:
            EmptyView()
        }
    }

    private func calmStatusPill(text: String, tint: Color, bg: Color, border: Color) -> some View {
        Text(text)
            .font(WH.Font.sans(10.5, weight: .semibold))
            .foregroundStyle(tint)
            .padding(.horizontal, 8)
            .padding(.vertical, 3.5)
            .background(bg, in: Capsule())
            .overlay(Capsule().stroke(border, lineWidth: 1))
            .lineLimit(1)
    }

    // MARK: - Networking & Helpers

    @MainActor
    private func loadIntraday(for targetDay: String) async {
        isLoadingIntraday = true
        let fetched = await ble.fetchHrIntraday(day: targetDay, bucketMin: 5)
        if targetDay == activeDay {
            intraday = fetched
            rebuildPreparedIntraday()
        }
        isLoadingIntraday = false
    }

    @MainActor
    private static func todayDayString() -> String {
        WH.Format.dayYMD.string(from: Date())
    }

    private static let gregorianCalendar = Calendar(identifier: .gregorian)

    private static func dayStartEpoch(for dayString: String, tzOffsetMin: Int) -> TimeInterval {
        let parts = dayString.split(separator: "-")
        guard parts.count == 3,
              let year = Int(parts[0]),
              let month = Int(parts[1]),
              let day = Int(parts[2]) else {
            return 0
        }
        var components = DateComponents()
        components.calendar = gregorianCalendar
        components.timeZone = TimeZone(secondsFromGMT: tzOffsetMin * 60) ?? .current
        components.year = year
        components.month = month
        components.day = day
        return components.date?.timeIntervalSince1970 ?? 0
    }

    private static func metadataNumber(_ metadata: [String: JSONValue]?, key: String) -> Double? {
        guard let value = metadata?[key] else { return nil }
        if case .number(let n) = value {
            return n
        }
        return nil
    }

    @MainActor
    private static func formatInteger(_ value: Int) -> String {
        WH.Format.integer.string(from: NSNumber(value: value)) ?? "\(value)"
    }
}
