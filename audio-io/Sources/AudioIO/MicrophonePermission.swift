import AVFoundation
import Foundation

/// Reading the microphone through Core Audio does not raise the permission prompt by
/// itself: without permission it just delivers silence. So ask explicitly, through
/// AVFoundation, before opening the device.
public enum MicrophonePermission {
    /// Returns when access is allowed; asks first if it has never been asked.
    public static func ensure() throws {
        switch AVCaptureDevice.authorizationStatus(for: .audio) {
        case .authorized:
            return
        case .notDetermined:
            let answered = DispatchSemaphore(value: 0)
            nonisolated(unsafe) var allowed = false
            AVCaptureDevice.requestAccess(for: .audio) {
                allowed = $0
                answered.signal()
            }
            answered.wait()
            if !allowed {
                throw NoirateIOError(
                    "Microphone access was not allowed. Turn it on for the app running noirate-io "
                        + "in System Settings > Privacy & Security > Microphone, restart that app, "
                        + "and try again.")
            }
        default:
            throw NoirateIOError(
                "Microphone access is switched off for the app running noirate-io. Turn it on in "
                    + "System Settings > Privacy & Security > Microphone, restart that app, "
                    + "and try again.")
        }
    }
}
