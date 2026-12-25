import Foundation

/// Minimal wire packet type identifiers supported by the safe-allowlist codec.
public enum PacketTypeCode: UInt8, Sendable {
    case command         = 35
    case commandResponse = 36
    case realtimeData    = 40
    case historicalData  = 47
    case event           = 48
    case metadata        = 49

    public var wireName: String {
        switch self {
        case .command:         return "COMMAND"
        case .commandResponse: return "COMMAND_RESPONSE"
        case .realtimeData:    return "REALTIME_DATA"
        case .historicalData:  return "HISTORICAL_DATA"
        case .event:           return "EVENT"
        case .metadata:        return "METADATA"
        }
    }
}

private let commandNames: [UInt8: String] = [
    3:  "TOGGLE_REALTIME_HR",
    7:  "REPORT_VERSION_INFO",
    10: "SET_CLOCK",
    11: "GET_CLOCK",
    14: "TOGGLE_GENERIC_HR_PROFILE",
    20: "ABORT_HISTORICAL_TRANSMITS",
    22: "SEND_HISTORICAL_DATA",
    23: "HISTORICAL_DATA_RESULT",
    26: "GET_BATTERY_LEVEL",
    35: "GET_HELLO_HARVARD",
    63: "SEND_R10_R11_REALTIME",
    96: "ENTER_HIGH_FREQ_SYNC",
    97: "EXIT_HIGH_FREQ_SYNC",
    98: "GET_EXTENDED_BATTERY_INFO",
]

private let eventNames: [UInt8: String] = [
    3:  "BATTERY_LEVEL",
    7:  "CHARGING_ON",
    8:  "CHARGING_OFF",
    9:  "WRIST_ON",
    10: "WRIST_OFF",
    11: "BLE_CONNECTION_UP",
    12: "BLE_CONNECTION_DOWN",
    13: "RTC_LOST",
    14: "DOUBLE_TAP",
    15: "BOOT",
    16: "SET_RTC",
    21: "BATTERY_PACK_CONNECTED",
    22: "BATTERY_PACK_REMOVED",
    23: "BLE_BONDED",
    24: "BLE_HR_PROFILE_ENABLED",
    25: "BLE_HR_PROFILE_DISABLED",
    97: "HIGH_FREQ_SYNC_ENABLED",
    98: "HIGH_FREQ_SYNC_DISABLED",
]

private let metadataNames: [UInt8: String] = [
    1: "HISTORY_START",
    2: "HISTORY_END",
    3: "HISTORY_COMPLETE",
]

private func formatCode(_ table: [UInt8: String], _ code: UInt8) -> String {
    if let name = table[code] {
        return "\(name)(\(code))"
    }
    return String(format: "0x%02X(%d)", code, code)
}

@inline(__always) private func readU8(_ f: [UInt8], _ off: Int) -> Int? {
    off + 1 <= f.count ? Int(f[off]) : nil
}

@inline(__always) private func readU16(_ f: [UInt8], _ off: Int) -> Int? {
    off + 2 <= f.count ? Int(f[off]) | (Int(f[off + 1]) << 8) : nil
}

@inline(__always) private func readU32(_ f: [UInt8], _ off: Int) -> UInt32? {
    guard off + 4 <= f.count else { return nil }
    return UInt32(f[off])
        | (UInt32(f[off + 1]) << 8)
        | (UInt32(f[off + 2]) << 16)
        | (UInt32(f[off + 3]) << 24)
}

@inline(__always) private func readF32(_ f: [UInt8], _ off: Int) -> Double? {
    guard let bits = readU32(f, off) else { return nil }
    let val = Double(Float(bitPattern: bits))
    return val.isFinite ? val : nil
}

public struct ParsedFrame: Codable, Equatable, Sendable {
    public let ok: Bool
    public let typeName: String
    public let seq: Int?
    public let cmdName: String?
    public let crcOK: Bool?
    public let lenBytes: Int
    public let rawHex: String
    public let parsed: [String: ParsedValue]

    /// Explicit charging state decoded strictly from `EVENT(BATTERY_LEVEL)` (`u8 @ 26 bit 0`)
    /// or explicit strap charging events (`CHARGING_ON(7)`, `CHARGING_OFF(8)`,
    /// `BATTERY_PACK_CONNECTED(21)`, `BATTERY_PACK_REMOVED(22)`).
    /// Never inferred from battery voltage (`mV`).
    public var isCharging: Bool? {
        guard ok, crcOK == true, typeName == "EVENT" else { return nil }
        guard let ev = parsed["event"]?.stringValue else { return nil }
        if ev.hasPrefix("BATTERY_LEVEL") {
            return parsed["battery_charging"]?.intValue.map { ($0 & 1) != 0 }
        }
        if ev.hasPrefix("CHARGING_ON") || ev.hasPrefix("BATTERY_PACK_CONNECTED") {
            return true
        }
        if ev.hasPrefix("CHARGING_OFF") || ev.hasPrefix("BATTERY_PACK_REMOVED") {
            return false
        }
        return nil
    }
}

/// Decode a single framed BLE packet into a normalized `ParsedFrame`.
public func parseFrame(_ frame: [UInt8]) -> ParsedFrame {
    let rawHex = frame.map { String(format: "%02x", $0) }.joined()
    guard frame.count >= 8, frame[0] == frameStartByte else {
        return ParsedFrame(
            ok: false,
            typeName: "INVALID/FRAGMENT",
            seq: nil,
            cmdName: nil,
            crcOK: nil,
            lenBytes: frame.count,
            rawHex: rawHex,
            parsed: [:]
        )
    }

    let check = verifyFrame(frame)
    let pktByte = frame[4]
    let seq = Int(frame[5])
    let pktType = PacketTypeCode(rawValue: pktByte)
    let typeName = pktType?.wireName ?? "type\(pktByte)"
    let cmdName: String? = (pktType == .command || pktType == .commandResponse) && frame.count > 6
        ? formatCode(commandNames, frame[6])
        : nil

    guard check.ok else {
        return ParsedFrame(
            ok: false,
            typeName: typeName,
            seq: seq,
            cmdName: cmdName,
            crcOK: false,
            lenBytes: frame.count,
            rawHex: rawHex,
            parsed: [:]
        )
    }

    var parsed: [String: ParsedValue] = [:]

    switch pktType {
    case .realtimeData:
        decodeRealtimeData(frame, length: check.length, into: &parsed)
    case .historicalData:
        decodeHistoricalData(frame, into: &parsed)
    case .event:
        decodeEvent(frame, length: check.length, into: &parsed)
    case .commandResponse:
        decodeCommandResponse(frame, length: check.length, into: &parsed)
    case .metadata:
        decodeMetadata(frame, length: check.length, into: &parsed)
    case .command, .none:
        break
    }

    return ParsedFrame(
        ok: true,
        typeName: typeName,
        seq: seq,
        cmdName: cmdName,
        crcOK: true,
        lenBytes: frame.count,
        rawHex: rawHex,
        parsed: parsed
    )
}

private func decodeRealtimeData(_ frame: [UInt8], length: Int?, into parsed: inout [String: ParsedValue]) {
    let bodyEnd = min(length ?? frame.count, frame.count)
    let body = Array(frame[0..<bodyEnd])
    if let ts = readU32(body, 6) { parsed["timestamp"] = .int(Int(ts)) }
    if let ss = readU16(body, 10) { parsed["subseconds"] = .int(ss) }
    if let hr = readU8(body, 12) { parsed["heart_rate"] = .int(hr) }
    let rrn = readU8(body, 13) ?? 0
    if body.count > 13 { parsed["rr_count"] = .int(rrn) }
    var rrVals: [Int] = []
    for idx in 0..<rrn {
        guard let val = readU16(body, 14 + idx * 2) else { break }
        if val != 0 {
            rrVals.append(val)
        }
    }
    parsed["rr_intervals"] = .intArray(rrVals)
}

private func decodeHistoricalData(_ frame: [UInt8], into parsed: inout [String: ParsedValue]) {
    let version = Int(frame[5])
    parsed["hist_version"] = .int(version)
    guard [5, 7, 9, 12, 24].contains(version) else { return }

    if let unix = readU32(frame, 11) { parsed["unix"] = .int(Int(unix)) }
    if let hr = readU8(frame, 21) { parsed["heart_rate"] = .int(hr) }
    let rrn = readU8(frame, 22) ?? 0
    if frame.count > 22 { parsed["rr_count"] = .int(rrn) }

    var rrVals: [Int] = []
    for idx in 0..<min(rrn, 4) {
        if let val = readU16(frame, 23 + idx * 2), val != 0 {
            rrVals.append(val)
        }
    }
    parsed["rr_intervals"] = .intArray(rrVals)

    guard version == 12 || version == 24 else { return }

    if let gx = readF32(frame, 40) { parsed["gravity_x"] = .double(gx) }
    if let gy = readF32(frame, 44) { parsed["gravity_y"] = .double(gy) }
    if let gz = readF32(frame, 48) { parsed["gravity_z"] = .double(gz) }
    if let red = readU16(frame, 68) { parsed["spo2_red"] = .int(red) }
    if let ir = readU16(frame, 70) { parsed["spo2_ir"] = .int(ir) }
    if let temp = readU16(frame, 72) { parsed["skin_temp_raw"] = .int(temp) }
    if let resp = readU16(frame, 80) { parsed["resp_rate_raw"] = .int(resp) }
    if let sq = readU16(frame, 82) { parsed["signal_quality"] = .int(sq) }

    if frame.count >= 92,
       parsed["resp_rate_raw"]?.intValue == 2817,
       let u86 = readU16(frame, 86),
       u86 > 0 && u86 <= 32767 {
        parsed["raw_spo2_u86"] = .int(u86)
    }
}

private func decodeEvent(_ frame: [UInt8], length: Int?, into parsed: inout [String: ParsedValue]) {
    guard frame.count > 6 else { return }
    let evCode = frame[6]
    parsed["event"] = .string(formatCode(eventNames, evCode))
    if let ts = readU32(frame, 8) {
        parsed["event_timestamp"] = .int(Int(ts))
    }

    if evCode == 3 { // BATTERY_LEVEL
        if let soc = readU16(frame, 17), soc <= 1100 {
            parsed["battery_pct"] = .double(Double(soc) / 10.0)
        }
        if let mv = readU16(frame, 21), (3000...4300).contains(mv) {
            parsed["battery_mV"] = .int(mv)
        }
        if let length, 26 < length, let ch = readU8(frame, 26) {
            parsed["battery_charging"] = .int(ch & 1)
        }
    }
}

private func decodeCommandResponse(_ frame: [UInt8], length: Int?, into parsed: inout [String: ParsedValue]) {
    guard frame.count > 6 else { return }
    let cmdCode = frame[6]
    parsed["resp_cmd"] = .string(formatCode(commandNames, cmdCode))
    guard let length, length >= 7 else { return }

    let payEnd = min(length, frame.count)
    let pay = Array(frame[7..<payEnd])

    switch cmdCode {
    case WhoopCommand.getBatteryLevel.rawValue where pay.count >= 4:
        let raw = Int(pay[2]) | (Int(pay[3]) << 8)
        parsed["battery_pct"] = .double(Double(raw) / 10.0)

    case WhoopCommand.getClock.rawValue where pay.count >= 6:
        let clock = UInt32(pay[2])
            | (UInt32(pay[3]) << 8)
            | (UInt32(pay[4]) << 16)
            | (UInt32(pay[5]) << 24)
        parsed["clock"] = .int(Int(clock))

    case WhoopCommand.getExtendedBatteryInfo.rawValue where pay.count >= 9:
        let mv = Int(pay[7]) | (Int(pay[8]) << 8)
        parsed["battery_mV"] = .int(mv)

    case WhoopCommand.reportVersionInfo.rawValue where pay.count >= 31:
        let buf = pay.count >= 35 ? Array(pay[0..<35]) : (Array(pay[0..<31]) + [0, 0, 0, 0])
        func le32(_ at: Int) -> UInt32 {
            UInt32(buf[at])
                | (UInt32(buf[at + 1]) << 8)
                | (UInt32(buf[at + 2]) << 16)
                | (UInt32(buf[at + 3]) << 24)
        }
        parsed["fw_harvard"] = .string("\(le32(3)).\(le32(7)).\(le32(11)).\(le32(15))")
        parsed["fw_boylston"] = .string("\(le32(19)).\(le32(23)).\(le32(27)).\(le32(31))")

    default:
        break
    }
}

private func decodeMetadata(_ frame: [UInt8], length: Int?, into parsed: inout [String: ParsedValue]) {
    guard frame.count > 6 else { return }
    parsed["meta_type"] = .string(formatCode(metadataNames, frame[6]))
    guard let length, length >= 21, frame.count >= 21 else { return }

    if let unix = readU32(frame, 7) { parsed["unix"] = .int(Int(unix)) }
    if let subsec = readU16(frame, 11) { parsed["subsec"] = .int(subsec) }
    if let unk0 = readU32(frame, 13) { parsed["unk0"] = .int(Int(unk0)) }
    if let trim = readU32(frame, 17) { parsed["trim_cursor"] = .int(Int(trim)) }
}
