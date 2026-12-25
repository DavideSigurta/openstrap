import Foundation

public struct HRSample: Equatable, Codable, Sendable {
    public let ts: Int
    public let bpm: Int
    public init(ts: Int, bpm: Int) {
        self.ts = ts
        self.bpm = bpm
    }
}

public struct RRInterval: Equatable, Codable, Sendable {
    public let ts: Int
    public let rrMs: Int
    public init(ts: Int, rrMs: Int) {
        self.ts = ts
        self.rrMs = rrMs
    }
}

public struct WhoopEvent: Equatable, Codable, Sendable {
    public let ts: Int
    public let kind: String
    public let payload: [String: ParsedValue]
    public init(ts: Int, kind: String, payload: [String: ParsedValue]) {
        self.ts = ts
        self.kind = kind
        self.payload = payload
    }
}

public struct BatterySample: Equatable, Codable, Sendable {
    public let ts: Int
    public let soc: Double?
    public let mv: Int?
    public let charging: Bool?
    public init(ts: Int, soc: Double?, mv: Int?, charging: Bool? = nil) {
        self.ts = ts
        self.soc = soc
        self.mv = mv
        self.charging = charging
    }
}

public struct SpO2Sample: Equatable, Codable, Sendable {
    public let ts: Int
    public let red: Int
    public let ir: Int
    public let rawSpo2U86: Int?
    public let unit: String
    public init(ts: Int, red: Int, ir: Int, rawSpo2U86: Int? = nil, unit: String = "raw_adc") {
        self.ts = ts
        self.red = red
        self.ir = ir
        self.rawSpo2U86 = rawSpo2U86
        self.unit = unit
    }
}

public struct SkinTempSample: Equatable, Codable, Sendable {
    public let ts: Int
    public let raw: Int
    public let unit: String
    public init(ts: Int, raw: Int, unit: String = "raw_adc") {
        self.ts = ts
        self.raw = raw
        self.unit = unit
    }
}

public struct RespSample: Equatable, Codable, Sendable {
    public let ts: Int
    public let raw: Int
    public let unit: String
    public init(ts: Int, raw: Int, unit: String = "raw_adc") {
        self.ts = ts
        self.raw = raw
        self.unit = unit
    }
}

public struct GravitySample: Equatable, Codable, Sendable {
    public let ts: Int
    public let x: Double
    public let y: Double
    public let z: Double
    public let unit: String
    public init(ts: Int, x: Double, y: Double, z: Double, unit: String = "g") {
        self.ts = ts
        self.x = x
        self.y = y
        self.z = z
        self.unit = unit
    }
}

public struct Streams: Equatable, Codable, Sendable {
    public var hr: [HRSample]
    public var rr: [RRInterval]
    public var spo2: [SpO2Sample]
    public var skinTemp: [SkinTempSample]
    public var resp: [RespSample]
    public var gravity: [GravitySample]
    public var events: [WhoopEvent]
    public var battery: [BatterySample]

    public static let empty = Streams()

    public init(
        hr: [HRSample] = [],
        rr: [RRInterval] = [],
        spo2: [SpO2Sample] = [],
        skinTemp: [SkinTempSample] = [],
        resp: [RespSample] = [],
        gravity: [GravitySample] = [],
        events: [WhoopEvent] = [],
        battery: [BatterySample] = []
    ) {
        self.hr = hr
        self.rr = rr
        self.spo2 = spo2
        self.skinTemp = skinTemp
        self.resp = resp
        self.gravity = gravity
        self.events = events
        self.battery = battery
    }

    private enum CodingKeys: String, CodingKey {
        case hr, rr, spo2, skinTemp = "skin_temp", resp, gravity, events, battery
    }
}

private func toWallTimestamp(_ deviceTs: Int?, deviceClockRef: Int, wallClockRef: Int) -> Int? {
    guard let deviceTs else { return nil }
    return wallClockRef + (deviceTs - deviceClockRef)
}

private func appendBatterySample(_ out: inout Streams, ts: Int, parsed: [String: ParsedValue]) {
    let soc = parsed["battery_pct"]?.doubleValue
    let mv = parsed["battery_mV"]?.intValue
    guard soc != nil || mv != nil else { return }
    let charging = parsed["battery_charging"]?.intValue.map { $0 != 0 }
    out.battery.append(BatterySample(ts: ts, soc: soc, mv: mv, charging: charging))
}

/// Extract realtime HR, RR, events, and battery rows from decoded frames.
public func extractStreams(
    _ parsed: [ParsedFrame],
    deviceClockRef: Int,
    wallClockRef: Int
) -> Streams {
    var out = Streams()
    for frame in parsed where frame.ok && frame.crcOK == true {
        let p = frame.parsed
        switch frame.typeName {
        case "REALTIME_DATA":
            let ts = toWallTimestamp(p["timestamp"]?.intValue, deviceClockRef: deviceClockRef, wallClockRef: wallClockRef)
            if let ts, let bpm = p["heart_rate"]?.intValue, bpm != 0 {
                out.hr.append(HRSample(ts: ts, bpm: bpm))
            }
            if let ts, let rrs = p["rr_intervals"]?.intArrayValue {
                for rr in rrs { out.rr.append(RRInterval(ts: ts, rrMs: rr)) }
            }
        case "EVENT":
            guard let ts = p["event_timestamp"]?.intValue else { continue }
            let kind = p["event"]?.stringValue ?? ""
            if kind.hasPrefix("BATTERY_LEVEL") {
                appendBatterySample(&out, ts: ts, parsed: p)
            }
            var payload = p
            payload.removeValue(forKey: "event")
            payload.removeValue(forKey: "event_timestamp")
            out.events.append(WhoopEvent(ts: ts, kind: kind, payload: payload))
        case "COMMAND_RESPONSE":
            appendBatterySample(&out, ts: wallClockRef, parsed: p)
        default:
            continue
        }
    }
    return out
}

/// Extract historical offload biometric rows, events, and battery samples from decoded frames.
public func extractHistoricalStreams(
    _ parsed: [ParsedFrame],
    deviceClockRef: Int,
    wallClockRef: Int
) -> Streams {
    var out = Streams()
    for frame in parsed where frame.ok && frame.crcOK == true {
        let p = frame.parsed
        switch frame.typeName {
        case "HISTORICAL_DATA":
            guard let ts = p["unix"]?.intValue else { continue }
            if let bpm = p["heart_rate"]?.intValue, bpm != 0 {
                out.hr.append(HRSample(ts: ts, bpm: bpm))
            }
            if let rrs = p["rr_intervals"]?.intArrayValue {
                for rr in rrs { out.rr.append(RRInterval(ts: ts, rrMs: rr)) }
            }
            if let red = p["spo2_red"]?.intValue {
                out.spo2.append(
                    SpO2Sample(
                        ts: ts,
                        red: red,
                        ir: p["spo2_ir"]?.intValue ?? 0,
                        rawSpo2U86: p["raw_spo2_u86"]?.intValue
                    )
                )
            }
            if let raw = p["skin_temp_raw"]?.intValue {
                out.skinTemp.append(SkinTempSample(ts: ts, raw: raw))
            }
            if let raw = p["resp_rate_raw"]?.intValue {
                out.resp.append(RespSample(ts: ts, raw: raw))
            }
            if let gx = p["gravity_x"]?.doubleValue {
                out.gravity.append(
                    GravitySample(
                        ts: ts,
                        x: gx,
                        y: p["gravity_y"]?.doubleValue ?? 0,
                        z: p["gravity_z"]?.doubleValue ?? 0
                    )
                )
            }
        case "EVENT":
            guard let ts = p["event_timestamp"]?.intValue else { continue }
            let kind = p["event"]?.stringValue ?? ""
            if kind.hasPrefix("BATTERY_LEVEL") {
                appendBatterySample(&out, ts: ts, parsed: p)
            }
            var payload = p
            payload.removeValue(forKey: "event")
            payload.removeValue(forKey: "event_timestamp")
            out.events.append(WhoopEvent(ts: ts, kind: kind, payload: payload))
        case "COMMAND_RESPONSE":
            appendBatterySample(&out, ts: wallClockRef, parsed: p)
        default:
            continue
        }
    }
    return out
}
