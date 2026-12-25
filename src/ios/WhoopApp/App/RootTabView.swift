import SwiftUI
import UIKit
import WhoopStore

enum RootTab: Hashable {
    case today
    case sleep
    case health
    case workouts
}

/// 4-tab OpenStrap consumer navigation shell (`Today`, `Sleep`, `Health`, `Workouts`).
/// One shared fixed top header (`< TODAY >` day switcher + compact strap/battery pill) is
/// visible on `Today`, `Sleep`, and `Health`, and hidden on `Workouts`.
struct RootTabView: View {
    @Environment(\.scenePhase) private var scenePhase
    @ObservedObject var ble: WhoopBLEManager
    @ObservedObject var workout: WorkoutSessionManager
    @State private var selectedTab: RootTab = .today
    @State private var selectedDayIndex: Int = 0
    @State private var showDeviceSheet = false

    init(ble: WhoopBLEManager, workout: WorkoutSessionManager) {
        self._ble = ObservedObject(wrappedValue: ble)
        self._workout = ObservedObject(wrappedValue: workout)

        let appearance = UITabBarAppearance()
        appearance.configureWithOpaqueBackground()
        appearance.backgroundColor = UIColor(WH.Color.bgSurface)
        appearance.shadowColor = UIColor(WH.Color.borderSubtle)

        let normalAttrs: [NSAttributedString.Key: Any] = [
            .foregroundColor: UIColor(WH.Color.textTertiary),
        ]
        let selectedAttrs: [NSAttributedString.Key: Any] = [
            .foregroundColor: UIColor(WH.Color.textPrimary),
        ]

        let itemAppearances = [
            appearance.stackedLayoutAppearance,
            appearance.inlineLayoutAppearance,
            appearance.compactInlineLayoutAppearance,
        ]
        for item in itemAppearances {
            item.normal.iconColor = UIColor(WH.Color.textTertiary)
            item.normal.titleTextAttributes = normalAttrs
            item.selected.iconColor = UIColor(WH.Color.textPrimary)
            item.selected.titleTextAttributes = selectedAttrs
        }

        UITabBar.appearance().standardAppearance = appearance
        UITabBar.appearance().scrollEdgeAppearance = appearance
    }

    private var displayedDay: DailyMetricPayload? {
        guard !ble.cachedDays.isEmpty else { return nil }
        let clamped = min(max(0, selectedDayIndex), ble.cachedDays.count - 1)
        return ble.cachedDays[clamped]
    }

    private var selectedDay: String {
        displayedDay?.day ?? Self.todayDayString()
    }

    var body: some View {
        VStack(spacing: 0) {
            if selectedTab != .workouts {
                sharedTopHeader
            }

            TabView(selection: $selectedTab) {
                NavigationStack {
                    HomeView(
                        ble: ble,
                        workout: workout,
                        selectedDay: selectedDay,
                        onSelectDay: { day in
                            if let index = ble.cachedDays.firstIndex(where: { $0.day == day.day }) {
                                selectedDayIndex = index
                            }
                        },
                        onOpenWorkoutTab: { selectedTab = .workouts },
                        onOpenHealthTab: { selectedTab = .health },
                        onOpenSleepTab: { selectedTab = .sleep }
                    )
                }
                .tabItem {
                    Label("Today", systemImage: "house")
                        .environment(\.symbolVariants, .none)
                }
                .tag(RootTab.today)

                NavigationStack {
                    SleepDetailView(
                        ble: ble,
                        selectedDay: selectedDay
                    )
                }
                .tabItem {
                    Label("Sleep", systemImage: "moon")
                        .environment(\.symbolVariants, .none)
                }
                .tag(RootTab.sleep)

                NavigationStack {
                    HealthView(
                        ble: ble,
                        selectedDay: selectedDay
                    )
                }
                .tabItem {
                    Label("Health", systemImage: "heart.text.square")
                        .environment(\.symbolVariants, .none)
                }
                .tag(RootTab.health)

                NavigationStack {
                    WorkoutView(ble: ble, session: workout)
                }
                .tabItem {
                    Label("Workouts", systemImage: "figure.run")
                        .environment(\.symbolVariants, .none)
                }
                .tag(RootTab.workouts)
            }
            .tint(WH.Color.textPrimary)
        }
        .background(WH.Color.bgCanvasTop.ignoresSafeArea())
        .preferredColorScheme(.dark)
        .onChange(of: ble.cachedDays.count) { count in
            if count == 0 {
                selectedDayIndex = 0
            } else if selectedDayIndex >= count {
                selectedDayIndex = count - 1
            }
        }
        .sheet(isPresented: $showDeviceSheet) {
            DeviceControlSheet(ble: ble, workout: workout)
        }
        .onAppear {
            workout.syncHrMax(from: ble.store, deviceId: ble.activeDeviceId)
        }
        .onChange(of: ble.cachedProfile) { _ in
            workout.updateHrMax(ble.effectiveHrMax)
        }
        .onChange(of: scenePhase) { newPhase in
            switch newPhase {
            case .active:
                ble.handleSceneBecameActive()
            case .background:
                ble.handleSceneEnteredBackground()
            default:
                break
            }
        }
    }

    // MARK: - Shared Fixed Top Header (< TODAY > + Compact Device Pill)

    private var sharedTopHeader: some View {
        let canGoOlder = selectedDayIndex + 1 < ble.cachedDays.count
        let canGoNewer = selectedDayIndex > 0

        return HStack(spacing: WH.Space.s2) {
            HStack(spacing: 4) {
                Button {
                    if canGoOlder { selectedDayIndex += 1 }
                } label: {
                    Image(systemName: "chevron.left")
                        .font(.system(size: 13, weight: .semibold))
                        .foregroundStyle(canGoOlder ? WH.Color.textPrimary : WH.Color.textTertiary.opacity(0.45))
                        .frame(width: 28, height: 32)
                        .contentShape(Rectangle())
                }
                .disabled(!canGoOlder)

                Button {
                    selectedDayIndex = 0
                } label: {
                    VStack(alignment: .leading, spacing: 1) {
                        Text(daySwitcherLabel(for: displayedDay))
                            .font(WH.Font.sans(WH.Font.sizeLabel, weight: .semibold))
                            .tracking(WH.Tracking.label)
                            .foregroundStyle(selectedDayIndex > 0 ? WH.Color.pillarStrain : WH.Color.textPrimary)
                        Text(Self.formatHeaderDate(displayedDay?.day))
                            .font(WH.Font.caption)
                            .foregroundStyle(WH.Color.textSecondary)
                            .lineLimit(1)
                            .minimumScaleFactor(0.85)
                    }
                }
                .buttonStyle(.plain)

                Button {
                    if canGoNewer { selectedDayIndex -= 1 }
                } label: {
                    Image(systemName: "chevron.right")
                        .font(.system(size: 13, weight: .semibold))
                        .foregroundStyle(canGoNewer ? WH.Color.textPrimary : WH.Color.textTertiary.opacity(0.45))
                        .frame(width: 28, height: 32)
                        .contentShape(Rectangle())
                }
                .disabled(!canGoNewer)
            }

            Spacer(minLength: WH.Space.s2)

            // Tappable wrist strap pill isolated as a leaf observer of live BLE telemetry
            DeviceStatusPill(telemetry: ble.telemetry) {
                showDeviceSheet = true
            }
        }
        .padding(.horizontal, WH.Space.s4)
        .padding(.vertical, WH.Space.s2)
        .background(WH.Color.bgCanvasTop)
        .overlay(alignment: .bottom) {
            Rectangle()
                .fill(WH.Color.borderSubtle)
                .frame(height: 1)
        }
    }

    // MARK: - Helpers

    @MainActor
    private func daySwitcherLabel(for day: DailyMetricPayload?) -> String {
        guard let dayStr = day?.day, let date = Self.parseDayString(dayStr) else {
            return String(localized: "TODAY")
        }
        if Calendar.current.isDateInToday(date) {
            return String(localized: "TODAY")
        }
        if Calendar.current.isDateInYesterday(date) {
            return String(localized: "YESTERDAY")
        }
        return selectedDayIndex > 0 ? String(localized: "HISTORY") : String(localized: "LATEST")
    }

    @MainActor
    private static func formatHeaderDate(_ dayString: String?) -> String {
        let targetDate = dayString.flatMap(parseDayString) ?? Date()
        return WH.Format.italianHeaderDay.string(from: targetDate).capitalized
    }

    @MainActor
    private static func parseDayString(_ dayString: String) -> Date? {
        WH.Format.dayYMD.date(from: dayString)
    }

    @MainActor
    private static func todayDayString() -> String {
        WH.Format.dayYMD.string(from: Date())
    }
}

/// Isolated leaf view for the top-right strap/battery/sync/HR-Broadcast pill.
/// Observes `LiveTelemetryStore` directly so `RootTabView` never re-evaluates on 0.5–1s BLE ticks.
private struct DeviceStatusPill: View {
    @ObservedObject var telemetry: LiveTelemetryStore
    let onTap: () -> Void

    var body: some View {
        Button(action: onTap) {
            HStack(spacing: 6) {
                Circle()
                    .fill(telemetry.isBonded ? WH.Color.recoveryHigh : (telemetry.isConnected ? WH.Color.pillarStrain : WH.Color.recoveryMid))
                    .frame(width: 7, height: 7)

                Image(systemName: Self.batterySymbol(for: telemetry.snapshot.batteryPercent))
                    .font(.system(size: 11, weight: .medium))

                if telemetry.snapshot.isCharging {
                    Image(systemName: "bolt.fill")
                        .font(.system(size: 9, weight: .bold))
                        .foregroundStyle(WH.Color.recoveryHigh)
                }

                Text(telemetry.snapshot.batteryPercent.map { "\(Int($0.rounded()))%" } ?? "--%")
                    .font(WH.Font.numeric(12, bold: true))

                if telemetry.isSyncing || telemetry.snapshot.isBackfilling {
                    ProgressView()
                        .controlSize(.mini)
                        .tint(WH.Color.pillarStrain)
                }

                if telemetry.snapshot.hrBroadcastEnabled == true {
                    HStack(spacing: 3) {
                        Image(systemName: "dot.radiowaves.left.and.right")
                            .font(.system(size: 8, weight: .bold))
                        Text("HR Broadcast")
                            .font(WH.Font.sans(9.5, weight: .semibold))
                    }
                    .padding(.horizontal, 6)
                    .padding(.vertical, 3)
                    .background(WH.Color.accentTealSoft, in: Capsule())
                    .foregroundStyle(WH.Color.accentTeal)
                    .overlay(Capsule().stroke(WH.Color.accentTealBorder, lineWidth: 1))
                }
            }
            .padding(.horizontal, 11)
            .padding(.vertical, 7)
            .background(WH.Color.bgSurface, in: Capsule())
            .overlay(
                Capsule().stroke(
                    telemetry.snapshot.hrBroadcastEnabled == true
                        ? WH.Color.accentTealBorder
                        : WH.Color.borderDefault,
                    lineWidth: 1
                )
            )
            .foregroundStyle(WH.Color.textPrimary)
        }
        .buttonStyle(.plain)
        .accessibilityLabel("Strap status and heart rate broadcast")
    }

    private static func batterySymbol(for percent: Double?) -> String {
        guard let percent else { return "battery.75" }
        switch percent {
        case 85...: return "battery.100"
        case 60..<85: return "battery.75"
        case 35..<60: return "battery.50"
        case 15..<35: return "battery.25"
        default: return "battery.0"
        }
    }
}
