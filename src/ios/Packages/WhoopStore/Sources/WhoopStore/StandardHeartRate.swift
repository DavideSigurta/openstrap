import Foundation

/// Pure parser for the standard BLE Heart Rate Measurement characteristic (0x2A37).
/// Works even before custom WHOOP bonding completes.
public enum StandardHeartRate {
    public static func parse(_ data: [UInt8]) -> (hr: Int, rrMs: [Int])? {
        guard !data.isEmpty else { return nil }
        let flags = data[0]
        var idx = 1
        let hr: Int
        if flags & 0x01 != 0 {
            guard idx + 1 < data.count else { return nil }
            hr = Int(data[idx]) | (Int(data[idx + 1]) << 8)
            idx += 2
        } else {
            guard idx < data.count else { return nil }
            hr = Int(data[idx])
            idx += 1
        }
        if flags & 0x08 != 0 { idx += 2 } // Skip Energy Expended
        var rrMs: [Int] = []
        if (flags >> 4) & 0x01 != 0 {
            while idx + 1 < data.count {
                let raw = Int(data[idx]) | (Int(data[idx + 1]) << 8)
                rrMs.append(Int((Double(raw) / 1024.0 * 1000.0).rounded()))
                idx += 2
            }
        }
        return (hr, rrMs)
    }
}
