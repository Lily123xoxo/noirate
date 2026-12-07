// data/app.log: the child's output and the app's own lines, kept under 1 MB by dropping
// the oldest lines.

import Foundation

public enum LogTrim {
    /// The newest whole lines of `data` that fit in `keep` bytes, if `data` is over
    /// `limit`; nil if it is not, meaning leave it alone. Trimming to less than the limit
    /// means it is not trimmed again on the very next write.
    public static func trimmed(_ data: Data, limit: Int, keep: Int) -> Data? {
        guard data.count > limit else { return nil }
        let newline = UInt8(ascii: "\n")
        var start = data.endIndex - min(keep, data.count)
        // Start on a line: unless the byte before is a line end, skip the cut line.
        if start > data.startIndex && data[start - 1] != newline {
            guard let end = data[start...].firstIndex(of: newline) else { return Data() }
            start = end + 1
        }
        return Data(data[start...])
    }
}

/// Appends to a log file, trimming it when it grows past `limit`. Not thread-safe: call
/// it from one queue. Only this object writes the file, so trimming can replace it.
public final class LogFile {
    public static let defaultLimit = 1_000_000
    public static let defaultKeep = 750_000

    public let url: URL
    private let limit: Int
    private let keep: Int
    private var handle: FileHandle?
    private var size = 0

    public init(url: URL, limit: Int = LogFile.defaultLimit, keep: Int = LogFile.defaultKeep) {
        self.url = url
        self.limit = limit
        self.keep = min(keep, limit)
    }

    deinit { try? handle?.close() }

    /// Adds `data` to the end, then trims if the file is over the limit. Failures to
    /// write are ignored: the log must never stop the app.
    public func append(_ data: Data) {
        guard let handle = open() else { return }
        do {
            try handle.write(contentsOf: data)
            size += data.count
        } catch {
            return
        }
        if size > limit { trim() }
    }

    /// Adds one line of the app's own, with the time in front.
    public func appendLine(_ text: String, at date: Date = Date()) {
        let stamp = ISO8601DateFormatter.string(
            from: date, timeZone: .current,
            formatOptions: [.withFullDate, .withFullTime, .withSpaceBetweenDateAndTime])
        append(Data("\(stamp) Noirate: \(text)\n".utf8))
    }

    private func open() -> FileHandle? {
        if let handle { return handle }
        let manager = FileManager.default
        try? manager.createDirectory(
            at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
        if manager.fileExists(atPath: url.path) {
            trimFile()  // left over big by an earlier run
        } else {
            manager.createFile(atPath: url.path, contents: nil)
        }
        guard let opened = try? FileHandle(forWritingTo: url),
            let end = try? opened.seekToEnd()
        else { return nil }
        handle = opened
        size = Int(end)
        return opened
    }

    /// Closes the file and trims it; the next append opens the trimmed file again.
    private func trim() {
        try? handle?.close()
        handle = nil
        trimFile()
    }

    private func trimFile() {
        guard let data = try? Data(contentsOf: url),
            let kept = LogTrim.trimmed(data, limit: limit, keep: keep)
        else { return }
        try? kept.write(to: url, options: .atomic)
    }
}
