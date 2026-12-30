// grab: write the exact frames that scan read, optionally cropped, as image files.
//
// usage: grab <video> <outdir> --times-file FILE [--prefix v1] [--box x1,y1,x2,y2]
//             [--width N] [--format jpg|png] [--suffix _board] [--nearest]
//
// Each line of the times file is a frame name's milliseconds: the frame on screen at that moment (the
// stored frame with the largest presentation time not later than ms + 0.5 ms), which is the frame
// scan read for the line of that name. Files are named <prefix>_<ms, 8 digits><suffix>.<format>.
//
// grab decodes with the same reader and pixel path as scan instead of AVAssetImageGenerator: the
// pixels are then those scan saw by construction, and a time past the end of the video is noticed
// (the generator silently returns the last frame for it). Frames are read in time order; a gap of
// more than `reopenGapMilliseconds` between two wanted times starts a fresh reader near the next
// one instead of decoding everything in between.
//
// Files that already exist are kept. Every file is written to a temporary name first and then
// renamed, so an interrupted run never leaves a half-written image. A time that names no frame
// (before the first frame or past the end) writes nothing, is reported on stderr, and makes the
// exit code 3 after all other times are done. With --nearest a time past the end gets the last frame.
import Foundation
import AVFoundation
import CoreGraphics

let grabSpec = CommandLineSpec(
  usage: "grab <video> <outdir> --times-file FILE [--prefix v1] [--box x1,y1,x2,y2] [--width N] " +
         "[--format jpg|png] [--suffix _board] [--nearest]",
  positionalCount: 2,
  valueOptions: ["prefix", "times-file", "box", "width", "format", "suffix"],
  flags: ["nearest"])

/// Two wanted times further apart than this are read with separate readers: decoding the frames
/// in between would cost more than starting a new reader (which has a one-second pre-roll).
let reopenGapMilliseconds = 5000

struct GrabOptions {
  let videoPath: String
  let outputDirectory: URL
  let prefix: String
  let times: [Int]
  let box: NormalizedBox?
  let width: Int
  let format: ImageFormat
  let suffix: String
  let nearest: Bool
}

func parseGrabOptions(_ arguments: [String]) throws -> GrabOptions {
  let parsed = try parseCommandLine(arguments, spec: grabSpec)
  guard let file = parsed.string("times-file") else { throw parsed.usageError("give the frames to write with --times-file") }
  guard let content = try? String(contentsOfFile: file, encoding: .utf8) else {
    throw parsed.usageError("cannot read the times file \(file)")
  }
  let times = Set(try content.split(whereSeparator: { $0.isNewline }).map { line -> Int in
    guard let milliseconds = Int(line) else { throw parsed.usageError("\"\(line)\" is not a time in milliseconds") }
    return milliseconds
  }).sorted()

  var box: NormalizedBox? = nil
  if let boxText = parsed.string("box") {
    guard let parsedBox = parseBox(boxText) else {
      throw parsed.usageError("--box needs four numbers from 0 to 1 as x1,y1,x2,y2 with x1 < x2 and y1 < y2")
    }
    box = parsedBox
  }
  guard let format = ImageFormat(rawValue: parsed.string("format", default: "jpg")) else {
    throw parsed.usageError("--format must be jpg or png")
  }
  let width = try parsed.integer("width", default: 0)
  guard width >= 0 else { throw parsed.usageError("--width cannot be negative") }
  return GrabOptions(videoPath: parsed.positional[0],
                     outputDirectory: URL(fileURLWithPath: parsed.positional[1], isDirectory: true),
                     prefix: parsed.string("prefix", default: "v1"), times: times, box: box, width: width, format: format,
                     suffix: parsed.string("suffix", default: ""), nearest: parsed.has("nearest"))
}

// MARK: - Writing one image

func outputURL(for milliseconds: Int, options: GrabOptions) -> URL {
  let name = frameName(prefix: options.prefix, milliseconds: milliseconds) + options.suffix + "." + options.format.rawValue
  return options.outputDirectory.appendingPathComponent(name)
}

/// The frame as an upright image, cropped to --box with the shared box-to-pixel rule.
func croppedImage(_ pixels: CVPixelBuffer, source: VideoSource, box: NormalizedBox?) throws -> CGImage {
  let image = try makeImage(from: pixels, rotation: source.rotation)
  guard let box = box else { return image }
  let rect = pixelRect(for: box, frameWidth: image.width, frameHeight: image.height)
  let cgRect = CGRect(x: rect.left, y: rect.top, width: rect.width, height: rect.height)
  guard rect.width > 0, rect.height > 0, let cropped = image.cropping(to: cgRect) else {
    throw ToolFailure(message: "the box \(box) is empty on a \(image.width)x\(image.height) frame.",
                      code: ExitCode.usage)
  }
  return cropped
}

func writeFrame(_ frame: StoredFrame, milliseconds: Int, source: VideoSource, options: GrabOptions) throws {
  guard let pixels = frame.pixels else {
    throw ToolFailure(message: "the frame at \(milliseconds) ms of \(source.path) could not be decoded.",
                      code: ExitCode.media)
  }
  let image = try croppedImage(pixels, source: source, box: options.box)
  let url = outputURL(for: milliseconds, options: options)
  try writeImageFile(image, to: url, format: options.format)
}

// MARK: - Finding the frames

/// Groups the wanted times so each group is read by one reader.
func readerGroups(_ times: [Int]) -> [[Int]] {
  var groups: [[Int]] = []
  for time in times {
    if let last = groups.last?.last, time - last <= reopenGapMilliseconds {
      groups[groups.count - 1].append(time)
    } else {
      groups.append([time])
    }
  }
  return groups
}

/// Writes the frames of one group. Returns the times for which the video has no frame.
func grabGroup(_ times: [Int], source: VideoSource, options: GrabOptions) throws -> [Int] {
  let size = decodedSize(of: source, forDisplayWidth: options.width)
  var missing: [Int] = []
  try forEachFrame(onScreenAt: times, source: source, decodedWidth: size.width,
                   decodedHeight: size.height) { milliseconds, frame in
    let pastTheEnd = milliseconds >= source.durationMilliseconds
    if let frame = frame, milliseconds >= 0, options.nearest || !pastTheEnd {
      try writeFrame(frame, milliseconds: milliseconds, source: source, options: options)
    } else {
      missing.append(milliseconds)
    }
  }
  return missing
}

func runGrab(_ options: GrabOptions, source: VideoSource) throws {
  try FileManager.default.createDirectory(at: options.outputDirectory, withIntermediateDirectories: true)
  let wanted = options.times.filter { !FileManager.default.fileExists(atPath: outputURL(for: $0, options: options).path) }
  var missing: [Int] = []
  for group in readerGroups(wanted) {
    missing += try autoreleasepool { try grabGroup(group, source: source, options: options) }
  }
  for milliseconds in missing {
    printError("no frame at \(milliseconds) ms in \(source.path) (the video is \(source.durationMilliseconds) ms long)")
  }
  if !missing.isEmpty { exit(ExitCode.media) }
}

// MARK: - Entry point

do {
  let options = try parseGrabOptions(Array(CommandLine.arguments.dropFirst()))
  let source = try await loadVideoSource(path: options.videoPath)
  try runGrab(options, source: source)
} catch {
  fail(with: error)
}
