import SwiftUI

/// OpenStrap circular biometric ring:
/// - Exact `WH.Ring.strokeWidth` (`8pt`) rounded cap stroke on `WH.Color.ringTrack` (`white 8%`)
/// - Zero neon glow
/// - Centered `D-DIN-Bold` tabular value
/// - Uppercase `+10%` tracking (`WH.Tracking.label`) `PlusJakartaSans-SemiBold` label underneath
struct MetricRing: View {
    let title: String
    let valueText: String
    let subtitle: String?
    let progress: Double // 0.0 ... 1.0
    let accentColor: Color
    var size: CGFloat = 104
    var strokeWidth: CGFloat = WH.Ring.strokeWidth
    var isCalibrating: Bool = false
    var badgeText: String? = nil
    /// Optional fixed height for the ring slot so rings of different diameters
    /// share the same center line and their labels align on the same baseline.
    var ringSlotHeight: CGFloat? = nil

    private var clamped: Double { min(1.0, max(0.0, progress)) }

    var body: some View {
        VStack(spacing: 8) {
            ZStack {
                if isCalibrating {
                    Circle()
                        .stroke(
                            WH.Color.calibratingSlate.opacity(0.45),
                            style: StrokeStyle(lineWidth: strokeWidth, lineCap: .round, dash: [5, 5])
                        )
                } else {
                    Circle()
                        .stroke(WH.Color.ringTrack, lineWidth: strokeWidth)

                    if clamped > 0 {
                        Circle()
                            .trim(from: 0, to: clamped)
                            .stroke(
                                accentColor,
                                style: StrokeStyle(lineWidth: strokeWidth, lineCap: .round)
                            )
                            .rotationEffect(.degrees(-90))
                            .animation(.easeInOut(duration: 0.45), value: clamped)
                    }
                }

                VStack(spacing: 2) {
                    Text(isCalibrating ? "--%" : valueText)
                        .font(WH.Font.numeric(size * 0.27, bold: true))
                        .foregroundStyle(isCalibrating ? WH.Color.textSecondary : WH.Color.textPrimary)
                        .minimumScaleFactor(0.7)
                        .lineLimit(1)

                    if isCalibrating {
                        Text("CALIBR.")
                            .font(WH.Font.sans(max(8, size * 0.085), weight: .semibold))
                            .tracking(WH.Tracking.label)
                            .foregroundStyle(WH.Color.calibratingSlate)
                            .lineLimit(1)
                    } else if let subtitle {
                        Text(subtitle)
                            .font(WH.Font.numeric(max(10, size * 0.105), bold: false))
                            .foregroundStyle(WH.Color.textSecondary)
                            .lineLimit(1)
                            .minimumScaleFactor(0.75)
                    }
                }
                .padding(.horizontal, strokeWidth + 4)

            }
            .frame(width: size, height: size)
            .frame(height: ringSlotHeight ?? size)

            VStack(spacing: 4) {
                Text(title.uppercased())
                    .font(WH.Font.sans(WH.Font.sizeLabel, weight: .semibold))
                    .tracking(WH.Tracking.label)
                    .foregroundStyle(WH.Color.textSecondary)
                    .lineLimit(1)

                // Fixed-height badge sub-slot reserved under all rings so the
                // `LIVE` pill never shifts the STRAIN ring or label.
                ZStack {
                    if let badgeText, !isCalibrating {
                        HStack(spacing: 4) {
                            Circle()
                                .fill(accentColor)
                                .frame(width: 5, height: 5)
                            Text(badgeText.uppercased())
                                .font(WH.Font.sans(8.5, weight: .bold))
                                .tracking(0.8)
                                .foregroundStyle(WH.Color.textPrimary)
                        }
                        .padding(.horizontal, 7)
                        .padding(.vertical, 2.5)
                        .background(WH.Color.bgSurfaceElevated, in: Capsule())
                        .overlay(Capsule().stroke(WH.Color.borderDefault, lineWidth: 1))
                    }
                }
                .frame(height: 18)
            }
        }
    }
}
