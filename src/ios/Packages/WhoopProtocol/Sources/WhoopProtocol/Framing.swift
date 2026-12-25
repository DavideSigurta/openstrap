import Foundation

/// Wire-protocol start-of-frame marker.
public let frameStartByte: UInt8 = 0xAA
private let maxFrameLength = 4096

// Programmatically generated CRC-8/SMBus table (poly 0x07, init 0x00).
private let crc8Table: [UInt8] = {
    var table = [UInt8](repeating: 0, count: 256)
    for idx in 0..<256 {
        var crc = UInt8(idx)
        for _ in 0..<8 {
            crc = (crc & 0x80) != 0 ? ((crc << 1) ^ 0x07) : (crc << 1)
        }
        table[idx] = crc
    }
    return table
}()

// Programmatically generated IEEE 802.3 CRC-32 table (reflected poly 0xEDB88320).
private let crc32Table: [UInt32] = {
    var table = [UInt32](repeating: 0, count: 256)
    for idx in 0..<256 {
        var crc = UInt32(idx)
        for _ in 0..<8 {
            crc = (crc & 1) != 0 ? (0xEDB88320 ^ (crc >> 1)) : (crc >> 1)
        }
        table[idx] = crc
    }
    return table
}()

/// Compute CRC-8/SMBus (poly 0x07, init 0x00).
public func crc8(_ bytes: [UInt8]) -> UInt8 {
    var crc: UInt8 = 0
    for b in bytes {
        crc = crc8Table[Int(crc ^ b)]
    }
    return crc
}

/// Compute unsigned IEEE 802.3 CRC-32.
public func crc32(_ bytes: [UInt8]) -> UInt32 {
    var crc: UInt32 = 0xFFFFFFFF
    for b in bytes {
        crc = crc32Table[Int((crc ^ UInt32(b)) & 0xFF)] ^ (crc >> 8)
    }
    return crc ^ 0xFFFFFFFF
}

public struct FrameCheck: Equatable, Sendable {
    public let ok: Bool
    public let length: Int?
    public let crc8OK: Bool?
    public let crc32OK: Bool?

    public init(ok: Bool, length: Int? = nil, crc8OK: Bool? = nil, crc32OK: Bool? = nil) {
        self.ok = ok
        self.length = length
        self.crc8OK = crc8OK
        self.crc32OK = crc32OK
    }
}

/// Validate SOF marker, header length CRC-8, bounds, and inner CRC-32 trailer.
public func verifyFrame(_ frame: [UInt8]) -> FrameCheck {
    guard frame.count >= 8, frame[0] == frameStartByte else {
        return FrameCheck(ok: false)
    }
    let length = Int(frame[1]) | (Int(frame[2]) << 8)
    let hdrOK = crc8([frame[1], frame[2]]) == frame[3]
    guard hdrOK, length >= 7, length + 4 <= frame.count else {
        return FrameCheck(ok: false, length: length, crc8OK: hdrOK, crc32OK: nil)
    }
    let inner = Array(frame[4..<length])
    let expected = UInt32(frame[length])
        | (UInt32(frame[length + 1]) << 8)
        | (UInt32(frame[length + 2]) << 16)
        | (UInt32(frame[length + 3]) << 24)
    let bodyOK = crc32(inner) == expected
    return FrameCheck(ok: hdrOK && bodyOK, length: length, crc8OK: hdrOK, crc32OK: bodyOK)
}

/// Build a complete framed packet `[0xAA][len u16 LE][crc8][type][seq][cmd][payload...][crc32 LE]`.
public func frameFromPayload(
    _ payload: [UInt8],
    type: UInt8 = 35,
    seq: UInt8 = 0,
    cmd: UInt8 = 0
) -> [UInt8] {
    let inner: [UInt8] = [type, seq, cmd] + payload
    precondition(inner.count + 4 <= Int(UInt16.max), "WHOOP wire payload exceeds UInt16 frame length limit")
    let length = UInt16(inner.count + 4)
    let lenBytes: [UInt8] = [UInt8(length & 0xFF), UInt8(length >> 8)]
    let hdrCRC = crc8(lenBytes)
    let bodyCRC = crc32(inner)
    let trailer: [UInt8] = [
        UInt8(bodyCRC & 0xFF),
        UInt8((bodyCRC >> 8) & 0xFF),
        UInt8((bodyCRC >> 16) & 0xFF),
        UInt8((bodyCRC >> 24) & 0xFF),
    ]
    return [frameStartByte] + lenBytes + [hdrCRC] + inner + trailer
}

/// Stateful accumulator that reassembles framed BLE packets across fragmented GATT notifications.
public final class Reassembler {
    private var buffer: [UInt8] = []

    public init() {}

    public func reset() {
        buffer.removeAll(keepingCapacity: false)
    }

    public func feed(_ chunk: [UInt8]) -> [[UInt8]] {
        if !chunk.isEmpty {
            buffer.append(contentsOf: chunk)
        }
        var frames: [[UInt8]] = []
        while !buffer.isEmpty {
            guard let sofIdx = buffer.firstIndex(of: frameStartByte) else {
                buffer.removeAll(keepingCapacity: true)
                break
            }
            if sofIdx > 0 {
                buffer.removeFirst(sofIdx)
            }
            guard buffer.count >= 4 else { break }

            let length = Int(buffer[1]) | (Int(buffer[2]) << 8)
            if crc8([buffer[1], buffer[2]]) != buffer[3] || length < 7 || length > maxFrameLength {
                buffer.removeFirst(1)
                continue
            }

            let total = length + 4
            guard buffer.count >= total else { break }

            frames.append(Array(buffer.prefix(total)))
            buffer.removeFirst(total)
        }
        return frames
    }
}
