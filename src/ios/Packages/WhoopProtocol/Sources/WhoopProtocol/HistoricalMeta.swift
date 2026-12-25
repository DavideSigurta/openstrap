import Foundation

/// Classification of a `METADATA` frame (packet type 49) for historical offload sequencing.
public enum HistoricalMeta: Equatable, Sendable {
    case start
    case end(unix: UInt32, trim: UInt32)
    case complete
    case other
}

/// Classify a decoded `METADATA` frame into its historical offload control state.
public func classifyHistoricalMeta(_ frame: ParsedFrame) -> HistoricalMeta {
    guard frame.ok, frame.crcOK == true, frame.typeName == "METADATA" else { return .other }
    guard case .string(let metaName)? = frame.parsed["meta_type"] else { return .other }

    if metaName.hasPrefix("HISTORY_START") {
        return .start
    } else if metaName.hasPrefix("HISTORY_COMPLETE") {
        return .complete
    } else if metaName.hasPrefix("HISTORY_END") {
        guard case .int(let unix)? = frame.parsed["unix"],
              case .int(let trim)? = frame.parsed["trim_cursor"] else {
            return .other
        }
        return .end(unix: UInt32(truncatingIfNeeded: unix), trim: UInt32(truncatingIfNeeded: trim))
    }
    return .other
}
