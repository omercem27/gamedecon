// extract: pull frames out of a screen recording as JPEG files (the GameDecon 0.1.0 way).
//
// usage: extract <video> <outdir> [--fps 2] [--width 540] [--start 0] [--end -1]
//                [--quality 0.8] [--prefix v1] [--changes 0]
//
//   --fps      frames per second to keep (0 = every frame)
//   --width    output width in pixels; the hardware decoder does the scaling
//   --changes  scene-change mode: keep a frame only when it differs from the last kept frame by
//              more than this (0-255 mean brightness difference, try 6). Static screens (menus,
//              shops, pauses) collapse to a single frame.
//
// File names are <prefix>_<milliseconds>.jpg, so every frame knows its timestamp.
//
// This is the first half of the legacy two-step path (extract, then ocr). The pipeline now uses
// `scan`, which reads text straight from the decoded frames; extract stays as a standalone tool and
// as the "before" of the benchmark. It keeps its 0.1.0 behaviour, including its colours (frames go
// through Core Image to sRGB), with one fix: sideways recordings are no longer turned upside down.
import Foundation
import AVFoundation
import CoreImage

// MARK: - Options

struct ExtractOptions {
  let videoPath: String
  let outputDirectory: URL
  let framesPerSecond: Double
  let width: Int
  let startSeconds: Double
  let endSeconds: Double
  let quality: Double
  let prefix: String
  let changeThreshold: Double
}

let extractSpec = CommandLineSpec(
  usage: "extract <video> <outdir> [--fps 2] [--width 540] [--start 0] [--end -1] [--quality 0.8] " +
         "[--prefix v1] [--changes 0]",
  positionalCount: 2...2,
  valueOptions: ["fps", "width", "start", "end", "quality", "prefix", "changes"],
  flags: [])

func parseExtractOptions(_ arguments: [String]) throws -> ExtractOptions {
  let parsed = try parseCommandLine(arguments, spec: extractSpec)
  let options = ExtractOptions(
    videoPath: parsed.positional[0],
    outputDirectory: URL(fileURLWithPath: parsed.positional[1]),
    framesPerSecond: try parsed.double("fps", default: 2),
    width: try parsed.integer("width", default: 540),
    startSeconds: try parsed.double("start", default: 0),
    endSeconds: try parsed.double("end", default: -1),
    quality: try parsed.double("quality", default: 0.8),
    prefix: parsed.string("prefix", default: "v1"),
    changeThreshold: try parsed.double("changes", default: 0))
  guard options.framesPerSecond >= 0 else { throw parsed.usageError("--fps cannot be negative") }
  guard options.startSeconds >= 0 else { throw parsed.usageError("--start cannot be negative") }
  guard (0...1).contains(options.quality) else { throw parsed.usageError("--quality must be between 0 and 1") }
  return options
}

// MARK: - Writing JPEG files in the background

/// JPEG encoding is the slow part of extraction, so it runs on background threads while decoding
/// continues. The number of frames waiting to be written is bounded, which bounds memory.
final class BackgroundJPEGWriter: @unchecked Sendable {
  private let context = CIContext(options: [.cacheIntermediates: false])
  private let colorSpace: CGColorSpace
  private let encodingOptions: [CIImageRepresentationOption: Any]
  private let queue = DispatchQueue(label: "gamedecon.extract.write", qos: .userInitiated, attributes: .concurrent)
  private let waitingFrames = DispatchSemaphore(value: max(2, ProcessInfo.processInfo.activeProcessorCount))
  private let pending = DispatchGroup()
  private let lock = NSLock()
  private var failures: [String] = []

  init(quality: Double) throws {
    guard let sRGB = CGColorSpace(name: CGColorSpace.sRGB) else {
      throw ToolFailure(message: "the sRGB colour space is not available on this Mac.", code: ExitCode.media)
    }
    colorSpace = sRGB
    let qualityKey = CIImageRepresentationOption(rawValue: kCGImageDestinationLossyCompressionQuality as String)
    encodingOptions = [qualityKey: quality]
  }

  /// Queues one frame; waits while too many frames are already queued.
  func write(_ image: CIImage, to url: URL) {
    waitingFrames.wait()
    pending.enter()
    queue.async {
      autoreleasepool {
        do {
          try self.context.writeJPEGRepresentation(of: image, to: url, colorSpace: self.colorSpace,
                                                   options: self.encodingOptions)
        } catch {
          self.lock.lock()
          self.failures.append("\(url.lastPathComponent): \(error.localizedDescription)")
          self.lock.unlock()
        }
      }
      self.waitingFrames.signal()
      self.pending.leave()
    }
  }

  /// Waits for every queued frame and returns the frames that could not be written.
  func finish() -> [String] {
    pending.wait()
    return failures
  }
}

// MARK: - Extraction

/// Tolerance when comparing frame times with the sampling clock, far below one frame duration.
let samplingEpsilonSeconds = 1e-6
/// A progress line is printed every this many kept frames.
let progressEveryFrames = 500

/// Decodes the video and writes the sampled frames. Returns how many frames were kept and decoded.
func extractFrames(_ options: ExtractOptions, from source: VideoSource) throws -> (kept: Int, decoded: Int) {
  do {
    try FileManager.default.createDirectory(at: options.outputDirectory, withIntermediateDirectories: true)
  } catch {
    throw ToolFailure(message: "cannot create the folder \(options.outputDirectory.path): " +
                      error.localizedDescription, code: ExitCode.media)
  }
  let videoSeconds = source.duration.seconds
  let endSeconds = options.endSeconds > 0 ? min(options.endSeconds, videoSeconds) : videoSeconds
  let size = decodedSize(of: source, forDisplayWidth: options.width)
  let frames = try makeFrameReader(source,
                                   from: CMTime(seconds: options.startSeconds, preferredTimescale: 600),
                                   to: CMTime(seconds: endSeconds, preferredTimescale: 600),
                                   decodedWidth: size.width, decodedHeight: size.height)
  let writer = try BackgroundJPEGWriter(quality: options.quality)

  let step = options.framesPerSecond > 0 ? 1.0 / options.framesPerSecond : 0
  var nextSampleSeconds = options.startSeconds
  var lastKeptThumbnail: [UInt8]? = nil
  var kept = 0
  var decoded = 0
  let started = Date()

  while let sample = frames.output.copyNextSampleBuffer() {
    decoded += 1
    let seconds = CMSampleBufferGetPresentationTimeStamp(sample).seconds
    if step > 0 {
      // Keep the first frame at or after each sampling time.
      if seconds + samplingEpsilonSeconds < nextSampleSeconds { continue }
      while nextSampleSeconds <= seconds + samplingEpsilonSeconds { nextSampleSeconds += step }
    }
    guard let pixels = CMSampleBufferGetImageBuffer(sample) else { continue }
    if options.changeThreshold > 0 {
      let current = thumbnail(of: pixels)
      if let last = lastKeptThumbnail, meanAbsoluteDifference(current, last) < options.changeThreshold { continue }
      lastKeptThumbnail = current
    }
    let image = uprightImage(CIImage(cvPixelBuffer: pixels), preferredTransform: source.preferredTransform)
    let name = frameName(prefix: options.prefix, milliseconds: Int((seconds * 1000).rounded())) + ".jpg"
    writer.write(image, to: options.outputDirectory.appendingPathComponent(name))
    kept += 1
    if kept % progressEveryFrames == 0 {
      print("\(options.prefix): \(kept) frames kept, video at \(Int(seconds))s, " +
            "\(Int(Date().timeIntervalSince(started)))s elapsed")
      fflush(stdout)
    }
  }
  let failures = writer.finish()
  try frames.checkCompleted()
  if !failures.isEmpty {
    for failure in failures { printError("could not write \(failure)") }
    throw ToolFailure(message: "\(failures.count) of \(kept) frames could not be written to " +
                      "\(options.outputDirectory.path). Is the disk full?", code: ExitCode.media)
  }
  return (kept, decoded)
}

// MARK: - Entry point

do {
  let options = try parseExtractOptions(Array(CommandLine.arguments.dropFirst()))
  let source = try await loadVideoSource(path: options.videoPath)
  let started = Date()
  let result = try extractFrames(options, from: source)
  print("\(options.prefix): kept \(result.kept) of \(result.decoded) decoded frames in " +
        String(format: "%.1f", Date().timeIntervalSince(started)) + "s")
} catch {
  fail(with: error)
}
