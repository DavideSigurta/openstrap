import UIKit

/// Application delegate ensuring headless background launches (`bluetooth-central` state
/// restoration and `BGTaskScheduler` wakes) synchronously initialize the single shared
/// `WhoopBLEManager` (`CBCentralManager(restoreIdentifier:)`) and register all `BGTask`
/// handlers before iOS delivers restored BLE events or background task callbacks.
@MainActor
final class WhoopAppDelegate: NSObject, UIApplicationDelegate {
    let ble: WhoopBLEManager
    let workout: WorkoutSessionManager

    override init() {
        let manager = WhoopBLEManager()
        let workoutManager = WorkoutSessionManager(store: manager.store, deviceId: manager.activeDeviceId)
        manager.isLiveWorkoutActiveProvider = { [weak workoutManager] in
            workoutManager?.isActive == true
        }
        self.ble = manager
        self.workout = workoutManager
        super.init()
    }

    func application(
        _ application: UIApplication,
        didFinishLaunchingWithOptions launchOptions: [UIApplication.LaunchOptionsKey: Any]? = nil
    ) -> Bool {
        ble.registerBackgroundTasksIfNeeded()
        return true
    }

    func application(
        _ application: UIApplication,
        handleEventsForBackgroundURLSession identifier: String,
        completionHandler: @escaping () -> Void
    ) {
        BackgroundSyncCoordinator.shared.handleBackgroundURLSessionEvents(
            identifier: identifier,
            completionHandler: completionHandler
        )
    }
}
