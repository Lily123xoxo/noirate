import CoreAudio
import Foundation

/// Small helpers around Core Audio's property calls.
enum Property {
    static let system = AudioObjectID(kAudioObjectSystemObject)

    static func address(
        _ selector: AudioObjectPropertySelector,
        _ scope: AudioObjectPropertyScope = kAudioObjectPropertyScopeGlobal
    ) -> AudioObjectPropertyAddress {
        AudioObjectPropertyAddress(
            mSelector: selector, mScope: scope, mElement: kAudioObjectPropertyElementMain)
    }

    static func string(_ id: AudioObjectID, _ selector: AudioObjectPropertySelector) -> String? {
        var addr = address(selector)
        var value: CFString? = nil
        var size = UInt32(MemoryLayout<CFString?>.size)
        let status = withUnsafeMutablePointer(to: &value) {
            AudioObjectGetPropertyData(id, &addr, 0, nil, &size, $0)
        }
        return status == noErr ? (value as String?) : nil
    }

    static func strings(_ id: AudioObjectID, _ selector: AudioObjectPropertySelector) -> [String] {
        var addr = address(selector)
        var value: CFArray? = nil
        var size = UInt32(MemoryLayout<CFArray?>.size)
        let status = withUnsafeMutablePointer(to: &value) {
            AudioObjectGetPropertyData(id, &addr, 0, nil, &size, $0)
        }
        return status == noErr ? ((value as? [String]) ?? []) : []
    }

    static func uint32(_ id: AudioObjectID, _ selector: AudioObjectPropertySelector) -> UInt32? {
        var addr = address(selector)
        var value: UInt32 = 0
        var size = UInt32(MemoryLayout<UInt32>.size)
        return AudioObjectGetPropertyData(id, &addr, 0, nil, &size, &value) == noErr ? value : nil
    }

    static func float64(_ id: AudioObjectID, _ selector: AudioObjectPropertySelector) -> Double? {
        var addr = address(selector)
        var value: Float64 = 0
        var size = UInt32(MemoryLayout<Float64>.size)
        return AudioObjectGetPropertyData(id, &addr, 0, nil, &size, &value) == noErr ? value : nil
    }

    static func objectID(_ id: AudioObjectID, _ selector: AudioObjectPropertySelector) -> AudioObjectID? {
        var addr = address(selector)
        var value = AudioObjectID(kAudioObjectUnknown)
        var size = UInt32(MemoryLayout<AudioObjectID>.size)
        let status = AudioObjectGetPropertyData(id, &addr, 0, nil, &size, &value)
        return status == noErr && value != kAudioObjectUnknown ? value : nil
    }

    static func objectIDs(
        _ id: AudioObjectID, _ selector: AudioObjectPropertySelector,
        _ scope: AudioObjectPropertyScope = kAudioObjectPropertyScopeGlobal
    ) -> [AudioObjectID] {
        var addr = address(selector, scope)
        var size: UInt32 = 0
        guard AudioObjectGetPropertyDataSize(id, &addr, 0, nil, &size) == noErr, size > 0 else {
            return []
        }
        var ids = [AudioObjectID](repeating: 0, count: Int(size) / MemoryLayout<AudioObjectID>.size)
        guard AudioObjectGetPropertyData(id, &addr, 0, nil, &size, &ids) == noErr else { return [] }
        return ids
    }

    /// Channel count of each stream on one side of a device, in stream order.
    static func streamChannels(_ id: AudioObjectID, _ scope: AudioObjectPropertyScope) -> [Int] {
        var addr = address(kAudioDevicePropertyStreamConfiguration, scope)
        var size: UInt32 = 0
        guard AudioObjectGetPropertyDataSize(id, &addr, 0, nil, &size) == noErr, size > 0 else {
            return []
        }
        let raw = UnsafeMutableRawPointer.allocate(
            byteCount: Int(size), alignment: MemoryLayout<AudioBufferList>.alignment)
        defer { raw.deallocate() }
        guard AudioObjectGetPropertyData(id, &addr, 0, nil, &size, raw) == noErr else { return [] }
        let list = UnsafeMutableAudioBufferListPointer(raw.assumingMemoryBound(to: AudioBufferList.self))
        return list.map { Int($0.mNumberChannels) }
    }

    /// The format each stream on one side of a device hands to an IO callback.
    static func virtualFormats(_ id: AudioObjectID, _ scope: AudioObjectPropertyScope)
        -> [AudioStreamBasicDescription]
    {
        objectIDs(id, kAudioDevicePropertyStreams, scope).compactMap { stream in
            var addr = address(kAudioStreamPropertyVirtualFormat)
            var format = AudioStreamBasicDescription()
            var size = UInt32(MemoryLayout<AudioStreamBasicDescription>.size)
            let status = AudioObjectGetPropertyData(stream, &addr, 0, nil, &size, &format)
            return status == noErr ? format : nil
        }
    }
}

/// Core Audio errors are often four printable characters ('!obj'); show them that way.
public func statusText(_ status: OSStatus) -> String {
    let bytes = withUnsafeBytes(of: UInt32(bitPattern: status).bigEndian) { Array($0) }
    if bytes.allSatisfy({ $0 >= 32 && $0 < 127 }) {
        return "'\(String(decoding: bytes, as: UTF8.self))' (\(status))"
    }
    return "\(status)"
}

/// One audio device, as far as noirate-io cares.
public struct AudioDevice: Equatable, Sendable {
    public let id: AudioObjectID
    public let uid: String
    public let name: String
    /// Channel count of each input stream, in order.
    public let inputStreams: [Int]
    /// Channel count of each output stream, in order.
    public let outputStreams: [Int]
    public let transportType: UInt32
    public let nominalRate: Double

    public var isVirtual: Bool { transportType == kAudioDeviceTransportTypeVirtual }
    public var inputChannels: Int { inputStreams.reduce(0, +) }
    public var outputChannels: Int { outputStreams.reduce(0, +) }

    init?(id: AudioObjectID) {
        guard let uid = Property.string(id, kAudioDevicePropertyDeviceUID) else { return nil }
        self.id = id
        self.uid = uid
        name = Property.string(id, kAudioObjectPropertyName) ?? uid
        inputStreams = Property.streamChannels(id, kAudioObjectPropertyScopeInput)
        outputStreams = Property.streamChannels(id, kAudioObjectPropertyScopeOutput)
        transportType = Property.uint32(id, kAudioDevicePropertyTransportType) ?? 0
        nominalRate = Property.float64(id, kAudioDevicePropertyNominalSampleRate) ?? 0
    }
}

/// Finding devices. Nothing here changes any device or default.
public enum Devices {
    /// Every device that is not hidden.
    public static func all() -> [AudioDevice] {
        Property.objectIDs(Property.system, kAudioHardwarePropertyDevices)
            .filter { Property.uint32($0, kAudioDevicePropertyIsHidden) != 1 }
            .compactMap(AudioDevice.init(id:))
    }

    public static func device(uid: String) -> AudioDevice? {
        all().first { $0.uid == uid }
    }

    public static func defaultMicrophone() -> AudioDevice? {
        Property.objectID(Property.system, kAudioHardwarePropertyDefaultInputDevice)
            .flatMap(AudioDevice.init(id:))
    }

    public static func defaultOutput() -> AudioDevice? {
        Property.objectID(Property.system, kAudioHardwarePropertyDefaultOutputDevice)
            .flatMap(AudioDevice.init(id:))
    }

    public static func defaultSystemOutput() -> AudioDevice? {
        Property.objectID(Property.system, kAudioHardwarePropertyDefaultSystemOutputDevice)
            .flatMap(AudioDevice.init(id:))
    }

    /// The device whose sound actually reaches the room. A virtual default output
    /// (Background Music, for example) only forwards to a real device, so in that case
    /// use the built-in speakers.
    public static func speakers() -> AudioDevice? {
        guard let current = defaultOutput() else { return nil }
        if !current.isVirtual { return current }
        return all().first {
            $0.transportType == kAudioDeviceTransportTypeBuiltIn && $0.outputChannels > 0
        }
    }

    /// Devices sound could be played to: every device with outputs except the speakers.
    public static func playTargets(excluding speakers: AudioDevice?) -> [AudioDevice] {
        all().filter { $0.outputChannels > 0 && $0.uid != speakers?.uid }
    }
}
