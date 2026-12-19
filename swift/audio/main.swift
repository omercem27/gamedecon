// audio: loudness over time, useful for spotting win jingles, explosions or ad breaks.
//
// usage: audio <video> [--window 100] [--start 0] [--end -1] [--out FILE]
//
// Writes "seconds,rms" for every window of --window milliseconds, to FILE or to standard output.
// Samples are processed as they stream in, so memory use stays flat even for multi-hour
// recordings. A video without an audio track is not an error of the recording: the tool says
// "no audio track" and exits with code 4, so the caller can tell it from a real failure.
import Foundation
import AVFoundation

// MARK: - Options

struct AudioOptions {
  let videoPath: String
  let windowMilliseconds: Double
  let startSeconds: Double
  let endSeconds: Double
  let outputPath: String?
}

let audioSpec = CommandLineSpec(
  usage: "audio <video> [--window 100] [--start 0] [--end -1] [--out FILE]",
  positionalCount: 1...1,
  valueOptions: ["window", "start", "end", "out"],
  flags: [])

func parseAudioOptions(_ arguments: [String]) throws -> AudioOptions {
  let parsed = try parseCommandLine(arguments, spec: audioSpec)
  let options = AudioOptions(videoPath: parsed.positional[0],
                             windowMilliseconds: try parsed.double("window", default: 100),
                             startSeconds: try parsed.double("start", default: 0),
                             endSeconds: try parsed.double("end", default: -1),
                             outputPath: parsed.string("out"))
  guard options.windowMilliseconds > 0 else { throw parsed.usageError("--window must be larger than 0") }
  guard options.startSeconds >= 0 else { throw parsed.usageError("--start cannot be negative") }
  return options
}

// MARK: - Where the lines go

/// Collects CSV lines and writes them in large pieces, to a file (atomically) or to standard output.
final class CSVOutput {
  /// Text is handed on once this many characters have been collected.
  private static let flushThreshold = 65_536

  private let finalURL: URL?
  private let temporaryURL: URL?
  private let handle: FileHandle
  private var pending = ""

  init(path: String?) throws {
    guard let path = path else {
      finalURL = nil
      temporaryURL = nil
      handle = FileHandle.standardOutput
      return
    }
    let url = URL(fileURLWithPath: path)
    let temporary = url.appendingPathExtension("tmp")
    guard FileManager.default.createFile(atPath: temporary.path, contents: nil),
          let opened = FileHandle(forWritingAtPath: temporary.path) else {
      throw ToolFailure(message: "cannot create \(path). Check that the folder exists and is writable.",
                        code: ExitCode.media)
    }
    finalURL = url
    temporaryURL = temporary
    handle = opened
  }

  func add(_ line: String) throws {
    pending += line + "\n"
    if pending.count > CSVOutput.flushThreshold { try flush() }
  }

  /// Writes what is left and, for a file, moves it to its final name.
  func finish() throws {
    try flush()
    guard let finalURL = finalURL, let temporaryURL = temporaryURL else { return }
    try? handle.close()
    try moveIntoPlace(temporary: temporaryURL, final: finalURL)
  }

  private func flush() throws {
    do {
      try handle.write(contentsOf: Data(pending.utf8))
    } catch {
      throw ToolFailure(message: "cannot write the loudness values: \(error.localizedDescription)",
                        code: ExitCode.media)
    }
    pending = ""
  }
}

// MARK: - Loudness

/// The audio is decoded to mono at this rate, whatever the file uses.
let sampleRate = 44_100.0

/// Starts decoding the audio track to 32-bit float mono samples.
func makeAudioReader(asset: AVURLAsset, track: AVAssetTrack, options: AudioOptions,
                     videoSeconds: Double) throws -> (AVAssetReader, AVAssetReaderTrackOutput) {
  let endSeconds = options.endSeconds > 0 ? min(options.endSeconds, videoSeconds) : videoSeconds
  let reader: AVAssetReader
  do {
    reader = try AVAssetReader(asset: asset)
  } catch {
    throw ToolFailure(message: "cannot read \(options.videoPath): \(error.localizedDescription)", code: ExitCode.media)
  }
  let output = AVAssetReaderTrackOutput(track: track, outputSettings: [
    AVFormatIDKey: kAudioFormatLinearPCM, AVLinearPCMBitDepthKey: 32, AVLinearPCMIsFloatKey: true,
    AVLinearPCMIsNonInterleaved: false, AVNumberOfChannelsKey: 1, AVSampleRateKey: sampleRate,
  ])
  reader.add(output)
  reader.timeRange = CMTimeRange(start: CMTime(seconds: options.startSeconds, preferredTimescale: 44_100),
                                 end: CMTime(seconds: endSeconds, preferredTimescale: 44_100))
  guard reader.startReading() else {
    let reason = reader.error?.localizedDescription ?? "unknown error"
    throw ToolFailure(message: "cannot start reading the audio of \(options.videoPath): \(reason)", code: ExitCode.media)
  }
  return (reader, output)
}

/// The decoded samples of one buffer.
func samples(of buffer: CMSampleBuffer) -> [Float] {
  guard let block = CMSampleBufferGetDataBuffer(buffer) else { return [] }
  let byteCount = CMBlockBufferGetDataLength(block)
  var values = [Float](repeating: 0, count: byteCount / MemoryLayout<Float>.size)
  let status = values.withUnsafeMutableBytes { destination -> OSStatus in
    guard let address = destination.baseAddress else { return kCMBlockBufferNoErr }
    return CMBlockBufferCopyDataBytes(block, atOffset: 0, dataLength: destination.count, destination: address)
  }
  return status == kCMBlockBufferNoErr ? values : []
}

/// Writes one line per full window: the time the window starts and its loudness (root mean square).
/// The start time of a window is taken from the presentation time of the buffer that holds its
/// first sample, not from counting samples, so it stays right when the audio has gaps.
func writeLoudness(from output: AVAssetReaderTrackOutput, windowMilliseconds: Double, to csv: CSVOutput) throws {
  let samplesPerWindow = max(1, Int(sampleRate * windowMilliseconds / 1000))
  var sumOfSquares: Float = 0
  var samplesInWindow = 0
  var windowStartSeconds = 0.0
  try csv.add("seconds,rms")
  while let buffer = output.copyNextSampleBuffer() {
    let bufferSeconds = CMSampleBufferGetPresentationTimeStamp(buffer).seconds
    for (offset, value) in samples(of: buffer).enumerated() {
      if samplesInWindow == 0 {
        windowStartSeconds = bufferSeconds + Double(offset) / sampleRate
      }
      sumOfSquares += value * value
      samplesInWindow += 1
      if samplesInWindow == samplesPerWindow {
        let rms = (sumOfSquares / Float(samplesInWindow)).squareRoot()
        try csv.add(String(format: "%.3f,%.5f", windowStartSeconds, rms))
        sumOfSquares = 0
        samplesInWindow = 0
      }
    }
  }
}

// MARK: - Entry point

do {
  let options = try parseAudioOptions(Array(CommandLine.arguments.dropFirst()))
  let asset = try openAsset(path: options.videoPath)
  let audioTracks: [AVAssetTrack]
  let videoSeconds: Double
  do {
    audioTracks = try await asset.loadTracks(withMediaType: .audio)
    videoSeconds = try await asset.load(.duration).seconds
  } catch {
    throw ToolFailure(message: "cannot open \(options.videoPath) (\(error.localizedDescription)). " +
                      "The file may be damaged or not a video.", code: ExitCode.media)
  }
  guard let track = audioTracks.first else {
    throw ToolFailure(message: "no audio track in \(options.videoPath)", code: ExitCode.noAudio)
  }
  let (reader, output) = try makeAudioReader(asset: asset, track: track, options: options, videoSeconds: videoSeconds)
  let csv = try CSVOutput(path: options.outputPath)
  try writeLoudness(from: output, windowMilliseconds: options.windowMilliseconds, to: csv)
  if reader.status == .failed {
    let reason = reader.error?.localizedDescription ?? "unknown error"
    throw ToolFailure(message: "reading the audio of \(options.videoPath) stopped early: \(reason)", code: ExitCode.media)
  }
  try csv.finish()
} catch {
  fail(with: error)
}
