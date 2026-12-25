import SwiftUI
import WhoopStore

/// Shared workout history card used across `HomeView` (ScrollView) and `WorkoutView` (List).
/// Displays offline-persisted `ManualWorkoutRecord` fields enriched with server-computed
/// `DailyWorkoutSummaryPayload` metrics (`strain`, `avgHr`, `peakHr`, `hrr1Min`) when available.
struct WorkoutHistoryRow: View {
    let workout: ManualWorkoutRecord
    let serverSummary: DailyWorkoutSummaryPayload?
    var onRequestDelete: (() -> Void)? = nil

    var body: some View {
        let category = WorkoutCategory(rawOrLegacy: workout.category)
        let activeSeconds = workout.activeDurationS
            ?? serverSummary?.activeDurationS
            ?? max(1, Int((workout.endTs - workout.startTs).rounded()))
        let tags = (try? workout.decodedTags()) ?? []
        let protocolTag = Self.recoveryProtocolLabel(workout.recoveryProtocol)
        let effectiveStrain = serverSummary?.strain ?? workout.strain

        HStack(alignment: .center, spacing: 12) {
            ZStack {
                RoundedRectangle(cornerRadius: 10, style: .continuous)
                    .fill(WH.Color.strainBlue.opacity(0.18))
                    .frame(width: 42, height: 42)
                Image(systemName: category.icon)
                    .foregroundStyle(WH.Color.strainBlue)
            }

            VStack(alignment: .leading, spacing: 4) {
                HStack(spacing: 6) {
                    Text(category.localizedLabel)
                        .font(.subheadline.bold())
                        .foregroundStyle(WH.Color.textPrimary)
                    Text("• \(Self.formatActiveDuration(activeSeconds))")
                        .font(.caption.monospacedDigit())
                        .foregroundStyle(WH.Color.textSecondary)

                    if let protocolTag {
                        Text(protocolTag)
                            .font(.system(size: 9, weight: .bold))
                            .tracking(0.6)
                            .padding(.horizontal, 6)
                            .padding(.vertical, 2)
                            .background(WH.Color.hrvTeal.opacity(0.18), in: Capsule())
                            .foregroundStyle(WH.Color.hrvTeal)
                    }
                }

                if let telemetryLine = serverTelemetryLine(serverSummary, workout: workout) {
                    Text(telemetryLine)
                        .font(.caption2.monospacedDigit())
                        .foregroundStyle(WH.Color.textSecondary)
                        .lineLimit(1)
                }

                HStack(spacing: 6) {
                    Text(Date(timeIntervalSince1970: workout.startTs).formatted(date: .abbreviated, time: .shortened))
                        .font(.caption2)
                        .foregroundStyle(WH.Color.textSecondary)

                    if !tags.isEmpty {
                        Text(tags.prefix(3).map { "#\($0)" }.joined(separator: " "))
                            .font(.caption2)
                            .foregroundStyle(WH.Color.hrvTeal)
                            .lineLimit(1)
                    }
                }
            }

            Spacer(minLength: 8)

            VStack(alignment: .trailing, spacing: 4) {
                HStack(spacing: 5) {
                    if let strain = effectiveStrain {
                        Text(String(format: "%.1f", strain))
                            .font(.caption.monospacedDigit().bold())
                            .padding(.horizontal, 8)
                            .padding(.vertical, 3)
                            .background(WH.Color.strainBlue.opacity(0.22), in: Capsule())
                            .foregroundStyle(WH.Color.strainBlue)
                    }

                    if let srpe = workout.srpe {
                        Text("sRPE \(srpe)")
                            .font(.caption.monospacedDigit().bold())
                            .padding(.horizontal, 8)
                            .padding(.vertical, 3)
                            .background(WH.Color.surface2, in: Capsule())
                            .foregroundStyle(WH.Color.textPrimary)
                    }
                }

                HStack(spacing: 8) {
                    Text(workout.syncedAt != nil ? "Saved" : "Pending")
                        .font(.system(size: 10, weight: .semibold))
                        .foregroundStyle(workout.syncedAt != nil ? WH.Color.recoveryGreen : WH.Color.recoveryYellow)

                    if let onRequestDelete {
                        Button(action: onRequestDelete) {
                            Image(systemName: "trash")
                                .font(.system(size: 12, weight: .medium))
                                .foregroundStyle(WH.Color.textSecondary)
                                .padding(4)
                                .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                        .accessibilityLabel("Delete activity")
                    }
                }
            }
        }
        .whoopCard()
    }

    private func serverTelemetryLine(_ summary: DailyWorkoutSummaryPayload?, workout: ManualWorkoutRecord) -> String? {
        var parts: [String] = []
        if let avg = summary?.avgHr ?? workout.avgHr {
            parts.append(String(format: String(localized: "Avg HR %d"), Int(avg.rounded())))
        }
        if let peak = summary?.peakHr {
            parts.append(String(format: String(localized: "max %d"), peak))
        }
        if let kcal = summary?.caloriesKcal ?? workout.caloriesKcal, kcal > 0 {
            parts.append("\(Int(kcal.rounded())) kcal")
        }
        if let hrr1 = summary?.hrr1Min {
            let prefix = hrr1 >= 0 ? "-" : "+"
            parts.append(String(format: "HRR1 %@%.0f", prefix, abs(hrr1)))
        }
        return parts.isEmpty ? nil : parts.joined(separator: " • ")
    }

    static func recoveryProtocolLabel(_ value: String) -> String? {
        switch value.lowercased() {
        case "active": return String(localized: "ACTIVE")
        case "passive": return String(localized: "PASSIVE")
        default: return nil
        }
    }

    static func formatActiveDuration(_ seconds: Int) -> String {
        let clamped = max(1, seconds)
        if clamped < 60 {
            return "\(clamped)s"
        }
        let totalMinutes = clamped / 60
        let hours = totalMinutes / 60
        let minutes = totalMinutes % 60
        if hours > 0 {
            return "\(hours)h \(minutes)m"
        }
        return "\(totalMinutes) min"
    }

    static func serverWorkoutsLookup(from cachedDays: [DailyMetricPayload]) -> [String: DailyWorkoutSummaryPayload] {
        var map: [String: DailyWorkoutSummaryPayload] = [:]
        for day in cachedDays {
            for wk in day.workouts where map[wk.workoutId] == nil {
                map[wk.workoutId] = wk
            }
        }
        return map
    }
}
