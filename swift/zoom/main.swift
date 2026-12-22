// zoom: read small boxes of chosen frames again, enlarged (rules key "zoom").
//
// usage: zoom <video> <out.jsonl> --box x1,y1,x2,y2 [--box ...] --requests FILE [--lang en-US]
//
// Every line of the requests file is a time in milliseconds (a frame name's number, in rising order)
// and the numbers of the boxes wanted on that frame, counted from 0: "107000 0 2". For each of them
// one line is written: {"ms": 107000, "box": 0, "t": [[text, x, y, w, h, confidence(, 1)], ...]}
// with positions as fractions of the full frame, and a last 1 for a text that may be cut off.
//
// Reading is the slow part, and a badge hardly ever changes, so a box whose pixels did not change
// since it was last read gets the same texts again (the skip-unchanged rule of scan). A box without
// text on a moving background is read again at most once per `emptyPauseMilliseconds`; the frames in
// between get no text.
import Foundation
import AVFoundation

let zoomSpec = CommandLineSpec(
  usage: "zoom <video> <out.jsonl> --box x1,y1,x2,y2 [--box ...] --requests FILE [--lang en-US,tr-TR]",
  positionalCount: 2...2,
  valueOptions: ["box", "requests", "lang"],
  flags: [])

/// Two wanted times further apart than this are read with separate readers, as in grab.
let reopenGapMilliseconds = 5000
/// An unchanged box is read anyway after this long.
let auditMilliseconds = 5000
/// A changing box in which nothing was found is not read again before this long.
let emptyPauseMilliseconds = 1000
/// Enlarged texts below this confidence are noise (a picture on a button, a lock).
let minimumEnlargedConfidence = 0.5

struct ZoomRequest {
  let milliseconds: Int
  let boxes: [Int]
}

/// Reads the requests file.
func readRequests(path: String, boxCount: Int, parsed: ParsedArguments) throws -> [ZoomRequest] {
  guard let content = try? String(contentsOfFile: path, encoding: .utf8) else {
    throw parsed.usageError("cannot read the requests file \(path)")
  }
  var requests: [ZoomRequest] = []
  for line in content.split(whereSeparator: { $0.isNewline }) {
    let fields = line.split(separator: " ")
    let numbers = fields.compactMap { Int($0) }
    guard numbers.count == fields.count, numbers.count >= 2, numbers[0] >= requests.last?.milliseconds ?? 0,
          numbers.dropFirst().allSatisfy({ $0 >= 0 && $0 < boxCount }) else {
      throw parsed.usageError("\"\(line)\" is not a rising time in milliseconds followed by box numbers")
    }
    requests.append(ZoomRequest(milliseconds: numbers[0], boxes: Array(numbers.dropFirst())))
  }
  return requests
}

/// What is remembered about one box from frame to frame.
struct BoxMemory {
  var skip = RegionSkipState()
  var texts: [EnlargedText] = []
  var readAt: Int?
}

final class ZoomReader {
  private let source: VideoSource
  private let boxes: [NormalizedBox]
  private let settings: RecognitionSettings
  private let output: JSONLineWriter
  private var memories: [BoxMemory]

  init(source: VideoSource, boxes: [NormalizedBox], settings: RecognitionSettings, output: JSONLineWriter) {
    self.source = source
    self.boxes = boxes
    self.settings = settings
    self.output = output
    memories = [BoxMemory](repeating: BoxMemory(), count: boxes.count)
  }

  /// Writes the lines of one request; `frame` is what was on screen at its time.
  func answer(_ request: ZoomRequest, frame: StoredFrame?) throws {
    for number in request.boxes {
      var items: [JSONValue] = []
      if let pixels = frame?.pixels {
        items = try texts(inBox: number, of: pixels, milliseconds: request.milliseconds).map { found in
          .array(jsonMembers(of: found.text) + (found.clipped ? [.integer(1)] : []))
        }
      }
      try output.write(.object([("ms", .integer(request.milliseconds)), ("box", .integer(number)), ("t", .array(items))]))
    }
  }

  private func texts(inBox number: Int, of pixels: CVPixelBuffer, milliseconds: Int) throws -> [EnlargedText] {
    var memory = memories[number]
    defer { memories[number] = memory }
    let rect = pixelRect(for: boxes[number], frameWidth: source.displayWidth, frameHeight: source.displayHeight)
    let stored = source.rotation.storedRect(forDisplayRect: rect, displayWidth: source.displayWidth,
                                            displayHeight: source.displayHeight)
    let plane = lumaPlane(of: pixels, rect: stored)
    let decision = memory.skip.decide(plane: plane, milliseconds: milliseconds, auditMilliseconds: auditMilliseconds)
    if decision == .copy { return memory.texts }
    if let readAt = memory.readAt, memory.texts.isEmpty, milliseconds - readAt < emptyPauseMilliseconds { return [] }
    memory.texts = try readEnlarged(pixels, rotation: source.rotation, box: boxes[number], settings: settings)
    memory.readAt = milliseconds
    _ = memory.skip.recordRead(decision, plane: plane, strings: memory.texts.map { $0.text.string },
                               milliseconds: milliseconds)
    return memory.texts
  }
}

/// Answers the requests in time order, with one video reader per group of close times.
func runZoom(_ requests: [ZoomRequest], source: VideoSource, reader: ZoomReader) throws {
  var next = 0
  while next < requests.count {
    var end = next + 1
    while end < requests.count,
          requests[end].milliseconds - requests[end - 1].milliseconds <= reopenGapMilliseconds { end += 1 }
    let frames = try makeFrameReader(source, from: prerollStart(before: requests[next].milliseconds, source: source),
                                     to: .positiveInfinity, decodedWidth: source.storedWidth,
                                     decodedHeight: source.storedHeight)
    var onScreen: StoredFrame?
    _ = try forEachStoredFrame(frames) { frame in
      // Every wanted time before this frame appears shows the frame before it.
      while next < end, frameRequestTime(milliseconds: requests[next].milliseconds) < frame.time {
        try reader.answer(requests[next], frame: onScreen)
        next += 1
      }
      onScreen = frame
      return next < end
    }
    while next < end {
      try reader.answer(requests[next], frame: onScreen)
      next += 1
    }
  }
}

// MARK: - Entry point

do {
  let parsed = try parseCommandLine(Array(CommandLine.arguments.dropFirst()), spec: zoomSpec)
  let boxes = try parsed.strings("box").map { text -> NormalizedBox in
    guard let box = parseBox(text) else {
      throw parsed.usageError("--box needs four numbers from 0 to 1 as x1,y1,x2,y2 with x1 < x2 and y1 < y2")
    }
    return box
  }
  guard !boxes.isEmpty, let requestsPath = parsed.string("requests") else {
    throw parsed.usageError("give at least one --box and the --requests file")
  }
  let requests = try readRequests(path: requestsPath, boxCount: boxes.count, parsed: parsed)
  let languages = parsed.string("lang", default: "en-US").split(separator: ",").map(String.init)
  let settings = RecognitionSettings(languages: languages, fast: false,
                                     minimumConfidence: minimumEnlargedConfidence)
  let source = try await loadVideoSource(path: parsed.positional[0])
  let output = try JSONLineWriter(path: parsed.positional[1])
  try runZoom(requests, source: source, reader: ZoomReader(source: source, boxes: boxes, settings: settings, output: output))
  output.close()
} catch {
  fail(with: error)
}
