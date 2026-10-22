import AVFoundation
import AudioToolbox
import Foundation

struct Hit: Decodable {
    let note: UInt8
    let velocity: UInt8
    let frame: Int
    let gate: Int
    let channel: UInt8
    let program: UInt8
    let bankMSB: UInt8

    enum CodingKeys: String, CodingKey { case note, velocity, frame, gate, channel, program, bankMSB }

    init(from decoder: Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        note = try values.decode(UInt8.self, forKey: .note)
        velocity = try values.decode(UInt8.self, forKey: .velocity)
        frame = try values.decode(Int.self, forKey: .frame)
        gate = try values.decode(Int.self, forKey: .gate)
        channel = try values.decodeIfPresent(UInt8.self, forKey: .channel) ?? 9
        program = try values.decodeIfPresent(UInt8.self, forKey: .program) ?? 0
        bankMSB = try values.decodeIfPresent(UInt8.self, forKey: .bankMSB) ?? 0x78
    }
}

struct Take: Decodable {
    let path: String
    let hits: [Hit]
}

struct Job: Decodable {
    let frames: Int
    let files: [Take]
}

let job = try JSONDecoder().decode(Job.self, from: FileHandle.standardInput.readDataToEndOfFile())
let bank = URL(fileURLWithPath: "/System/Library/Components/CoreAudio.component/Contents/Resources/gs_instruments.dls")
let format = AVAudioFormat(standardFormatWithSampleRate: 48000, channels: 2)!
for take in job.files {
    let engine = AVAudioEngine()
    var players: [UInt8: AVAudioUnitSampler] = [:]
    for hit in take.hits where players[hit.channel] == nil {
        let sampler = AVAudioUnitSampler()
        engine.attach(sampler)
        engine.connect(sampler, to: engine.mainMixerNode, format: format)
        try sampler.loadSoundBankInstrument(at: bank, program: hit.program, bankMSB: hit.bankMSB, bankLSB: 0)
        players[hit.channel] = sampler
    }
    if players.isEmpty {
        let sampler = AVAudioUnitSampler()
        engine.attach(sampler)
        engine.connect(sampler, to: engine.mainMixerNode, format: format)
        try sampler.loadSoundBankInstrument(at: bank, program: 0, bankMSB: UInt8(kAUSampler_DefaultPercussionBankMSB), bankLSB: 0)
        players[9] = sampler
    }
    try engine.enableManualRenderingMode(.offline, format: format, maximumFrameCount: 4096)
    try engine.start()
    guard let file = try? AVAudioFile(forWriting: URL(fileURLWithPath: take.path), settings: [
        AVFormatIDKey: kAudioFormatLinearPCM,
        AVSampleRateKey: 48000,
        AVNumberOfChannelsKey: 2,
        AVLinearPCMBitDepthKey: 32,
        AVLinearPCMIsFloatKey: true,
        AVLinearPCMIsNonInterleaved: false,
    ]) else { fputs("cannot write \(take.path)\n", stderr); exit(1) }
    var frame = 0
    let ons = take.hits
    while frame < job.frames {
        let count = min(4096, job.frames - frame)
        let end = frame + count
        for hit in ons where hit.frame >= frame && hit.frame < end {
            guard let sampler = players[hit.channel] else { continue }
            let on = UInt32(0x90 | hit.channel)
            MusicDeviceMIDIEvent(sampler.audioUnit, on, UInt32(hit.note), UInt32(hit.velocity), UInt32(hit.frame - frame))
            let offFrame = min(job.frames - 1, hit.frame + max(1, hit.gate))
            if offFrame < end {
                MusicDeviceMIDIEvent(sampler.audioUnit, on - 0x10, UInt32(hit.note), 0, UInt32(offFrame - frame))
            }
        }
        for hit in ons where hit.frame < frame {
            guard let sampler = players[hit.channel] else { continue }
            let offFrame = min(job.frames - 1, hit.frame + max(1, hit.gate))
            if offFrame >= frame && offFrame < end {
                MusicDeviceMIDIEvent(sampler.audioUnit, UInt32(0x80 | hit.channel), UInt32(hit.note), 0, UInt32(offFrame - frame))
            }
        }
        let block = AVAudioPCMBuffer(pcmFormat: engine.manualRenderingFormat, frameCapacity: AVAudioFrameCount(count))!
        try engine.renderOffline(AVAudioFrameCount(count), to: block)
        try file.write(from: block)
        frame = end
    }
    engine.stop()
}
