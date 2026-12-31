import Foundation

/// Curated, safe command set for OpenStrap telemetry interoperability (compatible with WHOOP 4.0 BLE).
///
/// Firmware-mutating and destructive opcodes (DFU, reboot, ship-mode, force-trim,
/// wipe, fuel-gauge reset) are deliberately excluded.
public enum WhoopCommand: UInt8, CaseIterable, Sendable {
    case toggleRealtimeHR         = 3
    case reportVersionInfo        = 7
    case setClock                 = 10
    case getClock                 = 11
    /// Toggle standard BLE Heart Rate Service (`0x180D`) broadcast for third-party fitness apps.
    /// Payload: `[0x01]` = enable, `[0x00]` = disable. Confirmed by events 24/25.
    case toggleGenericHRProfile   = 14
    /// `ABORT_HISTORICAL_TRANSMITS`: stops an active historical stream without modifying trim cursors.
    case abortHistoricalTransmits = 20
    case sendHistoricalData       = 22
    case historicalDataResult     = 23
    case getBatteryLevel          = 26
    case getHelloHarvard          = 35
    /// Toggle high-rate raw debug streams (`[0x00]` = off, `[0x01]` = on).
    case sendR10R11Realtime       = 63
    case enterHighFreqSync        = 96
    case exitHighFreqSync         = 97
    case getExtendedBatteryInfo   = 98

    /// Wire packet type byte for `COMMAND`.
    public static let commandType: UInt8 = 35

    /// Encode this command into a framed BLE packet ready for GATT write.
    public func frame(seq: UInt8, payload: [UInt8] = [0x00]) -> [UInt8] {
        frameFromPayload(payload, type: Self.commandType, seq: seq, cmd: rawValue)
    }

    /// Standard boolean toggle payload (`[0x01]` on, `[0x00]` off).
    public static func togglePayload(_ enabled: Bool) -> [UInt8] {
        [enabled ? 0x01 : 0x00]
    }

    /// `SET_CLOCK` (cmd 10) 9-byte payload (`<IIB`):
    /// `uint32 LE` unix epoch seconds + `uint32 LE` `0x00000439` (`[0x39, 0x04, 0x00, 0x00]`) + `0x00`.
    /// Validated on WHOOP 4.0 firmware 41.13.2.0+ / 41.16.2.0 (satisfies firmware length-guard `>= 5`).
    public static func setClockPayload(epochSec: UInt32) -> [UInt8] {
        [
            UInt8(epochSec & 0xFF),
            UInt8((epochSec >> 8) & 0xFF),
            UInt8((epochSec >> 16) & 0xFF),
            UInt8((epochSec >> 24) & 0xFF),
            0x39,
            0x04,
            0x00,
            0x00,
            0x00,
        ]
    }
}
