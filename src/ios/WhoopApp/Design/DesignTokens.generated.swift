// AUTO-GENERATED FILE — DO NOT EDIT DIRECTLY.
// Source of truth: design/tokens.json
// Regenerate with: python3 design/generate_tokens.py --swift

import SwiftUI

enum WH {
    enum Color {
        // bg
        static let bgCanvasTop = SwiftUI.Color(red: 0.1569, green: 0.2000, blue: 0.2235, opacity: 1.0000)
        static let bgCanvasBottom = SwiftUI.Color(red: 0.0627, green: 0.0824, blue: 0.0941, opacity: 1.0000)
        static let bgCanvas = SwiftUI.Color(red: 0.0627, green: 0.0824, blue: 0.0941, opacity: 1.0000)
        static let bgSurface = SwiftUI.Color(red: 0.0902, green: 0.1176, blue: 0.1373, opacity: 1.0000)
        static let bgSurfaceElevated = SwiftUI.Color(red: 0.1216, green: 0.1529, blue: 0.1765, opacity: 1.0000)
        static let bgSurfaceSubtle = SwiftUI.Color(red: 0.1569, green: 0.1961, blue: 0.2235, opacity: 1.0000)
        static let bgElevated = SwiftUI.Color(red: 0.1216, green: 0.1529, blue: 0.1765, opacity: 1.0000)
        static let bgInteractive = SwiftUI.Color(red: 0.1569, green: 0.1961, blue: 0.2235, opacity: 1.0000)

        // border
        static let borderSubtle = SwiftUI.Color(red: 1.0000, green: 1.0000, blue: 1.0000, opacity: 0.0600)
        static let borderDefault = SwiftUI.Color(red: 1.0000, green: 1.0000, blue: 1.0000, opacity: 0.0900)
        static let borderStrong = SwiftUI.Color(red: 1.0000, green: 1.0000, blue: 1.0000, opacity: 0.1400)

        // text
        static let textPrimary = SwiftUI.Color(red: 1.0000, green: 1.0000, blue: 1.0000, opacity: 1.0000)
        static let textSecondary = SwiftUI.Color(red: 0.6392, green: 0.6941, blue: 0.7294, opacity: 1.0000)
        static let textTertiary = SwiftUI.Color(red: 0.4314, green: 0.4941, blue: 0.5333, opacity: 1.0000)
        static let textMuted = SwiftUI.Color(red: 0.4314, green: 0.4941, blue: 0.5333, opacity: 1.0000)

        // recovery
        static let recoveryHigh = SwiftUI.Color(red: 0.0863, green: 0.9255, blue: 0.0235, opacity: 1.0000)
        static let recoveryMid = SwiftUI.Color(red: 1.0000, green: 0.8706, blue: 0.0000, opacity: 1.0000)
        static let recoveryLow = SwiftUI.Color(red: 1.0000, green: 0.0000, blue: 0.1490, opacity: 1.0000)
        static let recoveryCalibrating = SwiftUI.Color(red: 0.3529, green: 0.3961, blue: 0.4471, opacity: 1.0000)
        static let recoveryHighBg = SwiftUI.Color(red: 0.0863, green: 0.9255, blue: 0.0235, opacity: 0.1200)
        static let recoveryMidBg = SwiftUI.Color(red: 1.0000, green: 0.8706, blue: 0.0000, opacity: 0.1200)
        static let recoveryLowBg = SwiftUI.Color(red: 1.0000, green: 0.0000, blue: 0.1490, opacity: 0.1200)
        static let recoveryCalibratingBg = SwiftUI.Color(red: 0.3529, green: 0.3961, blue: 0.4471, opacity: 0.1200)

        // pillar
        static let pillarStrain = SwiftUI.Color(red: 0.0000, green: 0.5765, blue: 0.9059, opacity: 1.0000)
        static let pillarSleep = SwiftUI.Color(red: 0.4824, green: 0.6314, blue: 0.7333, opacity: 1.0000)
        static let pillarHrv = SwiftUI.Color(red: 0.0000, green: 0.9451, blue: 0.6235, opacity: 1.0000)

        // accent
        static let accentTeal = SwiftUI.Color(red: 0.0000, green: 0.9451, blue: 0.6235, opacity: 1.0000)
        static let accentTealSoft = SwiftUI.Color(red: 0.0000, green: 0.9451, blue: 0.6235, opacity: 0.1200)
        static let accentTealBorder = SwiftUI.Color(red: 0.0000, green: 0.9451, blue: 0.6235, opacity: 0.2400)
        static let accentRecoveryBlue = SwiftUI.Color(red: 0.4039, green: 0.6824, blue: 0.9020, opacity: 1.0000)

        // sleep
        static let sleepDeep = SwiftUI.Color(red: 0.4314, green: 0.3373, blue: 0.8118, opacity: 1.0000)
        static let sleepRem = SwiftUI.Color(red: 0.0000, green: 0.7686, blue: 0.7059, opacity: 1.0000)
        static let sleepLight = SwiftUI.Color(red: 0.4824, green: 0.6314, blue: 0.7333, opacity: 1.0000)
        static let sleepWake = SwiftUI.Color(red: 0.8980, green: 0.5843, blue: 0.2078, opacity: 1.0000)
        static let sleepUnknown = SwiftUI.Color(red: 1.0000, green: 1.0000, blue: 1.0000, opacity: 0.0600)

        // zone
        static let zoneZ1 = SwiftUI.Color(red: 0.6392, green: 0.6941, blue: 0.7294, opacity: 1.0000)
        static let zoneZ2 = SwiftUI.Color(red: 0.0000, green: 0.5765, blue: 0.9059, opacity: 1.0000)
        static let zoneZ3 = SwiftUI.Color(red: 0.0863, green: 0.9255, blue: 0.0235, opacity: 1.0000)
        static let zoneZ4 = SwiftUI.Color(red: 1.0000, green: 0.8706, blue: 0.0000, opacity: 1.0000)
        static let zoneZ5 = SwiftUI.Color(red: 1.0000, green: 0.0000, blue: 0.1490, opacity: 1.0000)

        // chart
        static let chartGridline = SwiftUI.Color(red: 1.0000, green: 1.0000, blue: 1.0000, opacity: 0.0600)
        static let chartBaselineBand = SwiftUI.Color(red: 1.0000, green: 1.0000, blue: 1.0000, opacity: 0.0600)
        static let chartRingTrack = SwiftUI.Color(red: 1.0000, green: 1.0000, blue: 1.0000, opacity: 0.0800)
    }

    enum Font {
        // fontSize
        static let sizeHero: CGFloat = 44
        static let sizeKpi: CGFloat = 30
        static let sizeMetric: CGFloat = 22
        static let sizeTitle: CGFloat = 20
        static let sizeSubtitle: CGFloat = 16
        static let sizeBody: CGFloat = 14
        static let sizeCaption: CGFloat = 12
        static let sizeLabel: CGFloat = 11

        // fontWeight
        static let weightRegular: SwiftUI.Font.Weight = .regular
        static let weightMedium: SwiftUI.Font.Weight = .medium
        static let weightSemibold: SwiftUI.Font.Weight = .semibold
        static let weightBold: SwiftUI.Font.Weight = .bold
        static let weightExtrabold: SwiftUI.Font.Weight = .heavy
    }

    enum FontFamily {
        static let sansRegular: String = "PlusJakartaSans-Regular"
        static let sansMedium: String = "PlusJakartaSans-Medium"
        static let sansSemibold: String = "PlusJakartaSans-SemiBold"
        static let sansBold: String = "PlusJakartaSans-Bold"
        static let numericRegular: String = "D-DIN"
        static let numericBold: String = "D-DIN-Bold"
    }

    enum Tracking {
        static let tight: CGFloat = -0.28 // -0.02em
        static let normal: CGFloat = 0 // 0em
        static let wide: CGFloat = 0.84 // 0.06em
        static let label: CGFloat = 1.1 // 0.10em
    }

    enum Ring {
        static let strokeWidth: CGFloat = 8
        static let strokeWidthCompact: CGFloat = 5
        static let trackColor = SwiftUI.Color(red: 1.0000, green: 1.0000, blue: 1.0000, opacity: 0.0800)
    }

    enum Chart {
        static let lineWidth: CGFloat = 2
        static let barRadius: CGFloat = 4
        static let gridColor = SwiftUI.Color(red: 1.0000, green: 1.0000, blue: 1.0000, opacity: 0.0600)
    }

    enum Radius {
        static let sm: CGFloat = 8
        static let md: CGFloat = 12
        static let lg: CGFloat = 16
        static let pill: CGFloat = 9999
    }

    enum Space {
        static let s0: CGFloat = 0
        static let s1: CGFloat = 4
        static let s2: CGFloat = 8
        static let s3: CGFloat = 12
        static let s4: CGFloat = 16
        static let s5: CGFloat = 20
        static let s6: CGFloat = 24
        static let s8: CGFloat = 32
        static let s10: CGFloat = 40
        static let s12: CGFloat = 48
    }
}
