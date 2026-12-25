import SwiftUI
import WhoopStore

/// Quick device control sheet opened from the top strap pill in `HomeView`.
/// Consumer-facing view (zero technical jargon): compact device header, 1-tap HR
/// Broadcast, clean 3-ring sync chain with a single contextual CTA, and
/// a discreet link to hidden Diagnostics.
struct DeviceControlSheet: View {
    @ObservedObject var ble: WhoopBLEManager
    @ObservedObject var telemetry: LiveTelemetryStore
    @ObservedObject var workout: WorkoutSessionManager
    @Environment(\.dismiss) private var dismiss

    init(ble: WhoopBLEManager, workout: WorkoutSessionManager) {
        self.ble = ble
        self.telemetry = ble.telemetry
        self.workout = workout
    }

    private var isBroadcastOn: Bool {
        telemetry.snapshot.hrBroadcastEnabled == true
    }

    var body: some View {
        NavigationStack {
            ZStack {
                WH.Color.background.ignoresSafeArea()

                ScrollView(showsIndicators: false) {
                    VStack(alignment: .leading, spacing: WH.Space.s4) {
                        headerCard
                        hrBroadcastCard
                        syncChainCard
                        footerActions
                    }
                    .padding(WH.Space.s4)
                }
            }
            .navigationTitle("Wrist Strap")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button("Close") {
                        dismiss()
                    }
                    .foregroundStyle(WH.Color.textPrimary)
                }
            }
        }
        .preferredColorScheme(.dark)
    }

    // MARK: - Compact Device Header

    private var headerCard: some View {
        VStack(alignment: .leading, spacing: WH.Space.s3) {
            HStack(alignment: .top, spacing: WH.Space.s3) {
                VStack(alignment: .leading, spacing: 4) {
                    Text(telemetry.peripheralName ?? "OpenStrap")
                        .font(.headline)
                        .foregroundStyle(WH.Color.textPrimary)

                    HStack(spacing: WH.Space.s2) {
                        Circle()
                            .fill(connectionDotColor)
                            .frame(width: 8, height: 8)
                        Text(connectionTitle)
                            .font(.subheadline.weight(.semibold))
                            .foregroundStyle(WH.Color.textPrimary)
                    }

                    HStack(spacing: 5) {
                        Text(batteryLabel)
                            .font(WH.Font.caption.monospacedDigit())
                            .foregroundStyle(WH.Color.textSecondary)
                        if telemetry.snapshot.isCharging {
                            HStack(spacing: 2) {
                                Image(systemName: "bolt.fill")
                                    .font(.system(size: 10, weight: .bold))
                                Text("Charging")
                                    .font(.caption2.bold())
                            }
                            .foregroundStyle(WH.Color.recoveryGreen)
                        }
                    }
                }

                Spacer(minLength: WH.Space.s2)

                VStack(alignment: .trailing, spacing: 2) {
                    HStack(alignment: .firstTextBaseline, spacing: 4) {
                        Text(liveHrValue)
                            .font(WH.Font.numeric(26, bold: true))
                            .foregroundStyle(hasLiveHr ? WH.Color.textPrimary : WH.Color.textTertiary)
                            .monospacedDigit()
                        Text("bpm")
                            .font(WH.Font.caption)
                            .foregroundStyle(WH.Color.textSecondary)
                    }
                    Text("Live heart rate")
                        .font(WH.Font.sans(10.5, weight: .medium))
                        .foregroundStyle(WH.Color.textTertiary)
                }
            }
        }
        .whoopCard()
    }

    // MARK: - 1-Tap HR Broadcast

    private var hrBroadcastCard: some View {
        VStack(alignment: .leading, spacing: WH.Space.s3) {
            HStack(spacing: WH.Space.s3) {
                ZStack {
                    RoundedRectangle(cornerRadius: WH.Radius.inner, style: .continuous)
                        .fill(isBroadcastOn ? WH.Color.recoveryHighBg : WH.Color.bgInteractive)
                        .frame(width: 42, height: 42)
                    Image(systemName: "dot.radiowaves.left.and.right")
                        .font(.headline)
                        .foregroundStyle(isBroadcastOn ? WH.Color.recoveryGreen : WH.Color.textSecondary)
                }

                VStack(alignment: .leading, spacing: 2) {
                    Text("HR Broadcast")
                        .font(.headline)
                        .foregroundStyle(WH.Color.textPrimary)
                    Text(broadcastSubtitle)
                        .font(WH.Font.caption)
                        .foregroundStyle(broadcastSubtitleColor)
                }

                Spacer(minLength: WH.Space.s2)

                Button {
                    ble.setHRBroadcast(!isBroadcastOn)
                } label: {
                    Text(isBroadcastOn ? "ON" : "OFF")
                        .font(.caption.bold())
                        .tracking(0.8)
                        .padding(.horizontal, 14)
                        .padding(.vertical, 8)
                        .background(
                            isBroadcastOn ? WH.Color.recoveryGreen : WH.Color.bgInteractive,
                            in: Capsule()
                        )
                        .foregroundStyle(isBroadcastOn ? .black : WH.Color.textPrimary)
                }
                .buttonStyle(.plain)
                .disabled(!telemetry.isBonded)
                .opacity(telemetry.isBonded ? 1 : 0.45)
                .accessibilityLabel(isBroadcastOn ? "Disable HR Broadcast" : "Enable HR Broadcast")
            }

            if isBroadcastOn {
                HStack(spacing: WH.Space.s2) {
                    Circle()
                        .fill(WH.Color.recoveryGreen)
                        .frame(width: 7, height: 7)
                    Text("Remember to turn it off after your workout to save battery.")
                        .font(WH.Font.caption)
                        .foregroundStyle(WH.Color.textSecondary)
                }
                .padding(.horizontal, WH.Space.s3)
                .padding(.vertical, WH.Space.s2)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(WH.Color.recoveryHighBg, in: RoundedRectangle(cornerRadius: WH.Radius.chip, style: .continuous))
            }
        }
        .whoopCard(borderColor: isBroadcastOn ? WH.Color.recoveryGreen.opacity(0.45) : WH.Color.separator)
    }

    private var broadcastSubtitle: String {
        switch telemetry.snapshot.hrBroadcastEnabled {
        case true: return String(localized: "Active (visible to external apps)")
        case false: return String(localized: "Off")
        case nil: return String(localized: "Tap to enable or verify")
        }
    }

    private var broadcastSubtitleColor: Color {
        if isBroadcastOn { return WH.Color.recoveryGreen }
        if telemetry.snapshot.hrBroadcastEnabled == nil { return WH.Color.recoveryYellow }
        return WH.Color.textSecondary
    }

    // MARK: - 3-Ring Sync Chain

    private var syncChainCard: some View {
        VStack(alignment: .leading, spacing: WH.Space.s3) {
            Text("SYNC STATUS")
                .whoopSectionLabel(tracking: 1.2)

            chainRow(
                title: String(localized: "Strap → iPhone"),
                severity: telemetry.chainSnapshot.strap.severity,
                summary: telemetry.chainSnapshot.strap.summary,
                detail: telemetry.catchUpProgressLabel ?? telemetry.chainSnapshot.strap.detail
            )

            Divider().overlay(WH.Color.separator)

            chainRow(
                title: String(localized: "iPhone → Server"),
                severity: telemetry.chainSnapshot.outbox.severity,
                summary: telemetry.chainSnapshot.outbox.summary,
                detail: telemetry.chainSnapshot.outbox.detail
            )

            Divider().overlay(WH.Color.separator)

            chainRow(
                title: String(localized: "Today's metrics"),
                severity: telemetry.chainSnapshot.metrics.severity,
                summary: telemetry.chainSnapshot.metrics.summary,
                detail: telemetry.chainSnapshot.metrics.detail
            )

            contextualActionButton
        }
        .whoopCard()
    }

    private func chainRow(title: String, severity: RingSeverity, summary: String, detail: String?) -> some View {
        HStack(alignment: .top, spacing: WH.Space.s2) {
            Circle()
                .fill(severityColor(severity))
                .frame(width: 8, height: 8)
                .padding(.top, 5)

            VStack(alignment: .leading, spacing: 2) {
                Text(title)
                    .font(WH.Font.sans(12, weight: .medium))
                    .foregroundStyle(WH.Color.textSecondary)
                Text(summary)
                    .font(.footnote.weight(.medium))
                    .foregroundStyle(WH.Color.textPrimary)
                if let detail, !detail.isEmpty {
                    Text(detail)
                        .font(WH.Font.caption)
                        .foregroundStyle(WH.Color.textSecondary)
                }
            }

            Spacer(minLength: 0)
        }
    }

    private var contextualActionButton: some View {
        Button {
            Task { await ble.performContextualSyncAction() }
        } label: {
            HStack(spacing: WH.Space.s2) {
                if isContextualActionWorking {
                    ProgressView()
                        .controlSize(.small)
                        .tint(contextualActionForeground)
                } else {
                    Image(systemName: contextualActionIcon)
                        .font(.subheadline.bold())
                }
                Text(contextualActionLabel)
                    .font(.subheadline.bold())
            }
            .frame(maxWidth: .infinity)
            .padding(.vertical, 13)
            .background(
                contextualActionBackground,
                in: RoundedRectangle(cornerRadius: WH.Radius.inner, style: .continuous)
            )
            .foregroundStyle(contextualActionForeground)
        }
        .buttonStyle(.plain)
        .disabled(isContextualActionWorking)
        .opacity(isContextualActionWorking ? 0.7 : 1)
        .padding(.top, WH.Space.s2)
    }

    // MARK: - Footer: BLE Connection + Discreet Diagnostics Link

    private var footerActions: some View {
        VStack(spacing: WH.Space.s3) {
            Button {
                if telemetry.isConnected {
                    ble.disconnect()
                } else {
                    ble.scanAndConnect()
                }
            } label: {
                HStack(spacing: WH.Space.s2) {
                    Image(systemName: telemetry.isConnected ? "bolt.horizontal.circle" : "antenna.radiowaves.left.and.right")
                        .font(.subheadline.weight(.semibold))
                    Text(telemetry.isConnected ? "Disconnect strap" : (telemetry.isScanning ? "Searching for strap…" : "Connect strap"))
                        .font(.subheadline.weight(.semibold))
                }
                .frame(maxWidth: .infinity)
                .padding(.vertical, 12)
                .background(
                    telemetry.isConnected ? WH.Color.bgInteractive : WH.Color.recoveryGreen,
                    in: RoundedRectangle(cornerRadius: WH.Radius.inner, style: .continuous)
                )
                .foregroundStyle(telemetry.isConnected ? WH.Color.textPrimary : .black)
            }
            .buttonStyle(.plain)
            .disabled(telemetry.isScanning)

            diagnosticsLink
        }
    }

    private var diagnosticsLink: some View {
        NavigationLink {
            ConnectionCheckView(ble: ble, workout: workout)
        } label: {
            HStack(spacing: WH.Space.s2) {
                Image(systemName: "wrench.and.screwdriver")
                    .font(.caption)
                    .foregroundStyle(WH.Color.textMuted)
                Text("Diagnostics")
                    .font(.footnote.weight(.medium))
                    .foregroundStyle(WH.Color.textSecondary)
                Spacer()
                Image(systemName: "chevron.right")
                    .font(.caption2.bold())
                    .foregroundStyle(WH.Color.textMuted)
            }
            .padding(.horizontal, WH.Space.s4)
            .padding(.vertical, 13)
            .background(WH.Color.surface, in: RoundedRectangle(cornerRadius: WH.Radius.inner, style: .continuous))
            .overlay(
                RoundedRectangle(cornerRadius: WH.Radius.inner, style: .continuous)
                    .stroke(WH.Color.separator, lineWidth: 1)
            )
        }
        .buttonStyle(.plain)
    }

    // MARK: - Presentation Helpers

    private var connectionDotColor: Color {
        if telemetry.isBonded { return WH.Color.recoveryGreen }
        if telemetry.isConnected { return WH.Color.strainBlue }
        return WH.Color.recoveryYellow
    }

    private var connectionTitle: String {
        if telemetry.isBonded { return String(localized: "Strap connected") }
        if telemetry.isConnected { return String(localized: "Connecting…") }
        if telemetry.isScanning { return String(localized: "Searching for strap…") }
        return String(localized: "Strap disconnected")
    }

    private var batteryLabel: String {
        if let pct = telemetry.snapshot.batteryPercent {
            return String(format: String(localized: "Battery %d%%"), Int(pct.rounded()))
        }
        return String(localized: "Battery unavailable")
    }

    private var liveHrValue: String {
        if let hr = telemetry.snapshot.heartRate, hr > 0 {
            return "\(hr)"
        }
        return "--"
    }

    private var hasLiveHr: Bool {
        (telemetry.snapshot.heartRate ?? 0) > 0
    }

    private func severityColor(_ severity: RingSeverity) -> Color {
        switch severity {
        case .ok: return WH.Color.recoveryHigh
        case .working: return WH.Color.accentTeal
        case .warning: return WH.Color.recoveryMid
        case .error: return WH.Color.recoveryLow
        }
    }

    private var contextualActionLabel: String {
        switch telemetry.chainSnapshot.recommendedAction {
        case .syncNow(let label),
             .recoverStrap(let label),
             .retryUpload(let label),
             .working(let label):
            return label
        }
    }

    private var isContextualActionWorking: Bool {
        if case .working = telemetry.chainSnapshot.recommendedAction { return true }
        return telemetry.isSyncing
    }

    private var isContextualActionWarning: Bool {
        switch telemetry.chainSnapshot.recommendedAction {
        case .recoverStrap, .retryUpload:
            return true
        case .syncNow, .working:
            return false
        }
    }

    private var contextualActionIcon: String {
        switch telemetry.chainSnapshot.recommendedAction {
        case .recoverStrap: return "wrench.and.screwdriver.fill"
        case .retryUpload: return "arrow.up.circle.fill"
        case .syncNow: return "arrow.triangle.2.circlepath"
        case .working: return "arrow.triangle.2.circlepath"
        }
    }

    private var contextualActionBackground: Color {
        if isContextualActionWorking { return WH.Color.bgInteractive }
        return isContextualActionWarning ? WH.Color.recoveryMid : WH.Color.strainBlue
    }

    private var contextualActionForeground: Color {
        if isContextualActionWorking { return WH.Color.textPrimary }
        return .black
    }
}
