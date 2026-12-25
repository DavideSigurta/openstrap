import Foundation

/// Runtime configuration injected at build time from `Config/Secrets.xcconfig` -> `Info.plist`.
///
/// Host and port are kept separate in `.xcconfig` because `//` starts an xcconfig comment;
/// the `https://` URL is always composed safely in Swift.
struct AppConfig: Sendable {
    static let defaultDeviceId = "DEMO-STRAP-01"
    static let persistedDeviceIdKey = "openstrap.persistedDeviceId"

    let apiHost: String
    let apiPort: Int
    let apiToken: String
    let strapDeviceId: String

    var baseURL: URL? {
        guard !apiHost.isEmpty, apiPort > 0 else { return nil }
        var components = URLComponents()
        components.scheme = "https"
        components.host = apiHost
        components.port = apiPort
        return components.url
    }

    var isTokenConfigured: Bool {
        !apiToken.isEmpty
            && apiToken != "replace-with-api-token"
    }

    var maskedTokenPreview: String {
        guard !apiToken.isEmpty else { return "not set" }
        guard apiToken.count > 8 else { return "••••" }
        return "\(apiToken.prefix(4))••••\(apiToken.suffix(4))"
    }

    /// Resolve active device ID:
    /// 1. Explicit non-placeholder `STRAP_DEVICE_ID` from `Secrets.xcconfig` / `Info.plist`
    /// 2. Persisted strap serial captured automatically on first BLE pairing
    /// 3. Fallback `"DEMO-STRAP-01"`
    var resolvedDeviceId: String {
        if !strapDeviceId.isEmpty,
           strapDeviceId != Self.defaultDeviceId,
           !strapDeviceId.hasPrefix("$(") {
            return strapDeviceId
        }
        if let saved = UserDefaults.standard.string(forKey: Self.persistedDeviceIdKey)?
            .trimmingCharacters(in: .whitespacesAndNewlines),
           !saved.isEmpty {
            return saved
        }
        return strapDeviceId.isEmpty || strapDeviceId.hasPrefix("$(")
            ? Self.defaultDeviceId
            : strapDeviceId
    }

    /// Extract and persist a real strap serial from an advertised BLE name (e.g. `"WHOOP 4CXXXXXXX"`)
    /// on first pairing when no explicit `STRAP_DEVICE_ID` override is configured.
    @discardableResult
    static func persistDiscoveredSerial(from peripheralName: String?, defaults: UserDefaults = .standard) -> String? {
        guard let rawName = peripheralName?.trimmingCharacters(in: .whitespacesAndNewlines),
              !rawName.isEmpty else {
            return nil
        }
        let tokens = rawName.split(whereSeparator: { $0.isWhitespace || $0 == "-" })
        guard let candidate = tokens.last.map(String.init),
              candidate.count >= 6,
              candidate.uppercased() != "WHOOP",
              candidate.allSatisfy({ $0.isLetter || $0.isNumber }) else {
            return nil
        }
        let normalized = candidate.uppercased()
        defaults.set(normalized, forKey: persistedDeviceIdKey)
        return normalized
    }

    static func loadFromBundle(_ bundle: Bundle = .main) -> AppConfig {
        let host = (bundle.object(forInfoDictionaryKey: "WHOOP_API_HOST") as? String ?? "")
            .trimmingCharacters(in: .whitespacesAndNewlines)
        let portString = (bundle.object(forInfoDictionaryKey: "WHOOP_API_PORT") as? String ?? "8443")
            .trimmingCharacters(in: .whitespacesAndNewlines)
        let port = Int(portString) ?? 8443
        let token = (bundle.object(forInfoDictionaryKey: "WHOOP_API_TOKEN") as? String ?? "")
            .trimmingCharacters(in: .whitespacesAndNewlines)
        let deviceId = (bundle.object(forInfoDictionaryKey: "STRAP_DEVICE_ID") as? String ?? "")
            .trimmingCharacters(in: .whitespacesAndNewlines)

        return AppConfig(
            apiHost: host,
            apiPort: port,
            apiToken: token,
            strapDeviceId: deviceId.isEmpty ? defaultDeviceId : deviceId
        )
    }
}
