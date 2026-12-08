// heylisten-syscap: what this Mac is playing (the far side of a Teams / Zoom / Meet call),
// captured with a Core Audio process tap (macOS 14.2+) and written to stdout.
//
// Output: one header line "HLCAP <sample rate>\n", then mono little-endian float32 samples.
// Nothing is written to disk. It stops when stdout is closed (HeyListen quit), on SIGTERM or SIGINT.
//
//   heylisten-syscap            capture until stopped
//   heylisten-syscap --check    exit 0 if a tap can be made (macOS 14.2+), else print why and exit 1
//
// The first run makes macOS ask for "System Audio Recording" permission for the app that
// started it (HeyListen.app, or your terminal). Without it the tap delivers silence.

import AudioToolbox
import CoreAudio
import Darwin
import Foundation

setvbuf(stdout, nil, _IOFBF, 1 << 16)
signal(SIGPIPE, SIG_IGN)   // a closed pipe shows up as a failed write instead

func fail(_ msg: String, _ status: OSStatus = 0) -> Never {
    FileHandle.standardError.write("heylisten-syscap: \(msg)\(status != 0 ? " (OSStatus \(status))" : "")\n".data(using: .utf8)!)
    exit(1)
}

func getProperty<T>(_ obj: AudioObjectID, _ selector: AudioObjectPropertySelector, _ value: inout T) -> OSStatus {
    var addr = AudioObjectPropertyAddress(mSelector: selector, mScope: kAudioObjectPropertyScopeGlobal,
                                          mElement: kAudioObjectPropertyElementMain)
    var size = UInt32(MemoryLayout<T>.size)
    return withUnsafeMutablePointer(to: &value) { AudioObjectGetPropertyData(obj, &addr, 0, nil, &size, $0) }
}

func getString(_ obj: AudioObjectID, _ selector: AudioObjectPropertySelector) -> (String, OSStatus) {
    var addr = AudioObjectPropertyAddress(mSelector: selector, mScope: kAudioObjectPropertyScopeGlobal,
                                          mElement: kAudioObjectPropertyElementMain)
    var size = UInt32(MemoryLayout<Unmanaged<CFString>?>.size)
    var value: Unmanaged<CFString>?
    let status = AudioObjectGetPropertyData(obj, &addr, 0, nil, &size, &value)
    return ((value?.takeRetainedValue() as String?) ?? "", status)
}

guard #available(macOS 14.2, *) else {
    fail("needs macOS 14.2 or newer (use a virtual device such as BlackHole instead)")
}

let checkOnly = CommandLine.arguments.contains("--check")

// ---- the tap: every app's output, mixed to stereo, not muted --------------------------------
let tapDesc = CATapDescription(stereoGlobalTapButExcludeProcesses: [])
tapDesc.name = "HeyListen system audio"
tapDesc.isPrivate = true
tapDesc.muteBehavior = .unmuted
var tapID = AudioObjectID(kAudioObjectUnknown)
var status = AudioHardwareCreateProcessTap(tapDesc, &tapID)
guard status == noErr else { fail("could not create the audio tap", status) }

// ---- a private aggregate device around the default output, with the tap in it ---------------
var outputID = AudioObjectID(kAudioObjectUnknown)
var addr = AudioObjectPropertyAddress(mSelector: kAudioHardwarePropertyDefaultSystemOutputDevice,
                                      mScope: kAudioObjectPropertyScopeGlobal, mElement: kAudioObjectPropertyElementMain)
var size = UInt32(MemoryLayout<AudioObjectID>.size)
status = AudioObjectGetPropertyData(AudioObjectID(kAudioObjectSystemObject), &addr, 0, nil, &size, &outputID)
guard status == noErr else { fail("no default output device", status) }

let (outputUID, uidStatus) = getString(outputID, kAudioDevicePropertyDeviceUID)
status = uidStatus
guard status == noErr, !outputUID.isEmpty else { fail("could not read the output device", status) }

let aggregate: [String: Any] = [
    kAudioAggregateDeviceNameKey: "HeyListen tap",
    kAudioAggregateDeviceUIDKey: "com.heylisten.syscap.\(UUID().uuidString)",
    kAudioAggregateDeviceMainSubDeviceKey: outputUID,
    kAudioAggregateDeviceIsPrivateKey: true,
    kAudioAggregateDeviceIsStackedKey: false,
    kAudioAggregateDeviceTapAutoStartKey: true,
    kAudioAggregateDeviceSubDeviceListKey: [[kAudioSubDeviceUIDKey: outputUID]],
    kAudioAggregateDeviceTapListKey: [[kAudioSubTapDriftCompensationKey: true,
                                       kAudioSubTapUIDKey: tapDesc.uuid.uuidString]],
]
var aggID = AudioObjectID(kAudioObjectUnknown)
status = AudioHardwareCreateAggregateDevice(aggregate as CFDictionary, &aggID)
guard status == noErr else {
    AudioHardwareDestroyProcessTap(tapID)
    fail("could not create the capture device", status)
}

func cleanup() {
    AudioHardwareDestroyAggregateDevice(aggID)
    AudioHardwareDestroyProcessTap(tapID)
}

var format = AudioStreamBasicDescription()
status = getProperty(tapID, kAudioTapPropertyFormat, &format)
guard status == noErr, format.mFormatID == kAudioFormatLinearPCM,
      format.mFormatFlags & kAudioFormatFlagIsFloat != 0, format.mBitsPerChannel == 32 else {
    cleanup()
    fail("unexpected tap format", status)
}

if checkOnly {
    cleanup()
    print("ok: \(Int(format.mSampleRate)) Hz, \(format.mChannelsPerFrame) channel(s)")
    exit(0)
}

print("HLCAP \(Int(format.mSampleRate))")
fflush(stdout)

// ---- capture: mix to mono and write -------------------------------------------------------
let interleaved = format.mFormatFlags & kAudioFormatFlagIsNonInterleaved == 0
let queue = DispatchQueue(label: "heylisten.syscap", qos: .userInteractive)
var mono = [Float](repeating: 0, count: 8192)
var procID: AudioDeviceIOProcID?

status = AudioDeviceCreateIOProcIDWithBlock(&procID, aggID, queue) { _, inputData, _, _, _ in
    let buffers = UnsafeMutableAudioBufferListPointer(UnsafeMutablePointer(mutating: inputData))
    guard let first = buffers.first, first.mData != nil else { return }
    let frames: Int
    if interleaved {
        let ch = max(1, Int(first.mNumberChannels))
        frames = Int(first.mDataByteSize) / (4 * ch)
        if mono.count < frames { mono = [Float](repeating: 0, count: frames) }
        let src = first.mData!.assumingMemoryBound(to: Float.self)
        for i in 0..<frames {
            var sum: Float = 0
            for c in 0..<ch { sum += src[i * ch + c] }
            mono[i] = sum / Float(ch)
        }
    } else {
        frames = Int(first.mDataByteSize) / 4
        if mono.count < frames { mono = [Float](repeating: 0, count: frames) }
        for i in 0..<frames { mono[i] = 0 }
        var n: Float = 0
        for buf in buffers where buf.mData != nil {
            let src = buf.mData!.assumingMemoryBound(to: Float.self)
            for i in 0..<min(frames, Int(buf.mDataByteSize) / 4) { mono[i] += src[i] }
            n += 1
        }
        if n > 1 { for i in 0..<frames { mono[i] /= n } }
    }
    let written = mono.withUnsafeBufferPointer { fwrite($0.baseAddress, 4, frames, stdout) }
    if written < frames || fflush(stdout) != 0 {   // HeyListen went away
        cleanup()
        exit(0)
    }
}
guard status == noErr, let procID else { cleanup(); fail("could not start capturing", status) }

status = AudioDeviceStart(aggID, procID)
guard status == noErr else { cleanup(); fail("could not start capturing", status) }

// ---- stop cleanly ---------------------------------------------------------------------------
var sources: [DispatchSourceSignal] = []
for sig in [SIGTERM, SIGINT, SIGHUP] {
    signal(sig, SIG_IGN)
    let src = DispatchSource.makeSignalSource(signal: sig, queue: .main)
    src.setEventHandler {
        AudioDeviceStop(aggID, procID)
        AudioDeviceDestroyIOProcID(aggID, procID)
        cleanup()
        exit(0)
    }
    src.resume()
    sources.append(src)
}
// HeyListen closes stdin when it stops listening, too (covers a crash of the parent).
let stdinSource = DispatchSource.makeReadSource(fileDescriptor: STDIN_FILENO, queue: .main)
stdinSource.setEventHandler {
    var byte: UInt8 = 0
    if read(STDIN_FILENO, &byte, 1) <= 0 {
        AudioDeviceStop(aggID, procID)
        cleanup()
        exit(0)
    }
}
stdinSource.resume()

dispatchMain()
