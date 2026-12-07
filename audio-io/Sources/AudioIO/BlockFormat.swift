/// The block format shared with the Python side. Written down in DESIGN.md; change
/// both together.
public enum BlockFormat {
    public static let rate = 48_000
    /// Frames per block: 10 ms, the only size the canceller accepts.
    public static let frames = 480
    public static let micChannels = 1
    public static let referenceChannels = 2

    /// Bytes in one block sent to Python: float32, interleaved mic, left, right.
    public static var captureBytes: Int { frames * (micChannels + referenceChannels) * 4 }
    /// Bytes in one cleaned block received from Python: float32, mono.
    public static var playBytes: Int { frames * 4 }
}
