import SwiftUI
import UIKit
import WhoopStore

/// Hidden Diagnostics tab:
/// - OpenStrap BLE control (Connect/Disconnect, Firmware, Battery, Live HR, Clock validation,
///   HR Broadcast toggle)
/// - 3-ring technical card (BLE + Outbox/Network + Metrics) with contextual recovery CTA
/// - Flight Recorder viewer + JSONL export
/// - Live BLE log (collapsible secondary section)
/// - HTTPS backend diagnostics (`GET /health` & `GET /v1/status`)
struct ConnectionCheckView: View {
    private let config = AppConfig.loadFromBundle()
    @ObservedObject var ble: WhoopBLEManager
    @ObservedObject var telemetry: LiveTelemetryStore
    @ObservedObject var workout: WorkoutSessionManager

    init(ble: WhoopBLEManager, workout: WorkoutSessionManager) {
        self.ble = ble
        self.telemetry = ble.telemetry
        self.workout = workout
    }

    @State private var isCheckingBackend = false
    @State private var healthResult: EndpointCheckResult<HealthResponse>?
    @State private var statusResult: EndpointCheckResult<BackendStatusResponse>?
    @State private var lastCheckedAt: Date?

    @State private var flightEvents: [FlightEventRecord] = []
    @State private var isExportingFlightRecorder = false
    @State private var shareItem: ShareFileItem?
    @State private var showBleLog = false

    var body: some View {
        ZStack {
            WH.Color.background.ignoresSafeArea()

            ScrollView(showsIndicators: false) {
                VStack(alignment: .leading, spacing: 18) {
                    headerSection
                    bleControlCard
                    pipelineRingsCard
                    flightRecorderCard
                    if !telemetry.logs.isEmpty {
                        bleLogCard
                    }
                    backendDiagnosticsSection
                }
                .padding(16)
                .padding(.bottom, 32)
            }
        }
        .navigationTitle("Diagnostics")
        .navigationBarTitleDisplayMode(.inline)
        .sheet(item: $shareItem) { item in
            ShareSheet(items: [item.url])
        }
    }

    private var headerSection: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text("DIAGNOSTICS")
                .font(WH.Font.sectionLabel)
                .tracking(1.6)
                .foregroundStyle(WH.Color.strainBlue)
            Text("Advanced settings and technical status")
                .font(.title3.bold())
                .foregroundStyle(WH.Color.textPrimary)
        }
    }

    private var bleControlCard: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack {
                VStack(alignment: .leading, spacing: 2) {
                    Text(telemetry.peripheralName ?? "OpenStrap")
                        .font(.headline)
                        .foregroundStyle(WH.Color.textPrimary)
                    Text("BT: \(telemetry.bluetoothStateText) • \(telemetry.connectionStateText)")
                        .font(.caption)
                        .foregroundStyle(telemetry.isBonded ? WH.Color.recoveryGreen : WH.Color.textSecondary)
                }
                Spacer()
                Button(telemetry.isConnected ? "Disconnect" : (telemetry.isScanning ? "Scanning..." : "Connect")) {
                    if telemetry.isConnected {
                        ble.disconnect()
                    } else {
                        ble.scanAndConnect()
                    }
                }
                .font(.footnote.bold())
                .padding(.horizontal, 14)
                .padding(.vertical, 8)
                .background(
                    telemetry.isConnected ? WH.Color.recoveryRed.opacity(0.22) : WH.Color.recoveryGreen,
                    in: Capsule()
                )
                .foregroundStyle(telemetry.isConnected ? WH.Color.recoveryRed : .black)
            }

            Divider().overlay(WH.Color.separator)

            row(
                label: String(localized: "Firmware"),
                value: telemetry.snapshot.firmwareVersion ?? String(localized: "Waiting (cmd 7)"),
                valueColor: telemetry.snapshot.firmwareVersion != nil ? WH.Color.strainBlue : WH.Color.textSecondary
            )
            row(
                label: String(localized: "Battery"),
                value: telemetry.snapshot.batteryPercent.map { String(format: "%.1f%%", $0) } ?? "--"
            )
            row(
                label: String(localized: "Live HR"),
                value: (telemetry.snapshot.heartRate ?? 0) > 0 ? "\(telemetry.snapshot.heartRate!) bpm" : "--",
                valueColor: (telemetry.snapshot.heartRate ?? 0) > 0 ? WH.Color.recoveryGreen : WH.Color.textSecondary
            )
            row(
                label: String(localized: "RTC Clock"),
                value: rtcClockStatusText,
                valueColor: rtcClockStatusColor
            )
            row(
                label: String(localized: "HRmax (profile)"),
                value: "\(Int(workout.hrMax)) bpm",
                valueColor: WH.Color.strainBlue
            )
            row(label: String(localized: "Last event"), value: telemetry.snapshot.lastEvent ?? "--")

            Divider().overlay(WH.Color.separator)

            HStack {
                VStack(alignment: .leading, spacing: 2) {
                    Text("HR Broadcast (0x180D)")
                        .font(.subheadline.weight(.semibold))
                        .foregroundStyle(WH.Color.textPrimary)
                    Text(broadcastStatusText)
                        .font(.caption)
                        .foregroundStyle(WH.Color.textSecondary)
                }
                Spacer()
                HStack(spacing: 8) {
                    Button("ON") { ble.setHRBroadcast(true) }
                        .font(.caption.bold())
                        .padding(.horizontal, 12)
                        .padding(.vertical, 6)
                        .background(WH.Color.recoveryGreen.opacity(0.22), in: Capsule())
                        .foregroundStyle(WH.Color.recoveryGreen)
                        .disabled(!telemetry.isBonded)

                    Button("OFF") { ble.setHRBroadcast(false) }
                        .font(.caption.bold())
                        .padding(.horizontal, 12)
                        .padding(.vertical, 6)
                        .background(WH.Color.surface2, in: Capsule())
                        .foregroundStyle(WH.Color.textPrimary)
                        .disabled(!telemetry.isBonded)
                }
            }
        }
        .whoopCard()
    }

    private var rtcClockStatusText: String {
        guard telemetry.isConnected else { return String(localized: "Not connected") }
        return telemetry.snapshot.clockValidated ? String(localized: "Validated") : String(localized: "Clock not validated")
    }

    private var rtcClockStatusColor: Color {
        guard telemetry.isConnected else { return WH.Color.textSecondary }
        return telemetry.snapshot.clockValidated ? WH.Color.recoveryGreen : WH.Color.recoveryYellow
    }

    private var broadcastStatusText: String {
        switch telemetry.snapshot.hrBroadcastEnabled {
        case true: return String(localized: "Active (confirmed by event 24)")
        case false: return String(localized: "Off (confirmed by event 25)")
        case nil: return String(localized: "Status not yet confirmed by strap")
        }
    }

    // MARK: - 3-Ring Technical Card

    private var pipelineRingsCard: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("RING 1 · STRAP → IPHONE")
                .font(WH.Font.sectionLabel)
                .tracking(1.2)
                .foregroundStyle(WH.Color.textSecondary)

            row(label: String(localized: "Trim cursor"), value: "\(telemetry.snapshot.lastTrim)")
            row(label: String(localized: "Flash wrap count"), value: "\(ble.currentLastWrapCount)")
            row(label: String(localized: "GATT queue"), value: "\(telemetry.gattQueueDepth)")
            row(label: String(localized: "Wrist data"), value: cleanWristTime)
            row(
                label: String(localized: "Last backfill"),
                value: telemetry.chainSnapshot.strap.summary,
                valueColor: severityColor(telemetry.chainSnapshot.strap.severity)
            )

            Divider().overlay(WH.Color.separator)

            Text("RING 2 · IPHONE → SERVER")
                .font(WH.Font.sectionLabel)
                .tracking(1.2)
                .foregroundStyle(WH.Color.textSecondary)

            row(label: String(localized: "Network / Tunnel"), value: telemetry.networkPathSummary)
            row(
                label: String(localized: "Backend probe"),
                value: telemetry.backendProbeMs.map { "\($0) ms" } ?? String(localized: "offline"),
                valueColor: telemetry.backendProbeMs != nil ? WH.Color.textPrimary : WH.Color.recoveryYellow
            )
            row(
                label: String(localized: "Outbox queued"),
                value: String(format: String(localized: "%d batches"), telemetry.pendingOutboxCount)
            )
            row(
                label: String(localized: "Failed batches"),
                value: String(format: String(localized: "%d batches"), telemetry.failedOutboxCount),
                valueColor: telemetry.failedOutboxCount > 0 ? WH.Color.recoveryRed : WH.Color.textPrimary
            )

            if telemetry.failedOutboxCount > 0 {
                Button {
                    Task { await ble.retryFailedOutboxBatches() }
                } label: {
                    HStack(spacing: 8) {
                        Image(systemName: "arrow.clockwise.circle.fill")
                            .font(.footnote.bold())
                        Text("Retry failed batches")
                            .font(.footnote.bold())
                    }
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 10)
                    .background(WH.Color.recoveryRed.opacity(0.18), in: RoundedRectangle(cornerRadius: WH.Radius.inner, style: .continuous))
                    .foregroundStyle(WH.Color.recoveryRed)
                }
                .buttonStyle(.plain)
            }

            Divider().overlay(WH.Color.separator)

            Text("RING 3 · METRICS")
                .font(WH.Font.sectionLabel)
                .tracking(1.2)
                .foregroundStyle(WH.Color.textSecondary)

            row(
                label: String(localized: "Last metrics pull"),
                value: ble.lastMetricsSyncAt.map { $0.formatted(date: .omitted, time: .standard) } ?? String(localized: "Never")
            )
            row(
                label: String(localized: "Status"),
                value: telemetry.chainSnapshot.metrics.summary,
                valueColor: severityColor(telemetry.chainSnapshot.metrics.severity)
            )

            contextualActionButton
        }
        .whoopCard()
    }

    private var contextualActionButton: some View {
        Button {
            Task { await ble.performContextualSyncAction() }
        } label: {
            HStack(spacing: 10) {
                if isContextualActionWorking {
                    ProgressView().tint(contextualActionForeground)
                } else {
                    Image(systemName: contextualActionIcon)
                }
                Text(contextualActionLabel)
                    .font(.headline)
            }
            .frame(maxWidth: .infinity)
            .padding(.vertical, 14)
            .background(
                contextualActionBackground,
                in: RoundedRectangle(cornerRadius: 14, style: .continuous)
            )
            .foregroundStyle(contextualActionForeground)
        }
        .buttonStyle(.plain)
        .disabled(isContextualActionWorking)
        .opacity(isContextualActionWorking ? 0.7 : 1)
        .padding(.top, 2)
    }

    // MARK: - Flight Recorder

    private var flightRecorderCard: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Text("FLIGHT RECORDER")
                    .font(WH.Font.sectionLabel)
                    .tracking(1.2)
                    .foregroundStyle(WH.Color.textSecondary)
                Spacer()
                Button {
                    Task {
                        flightEvents = await ble.recentFlightEvents(limit: 40)
                    }
                } label: {
                    Image(systemName: "arrow.clockwise")
                        .font(.footnote.bold())
                        .foregroundStyle(WH.Color.strainBlue)
                        .padding(6)
                        .background(WH.Color.surface2, in: Circle())
                }
                .buttonStyle(.plain)
                .accessibilityLabel("Reload Flight Recorder events")
            }

            Button {
                Task {
                    isExportingFlightRecorder = true
                    if let url = await ble.exportFlightRecorderJSONL() {
                        shareItem = ShareFileItem(url: url)
                    }
                    isExportingFlightRecorder = false
                }
            } label: {
                HStack(spacing: 8) {
                    if isExportingFlightRecorder {
                        ProgressView().tint(WH.Color.strainBlue)
                    } else {
                        Image(systemName: "square.and.arrow.up")
                            .font(.footnote.bold())
                    }
                    Text(isExportingFlightRecorder ? "Exporting…" : "Export Flight Recorder (.jsonl)")
                        .font(.footnote.bold())
                }
                .frame(maxWidth: .infinity)
                .padding(.vertical, 10)
                .background(WH.Color.surface, in: RoundedRectangle(cornerRadius: WH.Radius.inner, style: .continuous))
                .overlay(
                    RoundedRectangle(cornerRadius: WH.Radius.inner, style: .continuous)
                        .stroke(WH.Color.strainBlue.opacity(0.4), lineWidth: 1)
                )
                .foregroundStyle(WH.Color.strainBlue)
            }
            .buttonStyle(.plain)
            .disabled(isExportingFlightRecorder)

            if flightEvents.isEmpty {
                Text("No recorded events")
                    .font(.caption)
                    .foregroundStyle(WH.Color.textSecondary)
            } else {
                ForEach(Array(flightEvents.prefix(40).enumerated()), id: \.offset) { _, event in
                    Text(formattedFlightEvent(event))
                        .font(.caption2.monospaced())
                        .foregroundStyle(WH.Color.textPrimary.opacity(0.9))
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .whoopCard()
        .task {
            flightEvents = await ble.recentFlightEvents(limit: 40)
        }
    }

    private func formattedFlightEvent(_ event: FlightEventRecord) -> String {
        let time = Self.flightClockFormatter.string(from: Date(timeIntervalSince1970: event.ts))
        var line = "[\(time)] [\(event.ring)/\(event.level)] \(event.event)"
        if let detail = event.detail, !detail.isEmpty {
            line += " — \(detail)"
        }
        return line
    }

    private static let flightClockFormatter: DateFormatter = {
        let formatter = DateFormatter()
        formatter.calendar = Calendar(identifier: .gregorian)
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.timeZone = .current
        formatter.dateFormat = "HH:mm:ss"
        return formatter
    }()

    // MARK: - Live BLE Log (Collapsible Secondary)

    private var bleLogCard: some View {
        DisclosureGroup(isExpanded: $showBleLog) {
            VStack(alignment: .leading, spacing: 6) {
                ForEach(Array(telemetry.logs.prefix(8).enumerated()), id: \.offset) { _, line in
                    Text(line)
                        .font(.caption2.monospaced())
                        .foregroundStyle(WH.Color.textPrimary.opacity(0.9))
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
            }
            .padding(.top, 8)
        } label: {
            Text("LIVE BLE LOG")
                .font(WH.Font.sectionLabel)
                .tracking(1.2)
                .foregroundStyle(WH.Color.textSecondary)
        }
        .tint(WH.Color.textSecondary)
        .frame(maxWidth: .infinity, alignment: .leading)
        .whoopCard()
    }

    // MARK: - Backend Diagnostics

    private var backendDiagnosticsSection: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("BACKEND DIAGNOSTICS")
                .font(WH.Font.sectionLabel)
                .tracking(1.2)
                .foregroundStyle(WH.Color.textSecondary)

            VStack(alignment: .leading, spacing: 10) {
                row(label: String(localized: "Endpoint"), value: config.baseURL?.absoluteString ?? String(localized: "Not configured"))
                row(
                    label: String(localized: "Bearer Token"),
                    value: config.isTokenConfigured ? config.maskedTokenPreview : String(localized: "Placeholder"),
                    valueColor: config.isTokenConfigured ? WH.Color.textPrimary : WH.Color.recoveryYellow
                )
                if let lastCheckedAt {
                    row(label: String(localized: "Last check"), value: lastCheckedAt.formatted(date: .omitted, time: .standard))
                }
            }
            .whoopCard()

            Button {
                Task { await runBackendChecks() }
            } label: {
                HStack(spacing: 8) {
                    if isCheckingBackend { ProgressView().tint(WH.Color.strainBlue) }
                    Text(isCheckingBackend ? "Checking backend..." : "Test /health & /v1/status")
                        .font(.subheadline.weight(.semibold))
                }
                .frame(maxWidth: .infinity)
                .padding(.vertical, 12)
                .background(WH.Color.surface, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                .overlay(
                    RoundedRectangle(cornerRadius: 12, style: .continuous)
                        .stroke(WH.Color.strainBlue.opacity(0.4), lineWidth: 1)
                )
                .foregroundStyle(WH.Color.strainBlue)
            }
            .disabled(isCheckingBackend)

            if let healthResult {
                compactResultRow(
                    title: "GET /health",
                    ok: healthResult.ok && (healthResult.payload?.db ?? false),
                    code: healthResult.statusCode,
                    ms: healthResult.latencyMs,
                    detail: healthResult.payload.map { "DB: \($0.db ? "OK" : "ERR")" } ?? (healthResult.errorMessage ?? String(localized: "Error"))
                )
            }
            if let statusResult {
                compactResultRow(
                    title: "GET /v1/status",
                    ok: statusResult.ok,
                    code: statusResult.statusCode,
                    ms: statusResult.latencyMs,
                    detail: statusResult.payload.map { "raw=\($0.rawBatches), wk=\($0.manualWorkouts)" } ?? (statusResult.errorMessage ?? String(localized: "Error"))
                )
            }
        }
    }

    private func compactResultRow(title: String, ok: Bool, code: Int?, ms: Int, detail: String) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack {
                Text(title).font(.footnote.monospaced().bold()).foregroundStyle(WH.Color.textPrimary)
                Spacer()
                Text("\(code.map(String.init) ?? "ERR") • \(ms) ms")
                    .font(.caption.monospaced())
                    .foregroundStyle(ok ? WH.Color.recoveryGreen : WH.Color.recoveryRed)
            }
            Text(detail)
                .font(.caption)
                .foregroundStyle(ok ? WH.Color.textSecondary : WH.Color.recoveryRed)
        }
        .whoopCard()
    }

    private func row(label: String, value: String, valueColor: Color = WH.Color.textPrimary) -> some View {
        HStack(alignment: .top, spacing: 12) {
            Text(label)
                .font(.footnote)
                .foregroundStyle(WH.Color.textSecondary)
            Spacer()
            Text(value)
                .font(.footnote.monospaced())
                .foregroundStyle(valueColor)
                .multilineTextAlignment(.trailing)
        }
    }

    // MARK: - Presentation Helpers

    /// Clean wrist timestamp (`HH:mm` / `dd/MM HH:mm` / `—`) without the duplicated
    /// `"Dati polso: "` prefix (the row label already carries it).
    private var cleanWristTime: String {
        WhoopBLEManager.formatWristDataStatus(ble.lastWristDataAt)
            .replacingOccurrences(of: "Dati polso: ", with: "")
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
        case .syncNow: return "arrow.triangle.2.circlepath.circle.fill"
        case .working: return "arrow.triangle.2.circlepath.circle.fill"
        }
    }

    private var contextualActionBackground: Color {
        if isContextualActionWorking { return WH.Color.bgInteractive }
        return isContextualActionWarning ? WH.Color.recoveryMid : WH.Color.recoveryGreen
    }

    private var contextualActionForeground: Color {
        if isContextualActionWorking { return WH.Color.textPrimary }
        return .black
    }

    @MainActor
    private func runBackendChecks() async {
        isCheckingBackend = true
        let client = BackendClient(config: config)
        async let health = client.checkHealth()
        async let status = client.checkStatus()
        healthResult = await health
        statusResult = await status
        lastCheckedAt = Date()
        isCheckingBackend = false
    }
}

// MARK: - Share Sheet (iOS 16+)

private struct ShareFileItem: Identifiable {
    let id = UUID()
    let url: URL
}

private struct ShareSheet: UIViewControllerRepresentable {
    let items: [Any]

    func makeUIViewController(context: Context) -> UIActivityViewController {
        UIActivityViewController(activityItems: items, applicationActivities: nil)
    }

    func updateUIViewController(_ uiViewController: UIActivityViewController, context: Context) {}
}
