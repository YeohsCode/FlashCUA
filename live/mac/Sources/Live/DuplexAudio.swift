import AVFoundation
import Foundation

/// Ordered PCM and explicit cancellation use the same intent timestamp as Live actions.
struct SpeechSequence {
    private(set) var intent = 0.0
    private(set) var next: UInt32 = 0
    private(set) var pending = 0
    private(set) var failed = false

    mutating func reset(_ stamp: Double) {
        intent = stamp
        next = 0
        pending = 0
        failed = false
    }
    mutating func accept(_ stamp: Double, _ sequence: UInt32, samples: Int) -> Bool {
        guard stamp == intent, stamp > 0, !failed, sequence >= next else { return false }
        // No gaps or unbounded backlog. Stop this generation on overflow.
        guard sequence == next, samples > 0, samples <= 480, pending + samples <= 72_000 else {
            failed = true
            return false
        }
        next &+= 1
        pending += samples
        return true
    }
    mutating func resetPending() { pending = 0 }
    mutating func played(_ stamp: Double, _ samples: Int) {
        if stamp == intent { pending = max(0, pending - samples) }
    }
}

/// A first sound suspends execution immediately. The model determines what was said.
struct SpeechOnset {
    private var noise = 120.0
    private var loud = 0, quiet = 0
    private var talking = false
    mutating func push(_ pcm: Data) -> Bool {
        guard !pcm.isEmpty, pcm.count.isMultiple(of: 2) else { return false }
        let n = pcm.count / 2
        let rms = pcm.withUnsafeBytes { raw -> Double in
            var energy = 0.0
            for i in 0..<n {
                let sample = Double(raw.loadUnaligned(fromByteOffset: i*2, as: Int16.self))
                energy += sample * sample
            }
            return sqrt(energy / Double(n))
        }
        if rms > max(340, noise * 3.5) {
            loud += n
            quiet = 0
            if loud >= 800 && !talking { talking = true; return true }
        } else {
            loud = 0
            quiet += n
            if quiet >= 9_600 { talking = false }
            if !talking { noise = min(1400, noise * 0.96 + 0.04 * rms) }
        }
        return false
    }
}

/// One voice-processing graph uses the speaker signal as the microphone echo reference.
/// No input node is requested unless the user has explicitly enabled the microphone.
final class DuplexAudio {
    private let queue = DispatchQueue(label: "live.duplex.audio", qos: .userInteractive)
    private var engine: AVAudioEngine?
    private var player: AVAudioPlayerNode?
    private let format = AVAudioFormat(standardFormatWithSampleRate: 24000, channels: 1)!
    private var sequence = SpeechSequence()
    private var listening = false
    private var playID = 0
    var onFailure: (() -> Void)?
    // Numeric playback evidence only. An AVAudioEngine callback does not
    // establish that the user heard any output or that acoustic echo was absent.
    private let metrics = ProcessInfo.processInfo.environment["LIVE_AUDIO_METRICS"] == "1"
    private var rendered = 0
    private var peakPending = 0
    private var nonSilentPlayed = false
    private func measure(_ event: StaticString, _ ms: Double, _ samples: Int) {
        guard metrics else { return }
        print("audio event=\(event) ms=\(Int(ms.rounded())) samples=\(samples)")
        fflush(stdout)
    }

    func microphone(_ receive: @escaping (AVAudioPCMBuffer, Double) -> Void) throws {
        try queue.sync {
            releaseGraph()
            try start(receive)
        }
    }
    func stopMicrophone() {
        queue.sync { if listening { releaseGraph() } }
    }
    private func releaseGraph() {
        playID &+= 1
        sequence.resetPending()
        player?.stop()
        if listening { engine?.inputNode.removeTap(onBus: 0) }
        engine?.stop()
        player = nil
        engine = nil
        listening = false
    }
    private func start(_ receive: ((AVAudioPCMBuffer, Double) -> Void)?) throws {
        let graph = AVAudioEngine()
        if let receive {
            let input = graph.inputNode
            try input.setVoiceProcessingEnabled(true)
            let spec = input.outputFormat(forBus: 0)
            guard spec.sampleRate > 0, spec.channelCount > 0, spec.commonFormat == .pcmFormatFloat32,
                  !spec.isInterleaved,
                  let mono = AVAudioFormat(standardFormatWithSampleRate: spec.sampleRate, channels: 1)
            else { throw NSError(domain: "LiveAudio", code: 1) }
            input.installTap(onBus: 0, bufferSize: 1024, format: spec) { buffer, _ in
                guard buffer.frameLength > 0, let p = buffer.floatChannelData?[0],
                      let copy = AVAudioPCMBuffer(pcmFormat: mono, frameCapacity: buffer.frameLength)
                else { return }
                copy.frameLength = buffer.frameLength
                copy.floatChannelData![0].update(from: p, count: Int(buffer.frameLength))
                receive(copy, Clock.ms())
            }
        }
        let node = AVAudioPlayerNode()
        graph.attach(node)
        graph.connect(node, to: graph.mainMixerNode, format: format)
        graph.prepare()
        try graph.start()
        player = node
        engine = graph
        listening = receive != nil
    }

    func cancel(_ stamp: Double, close: Bool = false) {
        let requested = Clock.ms()
        queue.async {
            let pending = self.sequence.pending
            let previous = self.sequence.intent
            self.sequence.reset(stamp)
            self.playID &+= 1
            self.player?.stop()
            if previous > 0 {
                self.measure("cancel", Clock.ms()-requested, pending)
                self.measure("played", Clock.ms()-previous, self.rendered)
                self.measure("peak", Clock.ms()-previous, self.peakPending)
            }
            self.rendered = 0
            self.peakPending = 0
            self.nonSilentPlayed = false
            if close { self.releaseGraph() }
        }
    }

    func enqueue(_ data: Data) {
        guard data.count > 12, data.count <= 972, data.count.isMultiple(of: 2) else { return }
        let (stamp, seq) = data.withUnsafeBytes { raw in
            (raw.loadUnaligned(as: Double.self), raw.loadUnaligned(fromByteOffset: 8, as: UInt32.self))
        }
        let n = (data.count - 12) / 2
        queue.async {
            let failed = self.sequence.failed
            let first = self.sequence.pending == 0
            guard self.sequence.accept(stamp, seq, samples: n) else {
                if !failed && self.sequence.failed { self.player?.stop(); self.onFailure?() }
                return
            }
            do {
                if self.player == nil { try self.start(nil) }
                guard let player = self.player, let buffer = AVAudioPCMBuffer(
                    pcmFormat: self.format, frameCapacity: AVAudioFrameCount(n))
                else { throw NSError(domain: "LiveAudio", code: 2) }
                buffer.frameLength = AVAudioFrameCount(n)
                let channel = buffer.floatChannelData![0]
                data.withUnsafeBytes { raw in
                    for i in 0..<n {
                        channel[i] = Float(raw.loadUnaligned(fromByteOffset: 12+i*2, as: Int16.self)) / 32768
                    }
                }
                let audible = self.metrics && (0..<n).contains { abs(channel[$0]) > 0.003 }
                self.peakPending = max(self.peakPending, self.sequence.pending)
                if first {
                    self.measure("queued", Clock.ms()-stamp, n)
                    self.playID &+= 1
                    if player.isPlaying { player.stop() }
                }
                let playback = self.playID
                player.scheduleBuffer(buffer, completionCallbackType: .dataPlayedBack) { [weak self] _ in
                    guard let self else { return }
                    self.queue.async {
                        if self.playID == playback {
                            self.sequence.played(stamp, n)
                            self.rendered += n
                            if audible && !self.nonSilentPlayed {
                                self.nonSilentPlayed = true
                                self.measure("non_silent", Clock.ms()-stamp, self.rendered)
                            }
                            if self.sequence.pending == 0 {
                                self.measure("drained", Clock.ms()-stamp, self.rendered)
                            }
                        }
                    }
                }
                if first {
                    // The model generates bursts at 1 Hz. A short lead absorbs the
                    // observed synthesis jitter and is cancelled by the same intent gate.
                    self.queue.asyncAfter(deadline: .now() + .milliseconds(360)) { [weak self] in
                        guard let self, playback == self.playID, !self.sequence.failed,
                              self.sequence.pending > 0, let player = self.player,
                              self.engine?.isRunning == true else { return }
                        player.play()
                        self.measure("started", Clock.ms()-stamp, self.sequence.pending)
                    }
                }
            } catch {
                self.sequence.reset(0)
                self.releaseGraph()
                self.onFailure?()
            }
        }
    }
}
