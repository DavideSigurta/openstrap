import SwiftUI
import UIKit
import WhoopStore

/// OpenStrap `Workouts` tab (Tab 3):
/// - Idle: category picker + live workout start + retroactive logging + clickable `WhoopActivityRow` history
/// - Active: live HR Zone ring (Z1–Z5 from profile HRmax), elapsed timer, horizontal zone bars
/// - Post-session sheet: active/paused duration summary, sRPE (1–10), HRR recovery protocol, tags, notes
/// - Clickable detail: opens `WorkoutDetailView` with 1Hz HR waveform, Z1–Z5 bars, and KPI grid
struct WorkoutView: View {
    @ObservedObject var ble: WhoopBLEManager
    @ObservedObject var session: WorkoutSessionManager

    @State private var selectedWorkoutDetail: WorkoutDetailItem?
    @State private var showRetroactiveSheet = false
    @State private var retroCategory: WorkoutCategory = .strength
    @State private var retroStartDate: Date = Date().addingTimeInterval(-3600)
    @State private var retroEndDate: Date = Date()
    @State private var retroSrpe: Int? = nil
    @State private var retroSelectedTags: Set<String> = []
    @State private var retroNotes: String = ""
    @State private var sportDragOffset: CGFloat = 0

    private let columns = [
        GridItem(.flexible(), spacing: WH.Space.s2),
        GridItem(.flexible(), spacing: WH.Space.s2),
    ]

    private var recoveryProtocols: [(id: String, label: String)] {
        [
            ("unknown", "N/A"),
            ("active", String(localized: "Active")),
            ("passive", String(localized: "Passive")),
        ]
    }

    var body: some View {
        ZStack {
            WhoopCanvasBackground()

            if session.isActive {
                activeWorkoutBody
            } else {
                idleSetupBody
            }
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
        .sheet(isPresented: $session.showSaveSheet) {
            postWorkoutSheet
                .preferredColorScheme(.dark)
        }
        .sheet(isPresented: $showRetroactiveSheet) {
            retroactiveWorkoutSheet
                .preferredColorScheme(.dark)
        }
        .toolbar(.hidden, for: .navigationBar)
    }

    // MARK: - Idle Setup & Clickable Workout History (Native List for Swipe-to-Delete)

    private var idleSetupBody: some View {
        let serverLookup = WorkoutHistoryRow.serverWorkoutsLookup(from: ble.cachedDays)

        return List {
            Section {
                VStack(alignment: .leading, spacing: WH.Space.s4) {
                    VStack(alignment: .leading, spacing: 4) {
                        Text("WORKOUTS")
                            .whoopSectionLabel(color: WH.Color.pillarStrain)
                        Text("Start activity")
                            .font(WH.Font.title)
                            .foregroundStyle(WH.Color.textPrimary)
                        Text("Track duration, real-time heart rate zones, and perceived exertion. For strength training, enable HR Broadcast from the strap panel.")
                            .font(WH.Font.caption)
                            .foregroundStyle(WH.Color.textSecondary)
                    }

                    // Isolated leaf notice when strap is disconnected/scanning (never invalidates idleSetupBody or sportSlider)
                    WorkoutStrapNotice(telemetry: ble.telemetry)

                    // Primary Start CTA
                    Button {
                        session.start {
                            ble.telemetry.snapshot.heartRate
                        }
                    } label: {
                        HStack(spacing: 8) {
                            Image(systemName: "play.fill")
                                .font(.system(size: 12, weight: .bold))
                            Text(String(format: String(localized: "START %@"), session.selectedCategory.localizedLabel.uppercased()))
                                .font(WH.Font.sans(14, weight: .bold))
                                .tracking(WH.Tracking.wide)
                        }
                        .frame(maxWidth: .infinity)
                        .padding(.vertical, 15)
                        .background(WH.Color.pillarStrain, in: RoundedRectangle(cornerRadius: WH.Radius.inner, style: .continuous))
                        .foregroundStyle(.black)
                    }
                    .buttonStyle(.plain)

                    // Secondary Retroactive CTA
                    Button {
                        openRetroactiveSheet()
                    } label: {
                        HStack(spacing: 8) {
                            Image(systemName: "plus")
                                .font(.system(size: 12, weight: .bold))
                            Text("Log workout")
                                .font(WH.Font.sans(13.5, weight: .semibold))
                        }
                        .frame(maxWidth: .infinity)
                        .padding(.vertical, 12)
                        .background(WH.Color.bgSurface, in: RoundedRectangle(cornerRadius: WH.Radius.inner, style: .continuous))
                        .overlay(
                            RoundedRectangle(cornerRadius: WH.Radius.inner, style: .continuous)
                                .stroke(WH.Color.pillarStrain.opacity(0.45), lineWidth: 1)
                        )
                        .foregroundStyle(WH.Color.pillarStrain)
                    }
                    .buttonStyle(.plain)

                    // Fixed-height horizontal sport slider with depth effect
                    VStack(alignment: .leading, spacing: 8) {
                        Text("SPORT")
                            .whoopSectionLabel()

                        sportSlider
                        sportSliderFooter
                    }
                }
                .listRowBackground(Color.clear)
                .listRowSeparator(.hidden)
                .listRowInsets(EdgeInsets(top: 12, leading: 16, bottom: 12, trailing: 16))
            }

            Section {
                if ble.recentWorkouts.isEmpty {
                    VStack(alignment: .leading, spacing: 6) {
                        Text("No saved activities")
                            .font(WH.Font.bodySemibold)
                            .foregroundStyle(WH.Color.textPrimary)
                        Text("Logged sessions appear here. Tap a row to open the HR trace or swipe left to delete.")
                            .font(WH.Font.caption)
                            .foregroundStyle(WH.Color.textSecondary)
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .whCard()
                    .listRowBackground(Color.clear)
                    .listRowSeparator(.hidden)
                    .listRowInsets(EdgeInsets(top: 6, leading: 16, bottom: 20, trailing: 16))
                } else {
                    ForEach(ble.recentWorkouts, id: \.workoutId) { wk in
                        let server = serverLookup[wk.workoutId]
                        let detailItem = WorkoutDetailItem(workout: wk, serverSummary: server)

                        Button {
                            selectedWorkoutDetail = detailItem
                        } label: {
                            workoutActivityRow(workout: wk, serverSummary: server)
                        }
                        .buttonStyle(.plain)
                        .listRowBackground(Color.clear)
                        .listRowSeparator(.hidden)
                        .listRowInsets(EdgeInsets(top: 5, leading: 16, bottom: 5, trailing: 16))
                        .swipeActions(edge: .trailing, allowsFullSwipe: false) {
                            Button(role: .destructive) {
                                ble.deleteManualWorkout(workoutId: wk.workoutId)
                            } label: {
                                Label("Delete", systemImage: "trash")
                            }
                        }
                    }
                }
            } header: {
                HStack {
                    Text("ACTIVITY HISTORY")
                        .whoopSectionLabel()
                    Spacer()
                    if !ble.recentWorkouts.isEmpty {
                        Text("Tap for details")
                            .font(WH.Font.sans(11, weight: .medium))
                            .foregroundStyle(WH.Color.textTertiary)
                    }
                }
                .padding(.top, 4)
            }

            Section {
                Color.clear
                    .frame(height: 80)
                    .listRowBackground(Color.clear)
                    .listRowSeparator(.hidden)
                    .listRowInsets(EdgeInsets())
            }
        }
        .listStyle(.plain)
        .scrollContentBackground(.hidden)
        .background(Color.clear)
        .refreshable {
            await ble.syncAll(trigger: .pullToRefresh)
        }
    }

    private func workoutActivityRow(
        workout: ManualWorkoutRecord,
        serverSummary: DailyWorkoutSummaryPayload?
    ) -> some View {
        let category = WorkoutCategory(rawOrLegacy: serverSummary?.category ?? workout.category)
        let activeSeconds = workout.activeDurationS
            ?? serverSummary?.activeDurationS
            ?? max(60, Int((workout.endTs - workout.startTs).rounded()))
        let effectiveStrain = serverSummary?.strain ?? workout.strain
        let effectiveKcal = serverSummary?.caloriesKcal ?? workout.caloriesKcal
        let effectiveAvgHr = serverSummary?.avgHr ?? workout.avgHr

        let badge = effectiveStrain.map { String(format: "%.1f", $0) }
            ?? workout.srpe.map { "RPE \($0)" }
            ?? WorkoutHistoryRow.formatActiveDuration(activeSeconds)

        var subtitleParts: [String] = [WorkoutHistoryRow.formatActiveDuration(activeSeconds)]
        if let kcal = effectiveKcal, kcal > 0 {
            subtitleParts.append("\(Int(kcal.rounded())) kcal")
        }
        if let avgHr = effectiveAvgHr {
            subtitleParts.append("\(Int(avgHr.rounded())) bpm")
        }

        let dayTag: String = {
            if workout.syncedAt == nil {
                return String(localized: "Pending")
            }
            return Self.formatShortDate(workout.startTs)
        }()

        return WhoopActivityRow(
            accentColor: WH.Color.pillarStrain,
            icon: category.icon,
            badgeText: badge,
            title: category.localizedLabel,
            subtitle: subtitleParts.joined(separator: " • "),
            timeRange: Self.formatTimeRange(startTs: workout.startTs, endTs: workout.endTs),
            secondaryTag: dayTag
        )
    }

    // MARK: - Active Live Workout Screen

    private var activeWorkoutBody: some View {
        let zone = session.currentZone
        let zoneColor = WH.Color.zoneColor(for: zone)

        return ScrollView(showsIndicators: false) {
            VStack(spacing: WH.Space.s5) {
                HStack {
                    Label(session.selectedCategory.localizedLabel.uppercased(), systemImage: session.selectedCategory.icon)
                        .font(WH.Font.sans(12, weight: .semibold))
                        .tracking(WH.Tracking.label)
                        .foregroundStyle(WH.Color.pillarStrain)
                    Spacer()
                    ActiveWorkoutLiveHRPill(
                        telemetry: ble.telemetry,
                        fallbackHR: session.currentHR
                    )

                    Text(session.isPaused ? "PAUSED" : "LIVE")
                        .font(WH.Font.sans(10, weight: .bold))
                        .tracking(WH.Tracking.label)
                        .padding(.horizontal, 10)
                        .padding(.vertical, 4)
                        .background(
                            (session.isPaused ? WH.Color.recoveryMid : WH.Color.recoveryHigh).opacity(0.16),
                            in: Capsule()
                        )
                        .foregroundStyle(session.isPaused ? WH.Color.recoveryMid : WH.Color.recoveryHigh)
                }

                // Big centered Live HR Zone Ring
                MetricRing(
                    title: WorkoutSessionManager.zoneLabel(zone),
                    valueText: session.currentHR.map(String.init) ?? "--",
                    subtitle: session.currentHR != nil ? String(format: String(localized: "%d%% HRmax"), Int((session.currentPercentHRMax * 100).rounded())) : String(localized: "Waiting for HR"),
                    progress: session.currentPercentHRMax,
                    accentColor: zoneColor,
                    size: 210,
                    strokeWidth: 14
                )

                // Elapsed Timer + Avg/Peak HR
                HStack(spacing: WH.Space.s3) {
                    statBox(label: String(localized: "DURATION"), value: session.formattedElapsed())
                    statBox(label: String(localized: "AVG HR"), value: session.averageHR.map { "\($0)" } ?? "--")
                    statBox(label: String(localized: "PEAK"), value: session.peakHR > 0 ? "\(session.peakHR)" : "--")
                }

                // Live HR Zones 1-5 Breakdown
                VStack(alignment: .leading, spacing: 10) {
                    Text(String(format: String(localized: "TIME IN ZONES (HRmax %d)"), Int(session.hrMax)))
                        .whoopSectionLabel()

                    ForEach((1...5).reversed(), id: \.self) { z in
                        let secs = session.zoneSeconds[z, default: 0]
                        let frac = session.elapsedSeconds > 0 ? Double(secs) / Double(session.elapsedSeconds) : 0
                        HStack(spacing: 10) {
                            Text("Z\(z)")
                                .font(WH.Font.numeric(12, bold: true))
                                .foregroundStyle(WH.Color.zoneColor(for: z))
                                .frame(width: 24, alignment: .leading)

                            GeometryReader { geo in
                                ZStack(alignment: .leading) {
                                    RoundedRectangle(cornerRadius: WH.Chart.barRadius, style: .continuous)
                                        .fill(WH.Color.bgSurfaceElevated)
                                    RoundedRectangle(cornerRadius: WH.Chart.barRadius, style: .continuous)
                                        .fill(WH.Color.zoneColor(for: z))
                                        .frame(width: max(0, geo.size.width * frac))
                                }
                            }
                            .frame(height: 8)

                            Text(formatMinSec(secs))
                                .font(WH.Font.numeric(12, bold: false))
                                .foregroundStyle(WH.Color.textSecondary)
                                .frame(width: 44, alignment: .trailing)
                        }
                    }
                }
                .whCard()

                // Controls
                HStack(spacing: WH.Space.s3) {
                    Button {
                        session.togglePause()
                    } label: {
                        Label(session.isPaused ? "Resume" : "Pause", systemImage: session.isPaused ? "play.fill" : "pause.fill")
                            .font(WH.Font.sans(14, weight: .semibold))
                            .frame(maxWidth: .infinity)
                            .padding(.vertical, 15)
                            .background(WH.Color.bgSurfaceElevated, in: RoundedRectangle(cornerRadius: WH.Radius.inner, style: .continuous))
                            .overlay(
                                RoundedRectangle(cornerRadius: WH.Radius.inner, style: .continuous)
                                    .stroke(WH.Color.borderDefault, lineWidth: 1)
                            )
                            .foregroundStyle(WH.Color.textPrimary)
                    }

                    Button {
                        session.finishAndPromptSave()
                    } label: {
                        Label("Finish", systemImage: "stop.fill")
                            .font(WH.Font.sans(14, weight: .bold))
                            .frame(maxWidth: .infinity)
                            .padding(.vertical, 15)
                            .background(WH.Color.recoveryLow, in: RoundedRectangle(cornerRadius: WH.Radius.inner, style: .continuous))
                            .foregroundStyle(.white)
                    }
                }
            }
            .padding(.horizontal, WH.Space.s4)
            .padding(.top, WH.Space.s4)
            .padding(.bottom, 96)
        }
    }

    // MARK: - Fixed-Height Horizontal Sport Slider (Depth Carousel)

    private var sportSlider: some View {
        let categories = WorkoutCategory.allCases
        let selectedIndex = categories.firstIndex(of: session.selectedCategory) ?? 0

        return GeometryReader { geo in
            let cardWidth = min(max(geo.size.width * 0.48, 150), 200)
            let step = max(cardWidth * 0.68, 1)
            let dragSteps = sportDragOffset / step

            ZStack {
                ForEach(Array(categories.enumerated()), id: \.element.id) { index, category in
                    let rawDistance = abs(CGFloat(index - selectedIndex) + dragSteps)
                    let scale = rawDistance <= 1
                        ? 1.0 - 0.16 * rawDistance
                        : max(0.7, 0.84 - 0.12 * (rawDistance - 1))
                    let opacity = rawDistance <= 1
                        ? 1.0 - 0.55 * rawDistance
                        : max(0.0, 0.45 - 0.45 * (rawDistance - 1))

                    Button {
                        selectSport(category)
                    } label: {
                        sportSliderCard(
                            category: category,
                            isSelected: index == selectedIndex,
                            width: cardWidth
                        )
                    }
                    .buttonStyle(.plain)
                    .scaleEffect(scale)
                    .opacity(opacity)
                    .offset(x: CGFloat(index - selectedIndex) * step + sportDragOffset)
                    .zIndex(Double(-rawDistance))
                    .allowsHitTesting(abs(index - selectedIndex) <= 1)
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .contentShape(Rectangle())
            .gesture(
                DragGesture(minimumDistance: 12)
                    .onChanged { value in
                        sportDragOffset = value.translation.width
                    }
                    .onEnded { value in
                        let predictedSteps = -value.predictedEndTranslation.width / step
                        let rawTarget = selectedIndex + Int(predictedSteps.rounded())
                        let targetIndex = min(max(rawTarget, 0), categories.count - 1)
                        let changed = targetIndex != selectedIndex
                        withAnimation(.spring(response: 0.34, dampingFraction: 0.82)) {
                            sportDragOffset = 0
                            if changed {
                                session.selectedCategory = categories[targetIndex]
                            }
                        }
                        if changed {
                            UIImpactFeedbackGenerator(style: .light).impactOccurred()
                        }
                    }
            )
        }
        .frame(height: 76)
        .clipped()
    }

    private func sportSliderCard(category: WorkoutCategory, isSelected: Bool, width: CGFloat) -> some View {
        VStack(spacing: 6) {
            Image(systemName: category.icon)
                .font(.system(size: isSelected ? 21 : 18, weight: .semibold))
                .foregroundStyle(isSelected ? WH.Color.pillarStrain : WH.Color.textSecondary)
            Text(category.localizedLabel.uppercased())
                .font(WH.Font.sans(isSelected ? 13.5 : 11.5, weight: .bold))
                .tracking(WH.Tracking.label)
                .foregroundStyle(isSelected ? WH.Color.textPrimary : WH.Color.textSecondary)
                .lineLimit(1)
                .minimumScaleFactor(0.7)
        }
        .frame(width: width, height: 76)
        .background(
            isSelected ? WH.Color.bgSurfaceElevated : WH.Color.bgSurface,
            in: RoundedRectangle(cornerRadius: WH.Radius.inner, style: .continuous)
        )
        .overlay(
            RoundedRectangle(cornerRadius: WH.Radius.inner, style: .continuous)
                .stroke(isSelected ? WH.Color.pillarStrain : WH.Color.borderSubtle, lineWidth: 1)
        )
    }

    private var sportSliderFooter: some View {
        let categories = WorkoutCategory.allCases
        let selectedIndex = categories.firstIndex(of: session.selectedCategory) ?? 0

        return HStack {
            Image(systemName: "chevron.left")
                .font(.system(size: 10, weight: .semibold))
                .foregroundStyle(selectedIndex > 0 ? WH.Color.textTertiary : WH.Color.textTertiary.opacity(0.3))
            Spacer()
            HStack(spacing: 6) {
                ForEach(categories.indices, id: \.self) { idx in
                    Capsule()
                        .fill(idx == selectedIndex ? WH.Color.pillarStrain : WH.Color.borderStrong)
                        .frame(width: idx == selectedIndex ? 14 : 5, height: 5)
                        .animation(.easeInOut(duration: 0.2), value: selectedIndex)
                }
            }
            Spacer()
            Image(systemName: "chevron.right")
                .font(.system(size: 10, weight: .semibold))
                .foregroundStyle(selectedIndex < categories.count - 1 ? WH.Color.textTertiary : WH.Color.textTertiary.opacity(0.3))
        }
    }

    private func selectSport(_ category: WorkoutCategory) {
        guard session.selectedCategory != category else { return }
        withAnimation(.spring(response: 0.34, dampingFraction: 0.82)) {
            session.selectedCategory = category
        }
        UIImpactFeedbackGenerator(style: .light).impactOccurred()
    }

    // MARK: - Post-Workout sRPE / Recovery Protocol / Tag / Notes Save Sheet

    private var postWorkoutSheet: some View {
        let pausedSec = session.pendingPausedSeconds
        let wallSec = session.pendingWallDurationSeconds

        return NavigationStack {
            ZStack {
                WhoopCanvasBackground()

                ScrollView {
                    VStack(alignment: .leading, spacing: WH.Space.s4) {
                        HStack(spacing: WH.Space.s2) {
                            statBox(label: String(localized: "ACTIVITY"), value: session.selectedCategory.localizedLabel)
                            statBox(label: String(localized: "ACTIVE DURATION"), value: session.formattedElapsed())
                            statBox(label: String(localized: "AVG/MAX HR"), value: "\(session.averageHR.map(String.init) ?? "-")/\(session.peakHR > 0 ? "\(session.peakHR)" : "-")")
                        }

                        if pausedSec > 0 {
                            HStack(spacing: 8) {
                                Image(systemName: "pause.circle.fill")
                                    .font(.caption)
                                    .foregroundStyle(WH.Color.recoveryMid)
                                Text(String(format: String(localized: "Paused time: %@ • Total session duration: %@"), WorkoutSessionManager.formatDuration(pausedSec), WorkoutSessionManager.formatDuration(wallSec)))
                                    .font(WH.Font.caption)
                                    .foregroundStyle(WH.Color.textSecondary)
                            }
                            .padding(.horizontal, 12)
                            .padding(.vertical, 8)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .background(WH.Color.bgSurface, in: RoundedRectangle(cornerRadius: WH.Radius.chip, style: .continuous))
                            .overlay(
                                RoundedRectangle(cornerRadius: WH.Radius.chip, style: .continuous)
                                    .stroke(WH.Color.borderSubtle, lineWidth: 1)
                            )
                        }

                        // sRPE 1-10 Selector
                        VStack(alignment: .leading, spacing: 10) {
                            HStack {
                                Text("PERCEIVED EXERTION (sRPE)")
                                    .whoopSectionLabel()
                                Spacer()
                                Text("\(session.srpe)/10 • \(WorkoutSessionManager.srpeDescription(session.srpe))")
                                    .font(WH.Font.numeric(12, bold: true))
                                    .foregroundStyle(WH.Color.pillarStrain)
                            }

                            HStack(spacing: 6) {
                                ForEach(1...10, id: \.self) { value in
                                    Button {
                                        session.srpe = value
                                    } label: {
                                        Text("\(value)")
                                            .font(WH.Font.numeric(13, bold: true))
                                            .frame(maxWidth: .infinity)
                                            .padding(.vertical, 10)
                                            .background(
                                                session.srpe == value ? WH.Color.pillarStrain : WH.Color.bgSurfaceElevated,
                                                in: RoundedRectangle(cornerRadius: WH.Radius.sm, style: .continuous)
                                            )
                                            .foregroundStyle(session.srpe == value ? .black : WH.Color.textPrimary)
                                    }
                                    .buttonStyle(.plain)
                                }
                            }
                        }
                        .whCard()

                        // 1-Tap Recovery Protocol Selector (for HRR post-workout)
                        VStack(alignment: .leading, spacing: 10) {
                            Text("HRR RECOVERY PROTOCOL (2 MIN POST-SESSION)")
                                .whoopSectionLabel()

                            HStack(spacing: 8) {
                                ForEach(recoveryProtocols, id: \.id) { option in
                                    let selected = session.recoveryProtocol == option.id
                                    Button {
                                        session.recoveryProtocol = option.id
                                    } label: {
                                        Text(option.label)
                                            .font(WH.Font.sans(12, weight: .semibold))
                                            .frame(maxWidth: .infinity)
                                            .padding(.vertical, 10)
                                            .background(
                                                selected ? WH.Color.accentTeal : WH.Color.bgSurfaceElevated,
                                                in: Capsule()
                                            )
                                            .foregroundStyle(selected ? .black : WH.Color.textPrimary)
                                    }
                                    .buttonStyle(.plain)
                                }
                            }

                            Text("Indicate whether you did an active cooldown or stationary (passive) recovery during the final 2 minutes.")
                                .font(WH.Font.caption)
                                .foregroundStyle(WH.Color.textSecondary)
                        }
                        .whCard()

                        // Quick Tags
                        VStack(alignment: .leading, spacing: 10) {
                            Text("QUICK TAGS")
                                .whoopSectionLabel()

                            LazyVGrid(columns: [GridItem(.adaptive(minimum: 84), spacing: 8)], spacing: 8) {
                                ForEach(WorkoutSessionManager.quickTags, id: \.self) { tag in
                                    let active = session.selectedTags.contains(tag)
                                    Button {
                                        if active { session.selectedTags.remove(tag) }
                                        else { session.selectedTags.insert(tag) }
                                    } label: {
                                        Text("#\(tag)")
                                            .font(WH.Font.sans(12, weight: .semibold))
                                            .frame(maxWidth: .infinity)
                                            .padding(.vertical, 8)
                                            .background(
                                                active ? WH.Color.accentTeal : WH.Color.bgSurfaceElevated,
                                                in: Capsule()
                                            )
                                            .foregroundStyle(active ? .black : WH.Color.textPrimary)
                                    }
                                    .buttonStyle(.plain)
                                }
                            }
                        }
                        .whCard()

                        // Optional Notes
                        VStack(alignment: .leading, spacing: 8) {
                            Text("NOTES (OPTIONAL)")
                                .whoopSectionLabel()

                            TextField("How you felt, legs, weather...", text: $session.notes, axis: .vertical)
                                .lineLimit(3...5)
                                .padding(10)
                                .background(WH.Color.bgSurfaceElevated, in: RoundedRectangle(cornerRadius: WH.Radius.sm, style: .continuous))
                                .foregroundStyle(WH.Color.textPrimary)
                        }
                        .whCard()

                        Button {
                            if session.saveToStore(ble.store) {
                                ble.reloadLocalCache()
                                Task { await ble.syncOutboxNow() }
                            }
                        } label: {
                            Text("SAVE ACTIVITY")
                                .font(WH.Font.sans(14, weight: .bold))
                                .tracking(WH.Tracking.wide)
                                .frame(maxWidth: .infinity)
                                .padding(.vertical, 15)
                                .background(WH.Color.recoveryHigh, in: RoundedRectangle(cornerRadius: WH.Radius.inner, style: .continuous))
                                .foregroundStyle(.black)
                        }
                        .buttonStyle(.plain)

                        Button(role: .destructive) {
                            session.discardSession()
                        } label: {
                            Text("Discard session")
                                .font(WH.Font.captionMedium)
                                .frame(maxWidth: .infinity)
                                .padding(.vertical, 8)
                        }
                    }
                    .padding(WH.Space.s4)
                }
            }
            .navigationTitle("Session Summary")
            .navigationBarTitleDisplayMode(.inline)
        }
    }

    private func statBox(label: String, value: String) -> some View {
        VStack(spacing: 4) {
            Text(label)
                .font(WH.Font.sans(9.5, weight: .semibold))
                .tracking(WH.Tracking.label)
                .foregroundStyle(WH.Color.textSecondary)
                .lineLimit(1)
            Text(value)
                .font(WH.Font.numeric(17, bold: true))
                .foregroundStyle(WH.Color.textPrimary)
                .lineLimit(1)
                .minimumScaleFactor(0.75)
        }
        .frame(maxWidth: .infinity)
        .padding(.vertical, 12)
        .background(WH.Color.bgSurface, in: RoundedRectangle(cornerRadius: WH.Radius.inner, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: WH.Radius.inner, style: .continuous)
                .stroke(WH.Color.borderDefault, lineWidth: 1)
        )
    }

    private func formatMinSec(_ totalSec: Int) -> String {
        String(format: "%02d:%02d", totalSec / 60, totalSec % 60)
    }

    // MARK: - Retroactive Workout Sheet (Hevy / Manual Entry)

    private func openRetroactiveSheet() {
        let now = Date()
        retroCategory = .strength
        retroEndDate = now
        retroStartDate = now.addingTimeInterval(-3600)
        retroSrpe = nil
        retroSelectedTags = []
        retroNotes = ""
        showRetroactiveSheet = true
    }

    private var retroactiveWorkoutSheet: some View {
        let isValidWindow = retroEndDate > retroStartDate
        let durationSeconds = max(0, Int(retroEndDate.timeIntervalSince1970 - retroStartDate.timeIntervalSince1970))

        return NavigationStack {
            ZStack {
                WhoopCanvasBackground()

                ScrollView(showsIndicators: false) {
                    VStack(alignment: .leading, spacing: WH.Space.s4) {
                        // Sport Picker (Canonical Order)
                        VStack(alignment: .leading, spacing: 10) {
                            Text("SPORT")
                                .whoopSectionLabel()

                            LazyVGrid(columns: columns, spacing: 8) {
                                ForEach(WorkoutCategory.allCases) { category in
                                    let selected = retroCategory == category
                                    Button {
                                        retroCategory = category
                                    } label: {
                                        HStack(spacing: 8) {
                                            Image(systemName: category.icon)
                                                .font(.system(size: 13, weight: .semibold))
                                                .foregroundStyle(selected ? .black : WH.Color.pillarStrain)
                                            Text(category.localizedLabel)
                                                .font(WH.Font.sans(13, weight: .semibold))
                                                .foregroundStyle(selected ? .black : WH.Color.textPrimary)
                                            Spacer()
                                        }
                                        .padding(.horizontal, 12)
                                        .padding(.vertical, 10)
                                        .background(
                                            selected ? WH.Color.pillarStrain : WH.Color.bgSurfaceElevated,
                                            in: RoundedRectangle(cornerRadius: WH.Radius.chip, style: .continuous)
                                        )
                                    }
                                    .buttonStyle(.plain)
                                }
                            }
                        }
                        .whCard()

                        // Start & End Time Pickers
                        VStack(alignment: .leading, spacing: 12) {
                            HStack {
                                Text("SESSION TIME")
                                    .whoopSectionLabel()
                                Spacer()
                                if isValidWindow {
                                    Text(WorkoutHistoryRow.formatActiveDuration(durationSeconds))
                                        .font(WH.Font.numeric(12, bold: true))
                                        .foregroundStyle(WH.Color.pillarStrain)
                                }
                            }

                            DatePicker(
                                "Start",
                                selection: $retroStartDate,
                                in: ...Date(),
                                displayedComponents: [.date, .hourAndMinute]
                            )
                            .tint(WH.Color.pillarStrain)
                            .foregroundStyle(WH.Color.textPrimary)

                            Divider().overlay(WH.Color.borderSubtle)

                            DatePicker(
                                "End",
                                selection: $retroEndDate,
                                in: ...Date(),
                                displayedComponents: [.date, .hourAndMinute]
                            )
                            .tint(WH.Color.pillarStrain)
                            .foregroundStyle(WH.Color.textPrimary)

                            if !isValidWindow {
                                Text("End time must be after start time.")
                                    .font(WH.Font.caption)
                                    .foregroundStyle(WH.Color.recoveryLow)
                            }
                        }
                        .whCard()

                        // Optional sRPE 1-10 Selector
                        VStack(alignment: .leading, spacing: 10) {
                            HStack {
                                Text("PERCEIVED EXERTION (OPTIONAL)")
                                    .whoopSectionLabel()
                                Spacer()
                                if let srpe = retroSrpe {
                                    Button("Clear") {
                                        retroSrpe = nil
                                    }
                                    .font(WH.Font.sans(11, weight: .semibold))
                                    .foregroundStyle(WH.Color.textSecondary)
                                    Text("\(srpe)/10")
                                        .font(WH.Font.numeric(12, bold: true))
                                        .foregroundStyle(WH.Color.pillarStrain)
                                } else {
                                    Text("Not set")
                                        .font(WH.Font.caption)
                                        .foregroundStyle(WH.Color.textSecondary)
                                }
                            }

                            HStack(spacing: 6) {
                                ForEach(1...10, id: \.self) { value in
                                    let active = retroSrpe == value
                                    Button {
                                        retroSrpe = active ? nil : value
                                    } label: {
                                        Text("\(value)")
                                            .font(WH.Font.numeric(13, bold: true))
                                            .frame(maxWidth: .infinity)
                                            .padding(.vertical, 10)
                                            .background(
                                                active ? WH.Color.pillarStrain : WH.Color.bgSurfaceElevated,
                                                in: RoundedRectangle(cornerRadius: WH.Radius.sm, style: .continuous)
                                            )
                                            .foregroundStyle(active ? .black : WH.Color.textPrimary)
                                    }
                                    .buttonStyle(.plain)
                                }
                            }
                        }
                        .whCard()

                        // Optional Quick Tags
                        VStack(alignment: .leading, spacing: 10) {
                            Text("TAGS (OPTIONAL)")
                                .whoopSectionLabel()

                            LazyVGrid(columns: [GridItem(.adaptive(minimum: 84), spacing: 8)], spacing: 8) {
                                ForEach(WorkoutSessionManager.quickTags, id: \.self) { tag in
                                    let active = retroSelectedTags.contains(tag)
                                    Button {
                                        if active { retroSelectedTags.remove(tag) }
                                        else { retroSelectedTags.insert(tag) }
                                    } label: {
                                        Text("#\(tag)")
                                            .font(WH.Font.sans(12, weight: .semibold))
                                            .frame(maxWidth: .infinity)
                                            .padding(.vertical, 8)
                                            .background(
                                                active ? WH.Color.accentTeal : WH.Color.bgSurfaceElevated,
                                                in: Capsule()
                                            )
                                            .foregroundStyle(active ? .black : WH.Color.textPrimary)
                                    }
                                    .buttonStyle(.plain)
                                }
                            }
                        }
                        .whCard()

                        // Optional Notes
                        VStack(alignment: .leading, spacing: 8) {
                            Text("NOTES (OPTIONAL)")
                                .whoopSectionLabel()

                            TextField("e.g. Upper Body, how you felt...", text: $retroNotes, axis: .vertical)
                                .lineLimit(2...4)
                                .padding(10)
                                .background(WH.Color.bgSurfaceElevated, in: RoundedRectangle(cornerRadius: WH.Radius.sm, style: .continuous))
                                .foregroundStyle(WH.Color.textPrimary)
                        }
                        .whCard()

                        Button {
                            let saved = session.saveRetroactiveWorkout(
                                store: ble.store,
                                deviceId: ble.activeDeviceId,
                                category: retroCategory,
                                startDate: retroStartDate,
                                endDate: retroEndDate,
                                srpe: retroSrpe,
                                tags: Array(retroSelectedTags),
                                notes: retroNotes
                            )
                            if saved {
                                showRetroactiveSheet = false
                                ble.reloadLocalCache()
                                Task { await ble.syncOutboxNow() }
                            }
                        } label: {
                            Text("SAVE WORKOUT")
                                .font(WH.Font.sans(14, weight: .bold))
                                .tracking(WH.Tracking.wide)
                                .frame(maxWidth: .infinity)
                                .padding(.vertical, 15)
                                .background(
                                    isValidWindow ? WH.Color.recoveryHigh : WH.Color.bgSurfaceElevated,
                                    in: RoundedRectangle(cornerRadius: WH.Radius.inner, style: .continuous)
                                )
                                .foregroundStyle(isValidWindow ? .black : WH.Color.textSecondary)
                        }
                        .buttonStyle(.plain)
                        .disabled(!isValidWindow)
                    }
                    .padding(WH.Space.s4)
                }
            }
            .navigationTitle("Log workout")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    Button("Cancel") {
                        showRetroactiveSheet = false
                    }
                    .foregroundStyle(WH.Color.textSecondary)
                }
            }
        }
    }

    // MARK: - Formatting Helpers

    @MainActor
    private static func formatTimeRange(startTs: TimeInterval, endTs: TimeInterval) -> String {
        let s = WH.Format.italianTimeHHmm.string(from: Date(timeIntervalSince1970: startTs))
        let e = WH.Format.italianTimeHHmm.string(from: Date(timeIntervalSince1970: endTs))
        return "\(s)–\(e)"
    }

    private static func formatShortDate(_ ts: TimeInterval) -> String {
        let date = Date(timeIntervalSince1970: ts)
        if Calendar.current.isDateInToday(date) {
            return String(localized: "Today")
        }
        if Calendar.current.isDateInYesterday(date) {
            return String(localized: "Yesterday")
        }
        return date.formatted(.dateTime.day().month(.abbreviated))
    }
}

// MARK: - Isolated Live Telemetry Leaf Subviews

/// Displays a subtle disconnected/scanning notice in idle `WorkoutView` without invalidating
/// the parent `List` or horizontal `sportSlider` on 0.5–1s BLE ticks.
private struct WorkoutStrapNotice: View {
    @ObservedObject var telemetry: LiveTelemetryStore

    var body: some View {
        if !telemetry.isConnected {
            HStack(spacing: 8) {
                Circle()
                    .fill(telemetry.isScanning ? WH.Color.pillarStrain : WH.Color.recoveryMid)
                    .frame(width: 7, height: 7)
                Text(telemetry.isScanning ? "Searching for wrist strap..." : "Strap disconnected · Live HR unavailable")
                    .font(WH.Font.caption)
                    .foregroundStyle(WH.Color.textSecondary)
                Spacer(minLength: 0)
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 8)
            .background(WH.Color.bgSurface, in: RoundedRectangle(cornerRadius: WH.Radius.chip, style: .continuous))
            .overlay(
                RoundedRectangle(cornerRadius: WH.Radius.chip, style: .continuous)
                    .stroke(WH.Color.borderSubtle, lineWidth: 1)
            )
        }
    }
}

/// Isolated live HR pill for the active workout header, observing `LiveTelemetryStore` directly.
private struct ActiveWorkoutLiveHRPill: View {
    @ObservedObject var telemetry: LiveTelemetryStore
    let fallbackHR: Int?

    var body: some View {
        let liveHR = (telemetry.isConnected ? telemetry.snapshot.heartRate : nil) ?? fallbackHR
        HStack(spacing: 5) {
            Image(systemName: "heart.fill")
                .font(.system(size: 11, weight: .semibold))
            Text(liveHR.map { "\($0) bpm" } ?? "HR --")
                .font(WH.Font.numeric(12, bold: true))
        }
        .foregroundStyle(liveHR != nil ? WH.Color.recoveryHigh : WH.Color.textTertiary)
        .padding(.horizontal, 8)
        .padding(.vertical, 4)
        .background(WH.Color.bgSurface, in: Capsule())
        .overlay(Capsule().stroke(WH.Color.borderSubtle, lineWidth: 1))
    }
}
