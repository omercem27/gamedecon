// scan: read the on-screen text of a recording straight from the decoded frames.
//
// usage: scan <video> <out.jsonl> --prefix v1 [--fps 4] [--width 0] [--start S] [--end S]
//             [--lang en-US,tr-TR] [--fast] [--min-conf 0]
//             [--regions-file regions.json] [--skip-unchanged] [--audit-ms 2000]
//             [--changes 0] [--save-frames DIR] [--quality 0.8] [--describe]
//
//   --fps            sampling instants per second (0 = one line per stored frame)
//   --width          read the frames scaled down to this width (0 = original size)
//   --start, --end   only the instants from S up to (not including) E, in seconds
//   --min-conf       leave out texts below this confidence (0 keeps everything)
//   --regions-file   JSON list [{"name": "r1", "box": [x1, y1, x2, y2]}, ...]: read only these boxes
//   --skip-unchanged copy a region's previous texts while its pixels do not change
//   --audit-ms       with --skip-unchanged: read a copied region anyway at least this often
//   --changes        copy the whole previous line while a 32-pixel thumbnail of the frame differs
//                    by less than this from the last frame that was read (0 = off)
//   --save-frames    also write every line's frame as <name>.jpg into this folder
//   --describe       print the header line this run would write and stop (used to plan slices)
//
// What it writes (one JSON object per line, appended to out.jsonl):
//   a header   {"scan": {...}}           the video and every setting that shapes the result
//   one line   {"f": "v1_00012500.jpg", "t": [[text, x, y, w, h, confidence], ...]}
//              per sampling instant; "c" lists copied regions, "audit" regions whose audit read
//              disagreed with the copy, "err" says what failed (the line is written all the same)
//   a last line {"done": {...}}          counts; its presence means the scan is complete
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
  let regionsFile: String?
  let skipUnchanged: Bool
  let auditMilliseconds: Int
  let changeThreshold: Double
  let saveFramesDirectory: String?
  let jpegQuality: Double
  let describeOnly: Bool

  /// True when every stored frame gets its own line (--fps 0).
  var readsEveryStoredFrame: Bool { return framesPerSecond == 0 }
}

let scanSpec = CommandLineSpec(
  usage: "scan <video> <out.jsonl> --prefix v1 [--fps 4] [--width 0] [--start S] [--end S] " +
         "[--lang en-US,tr-TR] [--fast] [--min-conf 0] [--regions-file regions.json] [--skip-unchanged] " +
         "[--audit-ms 2000] [--changes 0] [--save-frames DIR] [--quality 0.8] [--describe]",
  positionalCount: 2...2,
  valueOptions: ["prefix", "fps", "width", "start", "end", "lang", "min-conf", "regions-file", "audit-ms",
                 "changes", "save-frames", "quality"],
  flags: ["fast", "skip-unchanged", "describe"])

/// Seconds from the command line as whole milliseconds (halves round up).
func milliseconds(fromSeconds seconds: Double) -> Int {
  return Int((seconds * 1000 + 0.5).rounded(.down))
}

func parseScanOptions(_ arguments: [String]) throws -> ScanOptions {
  let parsed = try parseCommandLine(arguments, spec: scanSpec)
  let startSeconds = try parsed.double("start", default: 0)
  let endSeconds = try parsed.double("end", default: -1)
  let languages = parsed.string("lang", default: "en-US").split(separator: ",").map(String.init)
  let recognition = RecognitionSettings(languages: languages, fast: parsed.has("fast"),
                                        minimumConfidence: try parsed.double("min-conf", default: 0))
  let options = ScanOptions(
    videoPath: parsed.positional[0],
    outputPath: parsed.positional[1],
    prefix: parsed.string("prefix", default: "v1"),
    framesPerSecond: try parsed.double("fps", default: 4),
    width: try parsed.integer("width", default: 0),
    startMilliseconds: milliseconds(fromSeconds: startSeconds),
    endMilliseconds: endSeconds > 0 ? milliseconds(fromSeconds: endSeconds) : nil,
    recognition: recognition,
    regionsFile: parsed.string("regions-file"),
    skipUnchanged: parsed.has("skip-unchanged"),
    auditMilliseconds: try parsed.integer("audit-ms", default: 2000),
    changeThreshold: try parsed.double("changes", default: 0),
    saveFramesDirectory: parsed.string("save-frames"),
    jpegQuality: try parsed.double("quality", default: 0.8),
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
  guard (0...1).contains(recognition.minimumConfidence) else { throw parsed.usageError("--min-conf must be between 0 and 1") }
  guard options.auditMilliseconds >= 0 else { throw parsed.usageError("--audit-ms cannot be negative") }
  guard options.changeThreshold >= 0 else { throw parsed.usageError("--changes cannot be negative") }
  guard (0...1).contains(options.jpegQuality) else { throw parsed.usageError("--quality must be between 0 and 1") }
  return options
}

// MARK: - What is read: frame size and regions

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

/// The name of the single region that stands for the whole frame when no regions file is given.
let wholeFrameRegionName = "frame"

/// One area of the frame that is read on its own.
struct ScanRegion {
  let name: String
  /// The box as given (fractions of the displayed frame).
  let box: NormalizedBox
  /// The box in whole pixels of the displayed frame (the shared box-to-pixel rule).
  let displayRect: PixelRect
  /// The same pixels in the stored picture, for brightness comparisons.
  let storedRect: PixelRect
  /// The pixel rectangle as fractions again: exactly what Vision is asked to read.
  let readBox: NormalizedBox

  init(name: String, box: NormalizedBox, geometry: FrameGeometry) {
    self.name = name
    self.box = box
    displayRect = pixelRect(for: box, frameWidth: geometry.width, frameHeight: geometry.height)
    storedRect = geometry.rotation.storedRect(forDisplayRect: displayRect, displayWidth: geometry.width,
                                              displayHeight: geometry.height)
    readBox = normalizedBox(for: displayRect, frameWidth: geometry.width, frameHeight: geometry.height)
  }
}

/// The regions to read: those of the regions file, or the whole frame as one region.
func loadRegions(file: String?, geometry: FrameGeometry) throws -> [ScanRegion] {
  guard let file = file else {
    return [ScanRegion(name: wholeFrameRegionName, box: .fullFrame, geometry: geometry)]
  }
  func problem(_ text: String) -> ToolFailure {
    return ToolFailure(message: "regions file \(file): \(text). Expected a list like " +
                       "[{\"name\": \"coins\", \"box\": [0.0, 0.0, 0.5, 0.08]}] with boxes from 0 to 1.",
                       code: ExitCode.usage)
  }
  guard let data = FileManager.default.contents(atPath: file) else { throw problem("the file cannot be read") }
  guard let entries = (try? JSONSerialization.jsonObject(with: data)) as? [[String: Any]] else {
    throw problem("it is not a JSON list of regions")
  }
  var regions: [ScanRegion] = []
  for (index, entry) in entries.enumerated() {
    guard let name = entry["name"] as? String, !name.isEmpty else { throw problem("region \(index + 1) has no name") }
    guard !regions.contains(where: { $0.name == name }) else { throw problem("the name \"\(name)\" is used twice") }
    let numbers = (entry["box"] as? [NSNumber] ?? []).map { $0.doubleValue }
    guard numbers.count == 4 else { throw problem("region \"\(name)\" needs a box of four numbers") }
    let box = NormalizedBox(x1: numbers[0], y1: numbers[1], x2: numbers[2], y2: numbers[3])
    guard box.isValid else { throw problem("the box of region \"\(name)\" is not inside the frame or is empty") }
    regions.append(ScanRegion(name: name, box: box, geometry: geometry))
  }
  guard !regions.isEmpty else { throw problem("it lists no regions") }
  return regions
}

// MARK: - The header line

/// Decimals kept for box coordinates in the header.
let boxDecimals = 4

/// The first line of a scan: the video and every setting that shapes the result. A resume compares
/// it with the header already in the file, so two runs with different settings are never mixed.
func scanHeader(options: ScanOptions, source: VideoSource, geometry: FrameGeometry, regions: [ScanRegion],
                endMilliseconds: Int) -> JSONValue {
  let regionsMode = options.regionsFile != nil
  let regionList: [JSONValue] = regionsMode ? regions.map { region in
    let box = [region.box.x1, region.box.y1, region.box.x2, region.box.y2]
    return .object([("name", .string(region.name)),
                    ("box", .array(box.map { .number($0, decimals: boxDecimals) }))])
  } : []
  let absolutePath = URL(fileURLWithPath: options.videoPath).standardizedFileURL.path
  let fields: [(String, JSONValue)] = [
    ("version", .integer(2)),
    ("video", .string(options.prefix)),
    ("path", .string(absolutePath)),
    ("duration_ms", .integer(source.durationMilliseconds)),
    ("recorded", .string(ISO8601DateFormatter().string(from: source.recorded))),
    ("recorded_source", .string(source.recordedSource)),
    ("native_width", .integer(source.displayWidth)),
    ("native_height", .integer(source.displayHeight)),
    ("native_fps", .float(source.nominalFramesPerSecond, decimals: 3)),
    ("frame_width", .integer(geometry.width)),
    ("frame_height", .integer(geometry.height)),
    ("fps", .number(options.framesPerSecond, decimals: 3)),
    ("start_ms", .integer(options.startMilliseconds)),
    ("end_ms", .integer(endMilliseconds)),
    ("ocr", .string(options.recognition.fast ? "fast" : "accurate")),
    ("lang", .array(options.recognition.languages.map { .string($0) })),
    ("min_conf", .number(options.recognition.minimumConfidence, decimals: 3)),
    ("mode", .string(regionsMode ? "regions" : "full")),
    ("regions", .array(regionList)),
    ("skip_unchanged", .bool(options.skipUnchanged)),
    // Audits only exist while regions are being copied.
    ("audit_ms", .integer(options.skipUnchanged ? options.auditMilliseconds : 0)),
    ("changes", .number(options.changeThreshold, decimals: 3)),
  ]
  return .object([("scan", .object(fields))])
}

// MARK: - Counting lines

/// What a line says when the frame for it could not be decoded.
let decodeFailureText = "could not decode frame"
/// What a line says when the video shows nothing yet at that instant.
let noPictureText = "no picture at this time (the video track starts later)"

/// The counts of the `done` line. They are derived from what each line contains, so the lines
/// already in the file (on a resume) and the lines written now are counted the same way.
struct LineTally {
  var lines = 0
  /// Lines for which at least one region was read.
  var read = 0
  /// Lines that are entirely copies.
  var copied = 0
  var errors = 0
  /// Text recognition calls.
  var recognitions = 0

  mutating func add(regionCount: Int, copiedRegions: Int, error: String?) {
    lines += 1
    if error != nil { errors += 1 }
    if copiedRegions >= regionCount { copied += 1 } else { read += 1 }
    let framePresent = error != decodeFailureText && error != noPictureText
    if framePresent { recognitions += max(0, regionCount - copiedRegions) }
  }
}

// MARK: - Continuing an earlier run

/// What the output file already holds for this video.
struct PriorOutput {
  var hasHeader = false
  var isComplete = false
  var tally = LineTally()
  /// The time in the name of the last line, or nil when no line was written yet.
  var lastMilliseconds: Int?
}

/// Header fields that describe the video file. When one of them differs, the file was replaced.
let videoIdentityFields: Set<String> = ["duration_ms", "native_width", "native_height", "native_fps"]
/// Header fields that may differ between two runs on the same video without changing any result.
let fieldsNotCompared: Set<String> = ["video", "path", "recorded", "recorded_source"]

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
func readPriorOutput(path: String, prefix: String, expectedHeader: JSONValue, regionCount: Int) throws -> PriorOutput {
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
      let copiedRegions = (record["c"] as? [Any])?.count ?? 0
      prior.tally.add(regionCount: regionCount, copiedRegions: copiedRegions, error: record["err"] as? String)
      prior.lastMilliseconds = milliseconds
    }
  }
  if prior.lastMilliseconds != nil && !prior.hasHeader {
    throw ToolFailure(message: "\(path) already holds lines for \(prefix) without a header, so their settings " +
                      "are unknown (the file was made by an older GameDecon). Use a new output file.",
                      code: ExitCode.settingsMismatch)
  }
  return prior
}

func videoChangedFailure(path: String, lastMilliseconds: Int) -> ToolFailure {
  return ToolFailure(message: "the last line in \(path) (at \(lastMilliseconds) ms) does not fit this video and " +
                     "these settings: the video file changed. Start again with a new output file.",
                     code: ExitCode.settingsMismatch)
}

// MARK: - Stored frames

/// Counts the stored frames whose time (rounded to milliseconds) lies in a range, and finds the
/// longest time one of them stayed on screen. Frames must be shown to it in order, including the
/// first frame after the range, which ends the stay of the last frame inside it.
struct StoredFrameCounter {
  let startMilliseconds: Int
  let endMilliseconds: Int
  private(set) var count = 0
  private(set) var longestHoldMilliseconds = 0
  /// Time of the last counted frame.
  private(set) var lastCountedMilliseconds: Int?
  /// Start of a counted frame whose end is not known yet.
  private var openFrameSeconds: Double?

  init(startMilliseconds: Int, endMilliseconds: Int) {
    self.startMilliseconds = startMilliseconds
    self.endMilliseconds = endMilliseconds
  }

  mutating func see(_ time: CMTime) {
    closeOpenFrame(at: time.seconds)
    let milliseconds = frameMilliseconds(time)
    if milliseconds >= startMilliseconds && milliseconds < endMilliseconds {
      count += 1
      lastCountedMilliseconds = milliseconds
      openFrameSeconds = time.seconds
    }
  }

  /// Call when the video ended: the last frame stayed on screen until then.
  mutating func finish(videoEndSeconds: Double) {
    closeOpenFrame(at: videoEndSeconds)
  }

  /// Adds the counts of another range of the same video.
  mutating func merge(_ other: StoredFrameCounter) {
    count += other.count
    longestHoldMilliseconds = max(longestHoldMilliseconds, other.longestHoldMilliseconds)
  }

  private mutating func closeOpenFrame(at seconds: Double) {
    guard let start = openFrameSeconds else { return }
    longestHoldMilliseconds = max(longestHoldMilliseconds, Int(((seconds - start) * 1000).rounded()))
    openFrameSeconds = nil
  }
}

/// Width frames are decoded at when they are only counted, not looked at.
let countingDecodeWidth = 64

/// Counts the stored frames of a range without reading them. A resumed scan uses it for the part
/// an earlier run already wrote, so the `done` line describes the whole range.
func countStoredFrames(source: VideoSource, startMilliseconds: Int, endMilliseconds: Int) throws -> StoredFrameCounter {
  var counter = StoredFrameCounter(startMilliseconds: startMilliseconds, endMilliseconds: endMilliseconds)
  let small = decodedSize(of: source, forDisplayWidth: countingDecodeWidth)
  let frames = try makeFrameReader(source, from: prerollStart(before: startMilliseconds, source: source),
                                   to: .positiveInfinity, decodedWidth: small.width, decodedHeight: small.height)
  var reachedEnd = false
  while !reachedEnd {
    let more: Bool = autoreleasepool {
      guard let sample = frames.output.copyNextSampleBuffer() else { return false }
      let time = CMSampleBufferGetPresentationTimeStamp(sample)
      guard time.isNumeric else { return true }
      counter.see(time)
      reachedEnd = frameMilliseconds(time) >= endMilliseconds
      return true
    }
    if !more { break }
  }
  try frames.checkCompleted()
  if !reachedEnd { counter.finish(videoEndSeconds: source.duration.seconds) }
  return counter
}

// MARK: - Writing one line

/// A text counts as clipped when it comes this close to an edge of its region (as a share of the
/// frame width) and that edge is not also an edge of the frame: the region may have cut it off.
let clippedToleranceShareOfWidth = 0.01

/// Seconds between two progress lines on standard output.
let progressIntervalSeconds = 10.0

/// The texts and flags of one line.
struct LineContent {
  /// Texts per region, in the order of the regions.
  var texts: [[RecognizedText]]
  /// Indexes of the regions whose texts were copied from the previous line.
  var copiedRegions: [Int] = []
  /// Indexes of the regions whose audit read disagreed with the copy.
  var auditMismatches: [Int] = []
  var error: String?
}

/// Turns stored frames into lines: decides per region whether to read or copy, runs the text
/// recognition, writes the line and keeps what the next line may copy.
final class LineWriter {
  private let options: ScanOptions
  private let geometry: FrameGeometry
  private let regions: [ScanRegion]
  private let output: JSONLineWriter
  private let regionsMode: Bool
  private let saveFramesDirectory: URL?
  private let totalLines: Int?

  private var skipStates: [RegionSkipState]
  /// The previous line of this run and the stored frame it was made from.
  private var previous: (content: LineContent, frameSerial: Int?)?
  /// Thumbnail of the last frame that was really read (for --changes).
  private var changeReference: [UInt8]?
  private var lastProgress = Date()

  private(set) var tally: LineTally

  /// `tally` starts from the lines an earlier run wrote; `totalLines` (when known) is for progress.
  init(options: ScanOptions, geometry: FrameGeometry, regions: [ScanRegion], output: JSONLineWriter,
       tally: LineTally, totalLines: Int?) throws {
    self.options = options
    self.geometry = geometry
    self.regions = regions
    self.output = output
    self.tally = tally
    self.totalLines = totalLines
    regionsMode = options.regionsFile != nil
    skipStates = [RegionSkipState](repeating: RegionSkipState(), count: regions.count)
    if let directory = options.saveFramesDirectory {
      let url = URL(fileURLWithPath: directory)
      do {
        try FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
      } catch {
        throw ToolFailure(message: "cannot create the folder \(directory): \(error.localizedDescription)",
                          code: ExitCode.media)
      }
      saveFramesDirectory = url
    } else {
      saveFramesDirectory = nil
    }
  }

  /// Writes the line for the instant (or stored frame) at `milliseconds`, which shows `frame`.
  /// `frame` is nil when the video has no picture yet at that time.
  func writeLine(milliseconds: Int, frame: StoredFrame?) throws {
    let name = frameName(prefix: options.prefix, milliseconds: milliseconds) + ".jpg"
    let content: LineContent
    if let frame = frame, let pixels = frame.pixels {
      try saveFrame(pixels, name: name)
      content = lineContent(for: frame, pixels: pixels, milliseconds: milliseconds)
    } else {
      // Nothing to look at: whatever is read next starts from scratch.
      skipStates = [RegionSkipState](repeating: RegionSkipState(), count: regions.count)
      changeReference = nil
      content = LineContent(texts: [[RecognizedText]](repeating: [], count: regions.count),
                            error: frame == nil ? noPictureText : decodeFailureText)
    }
    try output.write(json(for: content, name: name))
    tally.add(regionCount: regions.count, copiedRegions: content.copiedRegions.count, error: content.error)
    previous = (content, frame?.serial)
    printProgressIfDue()
  }

  // MARK: Read or copy

  private func lineContent(for frame: StoredFrame, pixels: CVPixelBuffer, milliseconds: Int) -> LineContent {
    // A line that failed is never copied: the frame is tried again.
    if let previous = previous, previous.content.error == nil {
      // The same stored frame is still on screen: identical pixels, identical texts.
      if previous.frameSerial == frame.serial {
        return wholeLineCopy(of: previous.content)
      }
      if options.changeThreshold > 0, let reference = changeReference,
         meanAbsoluteDifference(thumbnail(of: pixels), reference) < options.changeThreshold {
        return wholeLineCopy(of: previous.content)
      }
    }
    if options.changeThreshold > 0 { changeReference = thumbnail(of: pixels) }
    return readRegions(of: pixels, milliseconds: milliseconds)
  }

  private func wholeLineCopy(of previous: LineContent) -> LineContent {
    return LineContent(texts: previous.texts, copiedRegions: Array(regions.indices))
  }

  /// Goes through the regions of a new stored frame; each one is read or, with --skip-unchanged
  /// and unchanged pixels, copied.
  private func readRegions(of pixels: CVPixelBuffer, milliseconds: Int) -> LineContent {
    let handler = VNImageRequestHandler(cvPixelBuffer: pixels, orientation: geometry.rotation.visionOrientation,
                                        options: [:])
    var content = LineContent(texts: [])
    var problems: [String] = []
    for (index, region) in regions.enumerated() {
      var decision = RegionDecision.readFirst
      var plane: LumaPlane?
      if options.skipUnchanged {
        let current = lumaPlane(of: pixels, rect: region.storedRect)
        decision = skipStates[index].decide(plane: current, milliseconds: milliseconds,
                                            auditMilliseconds: options.auditMilliseconds)
        plane = current
      }
      if decision == .copy, let previous = previous {
        content.texts.append(previous.content.texts[index])
        content.copiedRegions.append(index)
        continue
      }
      do {
        let texts = try recognizeText(with: handler, in: region.readBox, settings: options.recognition)
        content.texts.append(texts)
        if let plane = plane {
          let mismatch = skipStates[index].recordRead(decision, plane: plane, strings: texts.map { $0.string },
                                                      milliseconds: milliseconds)
          if mismatch { content.auditMismatches.append(index) }
        }
      } catch {
        content.texts.append([])
        skipStates[index].reset()
        let place = regionsMode ? " in region \(region.name)" : ""
        problems.append("text recognition failed\(place): \(error.localizedDescription)")
      }
    }
    if !problems.isEmpty { content.error = problems.joined(separator: "; ") }
    return content
  }

  // MARK: The line as JSON

  private func json(for content: LineContent, name: String) -> JSONValue {
    var items: [JSONValue] = []
    for (index, texts) in content.texts.enumerated() {
      for text in texts {
        var members = jsonMembers(of: text)
        if regionsMode {
          members.append(.string(regions[index].name))
          if isClipped(text, by: regions[index]) { members.append(.integer(1)) }
        }
        items.append(.array(members))
      }
    }
    var line: [(String, JSONValue)] = [("f", .string(name)), ("t", .array(items))]
    if !content.copiedRegions.isEmpty {
      line.append(("c", .array(content.copiedRegions.map { .string(regions[$0].name) })))
    }
    if !content.auditMismatches.isEmpty {
      line.append(("audit", .array(content.auditMismatches.map { .string(regions[$0].name) })))
    }
    if let error = content.error {
      line.append(("err", .string(error)))
    }
    return .object(line)
  }

  /// True when the text touches an edge of its region that lies inside the frame.
  private func isClipped(_ text: RecognizedText, by region: ScanRegion) -> Bool {
    let tolerance = clippedToleranceShareOfWidth * Double(geometry.width)
    let rect = region.displayRect
    let left = text.x * Double(geometry.width)
    let right = (text.x + text.width) * Double(geometry.width)
    let top = text.y * Double(geometry.height)
    let bottom = (text.y + text.height) * Double(geometry.height)
    let nearLeft = rect.left > 0 && left - Double(rect.left) <= tolerance
    let nearRight = rect.right < geometry.width && Double(rect.right) - right <= tolerance
    let nearTop = rect.top > 0 && top - Double(rect.top) <= tolerance
    let nearBottom = rect.bottom < geometry.height && Double(rect.bottom) - bottom <= tolerance
    return nearLeft || nearRight || nearTop || nearBottom
  }

  // MARK: Extras

  /// With --save-frames: writes the frame of a line before the line itself, so every line in the
  /// file has its picture. A picture that is already there (from an earlier run) is kept.
  private func saveFrame(_ pixels: CVPixelBuffer, name: String) throws {
    guard let directory = saveFramesDirectory else { return }
    let url = directory.appendingPathComponent(name)
    if FileManager.default.fileExists(atPath: url.path) { return }
    let image = try makeImage(from: pixels, rotation: geometry.rotation)
    try writeImageFile(image, to: url, format: .jpeg, quality: options.jpegQuality)
  }

  private func printProgressIfDue() {
    guard Date().timeIntervalSince(lastProgress) >= progressIntervalSeconds else { return }
    lastProgress = Date()
    if let total = totalLines, total > 0 {
      print("\(options.prefix): \(tally.lines) of \(total) lines (\(tally.lines * 100 / total)%)")
    } else {
      print("\(options.prefix): \(tally.lines) lines")
    }
    fflush(stdout)
  }
}

// MARK: - The decoding loops

/// What is left to do in this run.
struct ScanPlan {
  /// Frames are counted from here (earlier ones were counted for the part already written).
  let countFromMilliseconds: Int
  let endMilliseconds: Int
}

/// Writes one line per sampling instant from `firstIndex` up to (not including) `endIndex`.
func scanOnGrid(grid: SamplingGrid, firstIndex: Int, endIndex: Int, plan: ScanPlan, source: VideoSource,
                geometry: FrameGeometry, lines: LineWriter) throws -> StoredFrameCounter {
  var counter = StoredFrameCounter(startMilliseconds: plan.countFromMilliseconds, endMilliseconds: plan.endMilliseconds)
  let frames = try makeFrameReader(source, from: prerollStart(before: plan.countFromMilliseconds, source: source),
                                   to: .positiveInfinity,
                                   decodedWidth: geometry.decodedWidth, decodedHeight: geometry.decodedHeight)
  var nextIndex = firstIndex
  var onScreen: StoredFrame?
  let videoEnded = try forEachStoredFrame(frames) { frame in
    // Every instant before this frame appears still shows the frame before it. A frame is on
    // screen at an instant when its time is not later than the instant plus half a millisecond.
    while nextIndex < endIndex, frameRequestTime(milliseconds: grid.instant(nextIndex)) < frame.time {
      try lines.writeLine(milliseconds: grid.instant(nextIndex), frame: onScreen)
      nextIndex += 1
    }
    counter.see(frame.time)
    onScreen = frame
    let pastTheRange = frameMilliseconds(frame.time) >= plan.endMilliseconds
    return !(pastTheRange && nextIndex >= endIndex)
  }
  // The last stored frame stays on screen until the end of the range.
  while nextIndex < endIndex {
    try lines.writeLine(milliseconds: grid.instant(nextIndex), frame: onScreen)
    nextIndex += 1
  }
  if videoEnded { counter.finish(videoEndSeconds: source.duration.seconds) }
  return counter
}

/// Writes one line per stored frame whose time lies in the plan's range (--fps 0).
func scanEveryStoredFrame(plan: ScanPlan, source: VideoSource, geometry: FrameGeometry,
                          lines: LineWriter) throws -> StoredFrameCounter {
  var counter = StoredFrameCounter(startMilliseconds: plan.countFromMilliseconds, endMilliseconds: plan.endMilliseconds)
  let frames = try makeFrameReader(source, from: prerollStart(before: plan.countFromMilliseconds, source: source),
                                   to: .positiveInfinity,
                                   decodedWidth: geometry.decodedWidth, decodedHeight: geometry.decodedHeight)
  let videoEnded = try forEachStoredFrame(frames) { frame in
    counter.see(frame.time)
    let milliseconds = frameMilliseconds(frame.time)
    if milliseconds >= plan.endMilliseconds { return false }
    if milliseconds >= plan.countFromMilliseconds {
      try lines.writeLine(milliseconds: milliseconds, frame: frame)
    }
    return true
  }
  if videoEnded { counter.finish(videoEndSeconds: source.duration.seconds) }
  return counter
}

// MARK: - One run

/// The `done` line: its presence marks the scan of this video (or slice) as complete.
func doneLine(prefix: String, tally: LineTally, storedFrames: StoredFrameCounter, seconds: Double) -> JSONValue {
  return .object([("done", .object([
    ("video", .string(prefix)),
    ("lines", .integer(tally.lines)),
    ("read", .integer(tally.read)),
    ("copied", .integer(tally.copied)),
    ("errors", .integer(tally.errors)),
    ("stored_frames", .integer(storedFrames.count)),
    ("longest_hold_ms", .integer(storedFrames.longestHoldMilliseconds)),
    ("seconds", .number(seconds, decimals: 1)),
    ("ocr_calls", .integer(tally.recognitions)),
  ]))])
}

func runScan(_ options: ScanOptions, source: VideoSource) throws {
  let started = Date()
  let geometry = FrameGeometry(source: source, requestedWidth: options.width)
  let regions = try loadRegions(file: options.regionsFile, geometry: geometry)
  let durationMilliseconds = source.durationMilliseconds
  let endMilliseconds = min(options.endMilliseconds ?? durationMilliseconds, durationMilliseconds)
  let startMilliseconds = min(options.startMilliseconds, endMilliseconds)
  let header = scanHeader(options: options, source: source, geometry: geometry, regions: regions,
                          endMilliseconds: endMilliseconds)
  if options.describeOnly {
    print(header.text)
    return
  }

  let prior = try readPriorOutput(path: options.outputPath, prefix: options.prefix, expectedHeader: header,
                                  regionCount: regions.count)
  if prior.isComplete {
    print("\(options.prefix): already complete in \(options.outputPath), nothing to do")
    return
  }
  let output = try JSONLineWriter(path: options.outputPath)
  defer { output.close() }
  if !prior.hasHeader { try output.write(header) }

  var storedFrames = StoredFrameCounter(startMilliseconds: startMilliseconds, endMilliseconds: endMilliseconds)
  let tally: LineTally
  if options.readsEveryStoredFrame {
    // Continue with the stored frames after the last one written.
    var resumeFrom = startMilliseconds
    if let last = prior.lastMilliseconds {
      resumeFrom = min(last + 1, endMilliseconds)
      storedFrames = try countStoredFrames(source: source, startMilliseconds: startMilliseconds, endMilliseconds: resumeFrom)
      guard storedFrames.lastCountedMilliseconds == last else {
        throw videoChangedFailure(path: options.outputPath, lastMilliseconds: last)
      }
    }
    let lines = try LineWriter(options: options, geometry: geometry, regions: regions, output: output,
                               tally: prior.tally, totalLines: nil)
    let plan = ScanPlan(countFromMilliseconds: resumeFrom, endMilliseconds: endMilliseconds)
    storedFrames.merge(try scanEveryStoredFrame(plan: plan, source: source, geometry: geometry, lines: lines))
    tally = lines.tally
  } else {
    // Continue with the sampling instant after the last one written.
    let grid = SamplingGrid(framesPerSecond: options.framesPerSecond)
    let rangeFirstIndex = grid.firstIndex(atOrAfter: startMilliseconds)
    let endIndex = grid.firstIndex(atOrAfter: endMilliseconds)
    var firstIndex = rangeFirstIndex
    var resumeFrom = startMilliseconds
    if let last = prior.lastMilliseconds {
      guard let lastIndex = grid.index(ofInstantAt: last), lastIndex >= rangeFirstIndex, lastIndex < endIndex else {
        throw videoChangedFailure(path: options.outputPath, lastMilliseconds: last)
      }
      firstIndex = lastIndex + 1
      resumeFrom = min(grid.instant(firstIndex), endMilliseconds)
      storedFrames = try countStoredFrames(source: source, startMilliseconds: startMilliseconds, endMilliseconds: resumeFrom)
    }
    let lines = try LineWriter(options: options, geometry: geometry, regions: regions, output: output,
                               tally: prior.tally, totalLines: endIndex - rangeFirstIndex)
    let plan = ScanPlan(countFromMilliseconds: resumeFrom, endMilliseconds: endMilliseconds)
    storedFrames.merge(try scanOnGrid(grid: grid, firstIndex: firstIndex, endIndex: endIndex, plan: plan,
                                      source: source, geometry: geometry, lines: lines))
    tally = lines.tally
  }

  let seconds = Date().timeIntervalSince(started)
  try output.write(doneLine(prefix: options.prefix, tally: tally, storedFrames: storedFrames, seconds: seconds))
  print("\(options.prefix): \(tally.lines) lines (\(tally.read) read, \(tally.copied) copied, \(tally.errors) with errors) " +
        "in " + String(format: "%.1f", seconds) + " s")
}

// MARK: - Entry point

do {
  let options = try parseScanOptions(Array(CommandLine.arguments.dropFirst()))
  let source = try await loadVideoSource(path: options.videoPath)
  try runScan(options, source: source)
} catch {
  fail(with: error)
}
