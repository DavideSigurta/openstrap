import SwiftUI
import UIKit

/// Semantic helpers, self-hosted OpenStrap typography, and reusable surface modifiers
/// backed by `DesignTokens.generated.swift` (single source of truth: `design/tokens.json`).
extension WH.Color {
    static let background         = bgCanvas
    static let backgroundElevated = bgElevated
    static let surface            = bgSurface
    static let surface2           = bgSurfaceElevated
    static let separator          = borderSubtle

    // Semantic Pillars
    static let recoveryGreen      = recoveryHigh
    static let recoveryYellow     = recoveryMid
    static let recoveryRed        = recoveryLow
    static let calibratingSlate   = recoveryCalibrating
    static let strainBlue         = pillarStrain
    static let sleepBlue          = pillarSleep
    static let hrvTeal            = pillarHrv
    static let ringTrack          = chartRingTrack

    // Sleep Stage Alias
    static let sleepREM           = sleepRem

    // Heart Rate Zones (Z1..Z5)
    static let zone1              = zoneZ1
    static let zone2              = zoneZ2
    static let zone3              = zoneZ3
    static let zone4              = zoneZ4
    static let zone5              = zoneZ5

    static func recoveryColor(for percent: Double) -> SwiftUI.Color {
        switch percent {
        case 67...: return recoveryGreen
        case 34..<67: return recoveryYellow
        default: return recoveryRed
        }
    }

    static func recoveryColor(forBand band: String?, percent: Double?) -> SwiftUI.Color {
        switch band?.lowercased() {
        case "green": return recoveryGreen
        case "yellow": return recoveryYellow
        case "red": return recoveryRed
        default:
            if let percent {
                return recoveryColor(for: percent)
            }
            return calibratingSlate
        }
    }

    static func zoneColor(for zone: Int) -> SwiftUI.Color {
        switch zone {
        case 1: return zone1
        case 2: return zone2
        case 3: return zone3
        case 4: return zone4
        case 5: return zone5
        default: return textSecondary
        }
    }
}

extension WH.Font {
    /// Self-hosted `Plus Jakarta Sans` UI font mapped by weight.
    static func sans(_ size: CGFloat, weight: SwiftUI.Font.Weight = .regular) -> SwiftUI.Font {
        let name: String
        switch weight {
        case .bold, .heavy, .black:
            name = WH.FontFamily.sansBold
        case .semibold:
            name = WH.FontFamily.sansSemibold
        case .medium:
            name = WH.FontFamily.sansMedium
        default:
            name = WH.FontFamily.sansRegular
        }
        return .custom(name, size: size)
    }

    /// Self-hosted `D-DIN` / `D-DIN-Bold` tabular numeric font for KPIs, rings, times, and axes.
    static func numeric(_ size: CGFloat, bold: Bool = true) -> SwiftUI.Font {
        let name = bold ? WH.FontFamily.numericBold : WH.FontFamily.numericRegular
        return .custom(name, size: size).monospacedDigit()
    }

    // Numeric KPI presets
    static func metricHero(size: CGFloat = sizeHero) -> SwiftUI.Font {
        numeric(size, bold: true)
    }

    static func metricLarge(size: CGFloat = sizeKpi) -> SwiftUI.Font {
        numeric(size, bold: true)
    }

    static func metricMedium(size: CGFloat = sizeMetric) -> SwiftUI.Font {
        numeric(size, bold: true)
    }

    // UI text presets
    static let title: SwiftUI.Font        = sans(sizeTitle, weight: .bold)
    static let subtitle: SwiftUI.Font     = sans(sizeSubtitle, weight: .semibold)
    static let body: SwiftUI.Font         = sans(sizeBody, weight: .regular)
    static let bodyMedium: SwiftUI.Font   = sans(sizeBody, weight: .medium)
    static let bodySemibold: SwiftUI.Font = sans(sizeBody, weight: .semibold)
    static let sectionLabel: SwiftUI.Font = sans(sizeLabel, weight: .semibold)
    static let caption: SwiftUI.Font      = sans(sizeCaption, weight: .regular)
    static let captionMedium: SwiftUI.Font = sans(sizeCaption, weight: .medium)
}

extension WH.Radius {
    static let card: CGFloat  = lg
    static let inner: CGFloat = md
    static let chip: CGFloat  = sm
}

// MARK: - OpenStrap Canvas & Surface Components

/// Continuous OpenStrap dark slate viewport gradient (`#283339` -> `#101518`).
struct WhoopCanvasBackground: View {
    var body: some View {
        LinearGradient(
            colors: [WH.Color.bgCanvasTop, WH.Color.bgCanvasBottom],
            startPoint: .top,
            endPoint: .bottom
        )
        .ignoresSafeArea()
    }
}

/// OpenStrap teal in-range status pill.
struct WhoopInRangePill: View {
    var text: String = String(localized: "in range")

    var body: some View {
        HStack(spacing: 4) {
            Image(systemName: "checkmark")
                .font(.system(size: 9, weight: .bold))
            Text(text)
                .font(WH.Font.sans(11, weight: .semibold))
        }
        .foregroundStyle(WH.Color.accentTeal)
        .padding(.horizontal, 9)
        .padding(.vertical, 4)
        .background(WH.Color.accentTealSoft, in: Capsule())
        .overlay(
            Capsule().stroke(WH.Color.accentTealBorder, lineWidth: 1)
        )
    }
}

/// OpenStrap activity row:
/// - Left: compact colored pill (icon + primary metric badge)
/// - Center: uppercase `+10%` tracking title + concise subtitle
/// - Right: tabular time range + thin vertical colored edge bar
struct WhoopActivityRow: View {
    let accentColor: Color
    let icon: String
    let badgeText: String
    let title: String
    let subtitle: String?
    let timeRange: String
    var secondaryTag: String? = nil

    var body: some View {
        HStack(spacing: 12) {
            // Colored pill on left
            HStack(spacing: 5) {
                Image(systemName: icon)
                    .font(.system(size: 11, weight: .semibold))
                Text(badgeText)
                    .font(WH.Font.numeric(13, bold: true))
                    .lineLimit(1)
            }
            .foregroundStyle(accentColor)
            .padding(.horizontal, 10)
            .padding(.vertical, 7)
            .background(accentColor.opacity(0.14), in: RoundedRectangle(cornerRadius: WH.Radius.sm, style: .continuous))
            .overlay(
                RoundedRectangle(cornerRadius: WH.Radius.sm, style: .continuous)
                    .stroke(accentColor.opacity(0.28), lineWidth: 1)
            )
            .frame(minWidth: 74)

            // Uppercase title & subtitle center
            VStack(alignment: .leading, spacing: 3) {
                Text(title.uppercased())
                    .font(WH.Font.sans(12, weight: .semibold))
                    .tracking(WH.Tracking.label)
                    .foregroundStyle(WH.Color.textPrimary)
                    .lineLimit(1)

                if let subtitle, !subtitle.isEmpty {
                    Text(subtitle)
                        .font(WH.Font.caption)
                        .foregroundStyle(WH.Color.textSecondary)
                        .lineLimit(1)
                }
            }

            Spacer(minLength: 6)

            // Time range + optional tag
            VStack(alignment: .trailing, spacing: 3) {
                Text(timeRange)
                    .font(WH.Font.numeric(12, bold: false))
                    .foregroundStyle(WH.Color.textSecondary)
                    .lineLimit(1)

                if let secondaryTag, !secondaryTag.isEmpty {
                    Text(secondaryTag)
                        .font(WH.Font.sans(10, weight: .medium))
                        .foregroundStyle(WH.Color.textTertiary)
                        .lineLimit(1)
                }
            }

            // Thin vertical colored bar on right edge
            RoundedRectangle(cornerRadius: 2, style: .continuous)
                .fill(accentColor)
                .frame(width: 3, height: 34)
        }
        .padding(.horizontal, WH.Space.s3)
        .padding(.vertical, WH.Space.s3)
        .background(WH.Color.bgSurface, in: RoundedRectangle(cornerRadius: WH.Radius.card, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: WH.Radius.card, style: .continuous)
                .stroke(WH.Color.borderDefault, lineWidth: 1)
        )
    }
}

// MARK: - View Modifiers

extension View {
    /// Primary opaque dark slate OpenStrap card (`#171E23`, hairline `1px` border).
    func whCard(borderColor: Color = WH.Color.borderDefault) -> some View {
        self
            .padding(WH.Space.s4)
            .background(WH.Color.bgSurface, in: RoundedRectangle(cornerRadius: WH.Radius.card, style: .continuous))
            .overlay(
                RoundedRectangle(cornerRadius: WH.Radius.card, style: .continuous)
                    .stroke(borderColor, lineWidth: 1)
            )
    }

    /// Elevated dark slate card (`#1F272D`, hairline `1px` border) for sheets, panels, and nested tiles.
    func whElevatedCard(borderColor: Color = WH.Color.borderStrong) -> some View {
        self
            .padding(WH.Space.s4)
            .background(WH.Color.bgSurfaceElevated, in: RoundedRectangle(cornerRadius: WH.Radius.card, style: .continuous))
            .overlay(
                RoundedRectangle(cornerRadius: WH.Radius.card, style: .continuous)
                    .stroke(borderColor, lineWidth: 1)
            )
    }

    /// Compatibility alias mapping existing `.whoopCard(...)` call sites to `.whCard(...)`.
    func whoopCard(borderColor: Color = WH.Color.borderDefault) -> some View {
        whCard(borderColor: borderColor)
    }

    /// OpenStrap uppercase section label (`PlusJakartaSans-SemiBold`, `+10%` tracking).
    func whoopSectionLabel(tracking: CGFloat = WH.Tracking.label, color: Color = WH.Color.textSecondary) -> some View {
        self
            .font(WH.Font.sectionLabel)
            .tracking(tracking)
            .textCase(.uppercase)
            .foregroundStyle(color)
    }

    /// Applies the teal in-range pill chrome to a text or label view.
    func whInRangePill() -> some View {
        self
            .font(WH.Font.sans(11, weight: .semibold))
            .foregroundStyle(WH.Color.accentTeal)
            .padding(.horizontal, 9)
            .padding(.vertical, 4)
            .background(WH.Color.accentTealSoft, in: Capsule())
            .overlay(Capsule().stroke(WH.Color.accentTealBorder, lineWidth: 1))
    }
}

// MARK: - Reusable Static Formatters

extension WH {
    @MainActor
    enum Format {
        static let italianLocale = Locale(identifier: "it_IT")
        static let posixLocale = Locale(identifier: "en_US_POSIX")

        /// Short localized day header (e.g. "Wed 18 Dec" / "Mer 18 Dic").
        static let italianHeaderDay: DateFormatter = {
            let formatter = DateFormatter()
            formatter.calendar = Calendar(identifier: .gregorian)
            formatter.locale = Locale.autoupdatingCurrent
            formatter.dateFormat = "EEE d MMM"
            return formatter
        }()

        /// 24-hour clock time (e.g. "07:45").
        static let italianTimeHHmm: DateFormatter = {
            let formatter = DateFormatter()
            formatter.calendar = Calendar(identifier: .gregorian)
            formatter.locale = posixLocale
            formatter.dateFormat = "HH:mm"
            return formatter
        }()

        /// ISO calendar day key ("yyyy-MM-dd").
        static let dayYMD: DateFormatter = {
            let formatter = DateFormatter()
            formatter.calendar = Calendar(identifier: .gregorian)
            formatter.locale = posixLocale
            formatter.dateFormat = "yyyy-MM-dd"
            return formatter
        }()

        /// Locale-aware grouped integer formatter (e.g. "8,450" / "8.450").
        static let integer: NumberFormatter = {
            let formatter = NumberFormatter()
            formatter.locale = Locale.autoupdatingCurrent
            formatter.numberStyle = .decimal
            formatter.maximumFractionDigits = 0
            return formatter
        }()
    }
}

// MARK: - 120fps Scroll-Safe Horizontal Scrub Overlay

/// Transparent UIKit gesture overlay for chart scrubbing inside vertical `ScrollView`s.
/// - Horizontal pans (`|vx| > |vy| * 1.1`) lock immediately into scrubbing without vertical scroll interference.
/// - Vertical pans fail `gestureRecognizerShouldBegin` so `ScrollView` scrolling stays 100% fluid.
/// - Short press-and-hold (`0.14s`) also enters scrubbing without requiring initial horizontal velocity.
struct HorizontalScrubOverlay: UIViewRepresentable {
    let onScrubChanged: (CGFloat) -> Void
    let onScrubEnded: () -> Void

    func makeCoordinator() -> Coordinator {
        Coordinator(onScrubChanged: onScrubChanged, onScrubEnded: onScrubEnded)
    }

    func makeUIView(context: Context) -> UIView {
        let view = UIView(frame: .zero)
        view.backgroundColor = .clear
        view.isMultipleTouchEnabled = false

        let pan = UIPanGestureRecognizer(target: context.coordinator, action: #selector(Coordinator.handlePan(_:)))
        pan.maximumNumberOfTouches = 1
        pan.delegate = context.coordinator
        view.addGestureRecognizer(pan)

        let longPress = UILongPressGestureRecognizer(
            target: context.coordinator,
            action: #selector(Coordinator.handleLongPress(_:))
        )
        longPress.minimumPressDuration = 0.14
        longPress.allowableMovement = 14
        longPress.delegate = context.coordinator
        view.addGestureRecognizer(longPress)

        return view
    }

    func updateUIView(_ uiView: UIView, context: Context) {
        context.coordinator.onScrubChanged = onScrubChanged
        context.coordinator.onScrubEnded = onScrubEnded
    }

    final class Coordinator: NSObject, UIGestureRecognizerDelegate {
        var onScrubChanged: (CGFloat) -> Void
        var onScrubEnded: () -> Void

        init(
            onScrubChanged: @escaping (CGFloat) -> Void,
            onScrubEnded: @escaping () -> Void
        ) {
            self.onScrubChanged = onScrubChanged
            self.onScrubEnded = onScrubEnded
        }

        func gestureRecognizerShouldBegin(_ gestureRecognizer: UIGestureRecognizer) -> Bool {
            if let pan = gestureRecognizer as? UIPanGestureRecognizer {
                let velocity = pan.velocity(in: pan.view)
                return abs(velocity.x) > abs(velocity.y) * 1.1
            }
            return true
        }

        func gestureRecognizer(
            _ gestureRecognizer: UIGestureRecognizer,
            shouldRecognizeSimultaneouslyWith otherGestureRecognizer: UIGestureRecognizer
        ) -> Bool {
            false
        }

        @objc func handlePan(_ recognizer: UIPanGestureRecognizer) {
            handleScrub(recognizer)
        }

        @objc func handleLongPress(_ recognizer: UILongPressGestureRecognizer) {
            handleScrub(recognizer)
        }

        private func handleScrub(_ recognizer: UIGestureRecognizer) {
            switch recognizer.state {
            case .began, .changed:
                guard let view = recognizer.view, view.bounds.width > 0 else { return }
                let fraction = min(1, max(0, recognizer.location(in: view).x / view.bounds.width))
                onScrubChanged(fraction)
            case .ended, .cancelled, .failed:
                onScrubEnded()
            default:
                break
            }
        }
    }
}
