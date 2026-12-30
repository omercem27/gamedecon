// scan: read the on-screen text of a recording straight from the decoded frames.
//
// usage: scan <video> <out.jsonl> --prefix v1 [--fps 4] [--width 0] [--start S] [--end S]
//             [--lang en-US,tr-TR] [--fast] [--describe]
//
//   --fps            sampling instants per second (0 = one line per stored frame)
//   --width          read the frames scaled down to this width (0 = original size)
//   --start, --end   only the instants from S up to (not including) E, in seconds
//   --describe       print the header line this run would write and stop (used to plan slices)
//
// What it writes (one JSON object per line, appended to out.jsonl):
//   a header   {"scan": {...}}           the video and every setting that shapes the result
//   one line   {"f": "v1_00012500.jpg", "t": [[text, x, y, w, h, confidence], ...]}
//              per sampling instant; "c": ["frame"] marks a copy of the line before, "err" says
//              what failed (the line is written all the same)
//   a last line {"done": {...}}          its presence means the scan is complete
//
// How it works:
//   * One serial loop: decode a frame, recognise it, write its line. Vision reads text on one
//     serial queue per process, so threads would add nothing; `gamedecon/tools.py` runs several
//     scan processes on time slices instead.
//   * Sampling instants lie on a fixed grid (0, 250, 500 ms, ... at 4 per second). The line for an
//     instant shows the stored frame that is on screen at that instant. Screen recordings store no
//     new frame while the screen is static, so the same stored frame can cover many instants; the
//     later ones are copies. Because the grid never moves, a slice (--start/--end) or a resumed
//     scan writes exactly the names an uninterrupted scan writes.
//   * Resume: run the same command again. A finished file is left alone, a torn last line is cut
//     off, and the scan continues with the next instant. Different settings stop with exit code 2.
import Foundation
import AVFoundation
import Vision

// MARK: - Options

/// Frame names count whole milliseconds, so more than one sampling instant per millisecond would
/// give two lines the same name.
let maximumFramesPerSecond = 1000.0

struct ScanOptions {
  let videoPath: String
  let outputPath: String
  let prefix: String
  let framesPerSecond: Double
  let width: Int
  let startMilliseconds: Int
  /// nil = to the end of the video.
  let endMilliseconds: Int?
  let recognition: RecognitionSettings
  let describeOnly: Bool
}

let scanSpec = CommandLineSpec(
  usage: "scan <video> <out.jsonl> --prefix v1 [--fps 4] [--width 0] [--start S] [--end S] " +
         "[--lang en-US,tr-TR] [--fast] [--describe]",
  positionalCount: 2,
  valueOptions: ["prefix", "fps", "width", "start", "end", "lang"],
  flags: ["fast", "describe"])

/// Seconds from the command line as whole milliseconds (halves round up).
func milliseconds(fromSeconds seconds: Double) -> Int {
  return Int((seconds * 1000 + 0.5).rounded(.down))
}

func parseScanOptions(_ arguments: [String]) throws -> ScanOptions {
  let parsed = try parseCommandLine(arguments, spec: scanSpec)
  let startSeconds = try parsed.double("start", default: 0)
  let endSeconds = try parsed.double("end", default: -1)
  let languages = parsed.string("lang", default: "en-US").split(separator: ",").map(String.init)
  let options = ScanOptions(
    videoPath: parsed.positional[0],
    outputPath: parsed.positional[1],
    prefix: parsed.string("prefix", default: "v1"),
    framesPerSecond: try parsed.double("fps", default: 4),
    width: try parsed.integer("width", default: 0),
    startMilliseconds: milliseconds(fromSeconds: startSeconds),
    endMilliseconds: endSeconds > 0 ? milliseconds(fromSeconds: endSeconds) : nil,
    recognition: RecognitionSettings(languages: languages, fast: parsed.has("fast")),
    describeOnly: parsed.has("describe"))

  let prefixIsSafe = !options.prefix.isEmpty && options.prefix.allSatisfy { $0.isLetter || $0.isNumber || $0 == "-" || $0 == "_" }
  guard prefixIsSafe else { throw parsed.usageError("--prefix may only contain letters, digits, - and _") }
  guard (0...maximumFramesPerSecond).contains(options.framesPerSecond) else {
    throw parsed.usageError("--fps must be between 0 and \(Int(maximumFramesPerSecond))")
  }
  guard options.width >= 0 else { throw parsed.usageError("--width cannot be negative") }
  guard startSeconds >= 0 else { throw parsed.usageError("--start cannot be negative") }
  if let end = options.endMilliseconds, end <= options.startMilliseconds {
    throw parsed.usageError("--end must be later than --start")
  }
  guard !languages.isEmpty else { throw parsed.usageError("--lang needs at least one language, for example en-US") }
  let known = try knownLanguages(fast: options.recognition.fast)
  if let unknown = languages.first(where: { !known.contains($0) }) {
    throw parsed.usageError("this macOS cannot read the language \"\(unknown)\". It knows: \(known.joined(separator: " "))")
  }
  return options
}

// MARK: - The size of the frames

/// The size frames are decoded at, and the size and orientation they are shown at.
struct FrameGeometry {
  /// The stored picture as the decoder delivers it.
  let decodedWidth: Int
  let decodedHeight: Int
  let rotation: Rotation
  /// The picture as the player saw it; all boxes and text positions refer to this.
  let width: Int
  let height: Int

  init(source: VideoSource, requestedWidth: Int) {
    let decoded = decodedSize(of: source, forDisplayWidth: requestedWidth)
    let shown = source.rotation.displaySize(storedWidth: decoded.width, storedHeight: decoded.height)
    decodedWidth = decoded.width
    decodedHeight = decoded.height
    rotation = source.rotation
    width = shown.width
    height = shown.height
  }
}

// MARK: - The header line

/// The first line of a scan: the video and every setting that shapes the result. A resume compares
/// it with the header already in the file, so two runs with different settings are never mixed.
func scanHeader(options: ScanOptions, source: VideoSource, geometry: FrameGeometry,
                endMilliseconds: Int) -> JSONValue {
  let absolutePath = URL(fileURLWithPath: options.videoPath).standardizedFileURL.path
  return .object([("scan", .object([
    ("version", .integer(2)),
    ("video", .string(options.prefix)),
    ("path", .string(absolutePath)),
    ("duration_ms", .integer(source.durationMilliseconds)),
    ("recorded", .string(ISO8601DateFormatter().string(from: source.recorded))),
    ("native_width", .integer(source.displayWidth)),
    ("native_height", .integer(source.displayHeight)),
    ("frame_width", .integer(geometry.width)),
    ("frame_height", .integer(geometry.height)),
    ("fps", .number(options.framesPerSecond, decimals: 3)),
    ("start_ms", .integer(options.startMilliseconds)),
    ("end_ms", .integer(endMilliseconds)),
    ("ocr", .string(options.recognition.fast ? "fast" : "accurate")),
    ("lang", .array(options.recognition.languages.map { .string($0) })),
  ]))])
}

// MARK: - Continuing an earlier run

/// What the output file already holds for this video.
struct PriorOutput {
  var hasHeader = false
  var isComplete = false
  var lineCount = 0
  /// The time in the name of the last line, or nil when no line was written yet.
  var lastMilliseconds: Int?
}

/// Header fields that describe the video file. When one of them differs, the file was replaced.
let videoIdentityFields: Set<String> = ["duration_ms", "native_width", "native_height"]
/// Header fields that may differ between two runs on the same video without changing any result.
let fieldsNotCompared: Set<String> = ["video", "path", "recorded"]

/// A header value as short JSON text, for messages.
func describeHeaderValue(_ value: Any?) -> String {
  guard let value = value else { return "missing" }
  guard let data = try? JSONSerialization.data(withJSONObject: value, options: [.fragmentsAllowed]) else {
    return "\(value)"
  }
  return String(decoding: data, as: UTF8.self)
}

/// Stops with exit code 2 when the header in the file was written with other settings or for
/// another video than this run would use.
func checkSameSettings(found: [String: Any], expectedHeader: JSONValue, path: String) throws {
  guard let parsed = (try? JSONSerialization.jsonObject(with: Data(expectedHeader.text.utf8))) as? [String: Any],
        let expected = parsed["scan"] as? [String: Any] else {
    throw ToolFailure(message: "internal error: the scan header is not valid JSON.", code: ExitCode.media)
  }
  for (field, wanted) in expected.sorted(by: { $0.key < $1.key }) where !fieldsNotCompared.contains(field) {
    let had = found[field]
    if let had = had as? NSObject, had.isEqual(wanted) { continue }
    let difference = "\(field) was \(describeHeaderValue(had)) and is now \(describeHeaderValue(wanted))"
    if videoIdentityFields.contains(field) {
      throw ToolFailure(message: "the video file changed since the scan in \(path) was started (\(difference)). " +
                        "Start again with a new output file.", code: ExitCode.settingsMismatch)
    }
    throw ToolFailure(message: "\(path) was started with other settings: \(difference). " +
                      "Use the earlier settings, or start again with a new output file.",
                      code: ExitCode.settingsMismatch)
  }
}

/// Reads what an earlier run left in the output file for this video (lines of other videos are
/// ignored). A torn last line is cut off the file on the way.
func readPriorOutput(path: String, prefix: String, expectedHeader: JSONValue) throws -> PriorOutput {
  var prior = PriorOutput()
  let lines = try readCompleteLines(path: path)
  for (index, line) in lines.enumerated() {
    let record = try parseJSONLine(line, number: index + 1, path: path)
    if let header = record["scan"] as? [String: Any] {
      guard header["video"] as? String == prefix else { continue }
      try checkSameSettings(found: header, expectedHeader: expectedHeader, path: path)
      prior.hasHeader = true
    } else if let done = record["done"] as? [String: Any] {
      if done["video"] as? String == prefix { prior.isComplete = true }
    } else if let name = record["f"] as? String,
              let milliseconds = frameMilliseconds(inFileName: name, prefix: prefix) {
      prior.lineCount += 1
      prior.lastMilliseconds = milliseconds
    }
  }
  return prior
}

// MARK: - Writing one line

/// What a line says when the frame for it could not be decoded.
let decodeFailureText = "could not decode frame"
/// What a line says when the video shows nothing yet at that instant.
let noPictureText = "no picture at this time (the video track starts later)"

/// Turns stored frames into lines: runs the text recognition, or copies the line before while the
/// same stored frame is still on screen.
final class LineWriter {
  private let options: ScanOptions
  private let rotation: Rotation
  private let output: JSONLineWriter
  /// The texts of the previous line and the stored frame they were read from (nil after a line that
  /// failed: the frame is then tried again).
  private var previous: (texts: [RecognizedText], frameSerial: Int)?

  init(options: ScanOptions, rotation: Rotation, output: JSONLineWriter) {
    self.options = options
    self.rotation = rotation
    self.output = output
  }

  /// Writes the line for the instant (or stored frame) at `milliseconds`, which shows `frame`.
  /// `frame` is nil when the video has no picture yet at that time.
  func writeLine(milliseconds: Int, frame: StoredFrame?) throws {
    var texts: [RecognizedText] = []
    var extra: [(String, JSONValue)] = []
    if let frame = frame, let pixels = frame.pixels {
      if let previous = previous, previous.frameSerial == frame.serial {
        texts = previous.texts
        extra = [("c", .array([.string("frame")]))]
      } else {
        let handler = VNImageRequestHandler(cvPixelBuffer: pixels, orientation: rotation.visionOrientation, options: [:])
        do {
          texts = try recognizeText(with: handler, settings: options.recognition)
          previous = (texts, frame.serial)
        } catch {
          extra = [("err", .string("text recognition failed: \(error.localizedDescription)"))]
          previous = nil
        }
      }
    } else {
      extra = [("err", .string(frame == nil ? noPictureText : decodeFailureText))]
      previous = nil
    }
    let name = frameName(prefix: options.prefix, milliseconds: milliseconds) + ".jpg"
    try output.write(.object([("f", .string(name)), ("t", .array(texts.map(jsonItem)))] + extra))
  }
}

/// Decimals kept for positions (a thousandth of the frame) and for confidences.
let positionDecimals = 3
let confidenceDecimals = 2

/// The text as an item of a line: text, x, y, width, height, confidence.
func jsonItem(_ text: RecognizedText) -> JSONValue {
  return .array([.string(text.string),
                 .number(text.x, decimals: positionDecimals), .number(text.y, decimals: positionDecimals),
                 .number(text.width, decimals: positionDecimals), .number(text.height, decimals: positionDecimals),
                 .number(text.confidence, decimals: confidenceDecimals)])
}

// MARK: - One run

/// Writes the lines of the sampling instants in a range, after the last one written, and returns
/// how many.
func scanOnGrid(options: ScanOptions, from startMilliseconds: Int, to endMilliseconds: Int, last: Int?,
                source: VideoSource, geometry: FrameGeometry, lines: LineWriter) throws -> Int {
  let grid = SamplingGrid(framesPerSecond: options.framesPerSecond)
  var firstIndex = grid.firstIndex(atOrAfter: startMilliseconds)
  let endIndex = grid.firstIndex(atOrAfter: endMilliseconds)
  if let last = last {
    guard let lastIndex = grid.index(ofInstantAt: last), lastIndex >= firstIndex, lastIndex < endIndex else {
      throw ToolFailure(message: "the last line in \(options.outputPath) (at \(last) ms) does not fit this video and " +
                        "these settings: the video file changed. Start again with a new output file.",
                        code: ExitCode.settingsMismatch)
    }
    firstIndex = lastIndex + 1
  }
  let instants = (firstIndex..<endIndex).map(grid.instant)
  try forEachFrame(onScreenAt: instants, source: source, decodedWidth: geometry.decodedWidth,
                   decodedHeight: geometry.decodedHeight, lines.writeLine)
  return instants.count
}

/// Writes one line per stored frame of a range, after the last one written (--fps 0), and returns
/// how many.
func scanEveryStoredFrame(from startMilliseconds: Int, to endMilliseconds: Int, last: Int?, source: VideoSource,
                          geometry: FrameGeometry, lines: LineWriter) throws -> Int {
  let firstMilliseconds = last.map { $0 + 1 } ?? startMilliseconds
  let frames = try makeFrameReader(source, from: prerollStart(before: firstMilliseconds, source: source),
                                   decodedWidth: geometry.decodedWidth, decodedHeight: geometry.decodedHeight)
  var count = 0
  try forEachStoredFrame(frames) { frame in
    let milliseconds = frameMilliseconds(frame.time)
    if milliseconds >= endMilliseconds { return false }
    if milliseconds >= firstMilliseconds {
      try lines.writeLine(milliseconds: milliseconds, frame: frame)
      count += 1
    }
    return true
  }
  return count
}

func runScan(_ options: ScanOptions, source: VideoSource) throws {
  let geometry = FrameGeometry(source: source, requestedWidth: options.width)
  let durationMilliseconds = source.durationMilliseconds
  let endMilliseconds = min(options.endMilliseconds ?? durationMilliseconds, durationMilliseconds)
  let startMilliseconds = min(options.startMilliseconds, endMilliseconds)
  let header = scanHeader(options: options, source: source, geometry: geometry, endMilliseconds: endMilliseconds)
  if options.describeOnly {
    print(header.text)
    return
  }

  let prior = try readPriorOutput(path: options.outputPath, prefix: options.prefix, expectedHeader: header)
  if prior.isComplete { return }
  let output = try JSONLineWriter(path: options.outputPath)
  defer { output.close() }
  if !prior.hasHeader { try output.write(header) }

  let lines = LineWriter(options: options, rotation: geometry.rotation, output: output)
  let written = options.framesPerSecond == 0
    ? try scanEveryStoredFrame(from: startMilliseconds, to: endMilliseconds, last: prior.lastMilliseconds,
                               source: source, geometry: geometry, lines: lines)
    : try scanOnGrid(options: options, from: startMilliseconds, to: endMilliseconds, last: prior.lastMilliseconds,
                     source: source, geometry: geometry, lines: lines)
  try output.write(.object([("done", .object([("video", .string(options.prefix)),
                                              ("lines", .integer(prior.lineCount + written))]))]))
}

// MARK: - Entry point

do {
  let options = try parseScanOptions(Array(CommandLine.arguments.dropFirst()))
  let source = try await loadVideoSource(path: options.videoPath)
  try runScan(options, source: source)
} catch {
  fail(with: error)
}
