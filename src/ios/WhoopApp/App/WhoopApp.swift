import SwiftUI

@main
struct WhoopApp: App {
    @UIApplicationDelegateAdaptor(WhoopAppDelegate.self) private var appDelegate

    var body: some Scene {
        WindowGroup {
            RootTabView(ble: appDelegate.ble, workout: appDelegate.workout)
                .preferredColorScheme(.dark)
        }
    }
}
