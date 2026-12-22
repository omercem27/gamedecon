// selftest: checks the shared Swift helpers (swift/common) against made-up data.
//
// usage: selftest
//
// The command line tools ship without XCTest, so this is a plain program: it runs every check,
// prints the ones that fail and exits with code 1 if there were any. `make test` runs it through
// tests/test_tools.py. No video is needed.
import Foundation
import CoreMedia
import CoreText
import CoreVideo

// MARK: - A minimal check runner

var checksRun = 0
var failedChecks: [String] = []

func expect(_ condition: Bool, _ what: String, line: UInt = #line) {
  checksRun += 1
  if !condition { failedChecks.append("line \(line): \(what)") }
}

func expectEqual<Value: Equatable>(_ actual: Value, _ expected: Value, _ what: String, line: UInt = #line) {
  checksRun += 1
  if actual != expected { failedChecks.append("line \(line): \(what): got \(actual), expected \(expected)") }
}

// MARK: - JSON

func checkJSON() {
  expectEqual(fixedDecimal(0.0369999, decimals: 3), "0.037", "three decimals, rounded")
  expectEqual(fixedDecimal(0.5, decimals: 3), "0.5", "trailing zeros are dropped")
  expectEqual(fixedDecimal(4, decimals: 3), "4", "whole numbers have no point")
  expectEqual(fixedDecimal(-0.0001, decimals: 3), "0", "no negative zero")
  expectEqual(fixedDecimal(1250, decimals: 0), "1250", "zeros before the point are kept")
  expectEqual(jsonQuoted("say \"hi\"\\\n\tx\u{01}"), "\"say \\\"hi\\\"\\\\\\n\\tx\\u0001\"", "escapes")
  expectEqual(jsonQuoted("Türkçe ✓"), "\"Türkçe ✓\"", "other characters are written as they are")
  let line = JSONValue.object([
    ("f", .string("v1_00000250.jpg")),
    ("t", .array([.array([.string("Coins 1250"), .number(0.037, decimals: 3), .number(1, decimals: 2)])])),
    ("ok", .bool(true)), ("n", .integer(7)), ("fps", .float(30, decimals: 3)),
  ])
  expectEqual(line.text, "{\"f\": \"v1_00000250.jpg\", \"t\": [[\"Coins 1250\", 0.037, 1]], \"ok\": true, \"n\": 7, \"fps\": 30.0}",
              "objects keep their key order")
}

func checkCompleteLines() {
  let path = FileManager.default.temporaryDirectory.appendingPathComponent("gamedecon-selftest-\(UUID().uuidString).jsonl").path
  defer { try? FileManager.default.removeItem(atPath: path) }
  do {
    expectEqual(try readCompleteLines(path: path), [], "a missing file has no lines")
    FileManager.default.createFile(atPath: path, contents: Data("{\"a\": 1}\n{\"b\": 2}\n{\"c\": ".utf8))
    expectEqual(try readCompleteLines(path: path), ["{\"a\": 1}", "{\"b\": 2}"], "a torn last line is not returned")
    let repaired = FileManager.default.contents(atPath: path).map { String(decoding: $0, as: UTF8.self) }
    expectEqual(repaired, "{\"a\": 1}\n{\"b\": 2}\n", "the torn line is cut off the file")
    expectEqual(try readCompleteLines(path: path), ["{\"a\": 1}", "{\"b\": 2}"], "a whole file is left alone")
    FileManager.default.createFile(atPath: path, contents: Data("{\"only\": ".utf8))
    expectEqual(try readCompleteLines(path: path), [], "a file that is only a torn line becomes empty")
    let record = try parseJSONLine("{\"f\": \"v1_00000000.jpg\"}", number: 1, path: path)
    expectEqual(record["f"] as? String, "v1_00000000.jpg", "a line parses into a dictionary")
  } catch {
    expect(false, "reading lines threw \(error)")
  }
  do {
    _ = try parseJSONLine("not json", number: 3, path: path)
    expect(false, "a damaged line must be an error")
  } catch let failure as ToolFailure {
    expectEqual(failure.code, ExitCode.media, "a damaged line is a media failure")
    expect(failure.message.contains("line 3"), "the message names the line")
  } catch {
    expect(false, "unexpected error \(error)")
  }
}

// MARK: - Arguments

func checkArguments() {
  let spec = CommandLineSpec(usage: "tool <in> [--fps 4] [--fast]", positionalCount: 1...1,
                             valueOptions: ["fps", "end", "segment"], flags: ["fast"])
  do {
    let parsed = try parseCommandLine(["in.mp4", "--fps", "2.5", "--fast", "--end", "-1",
                                       "--segment", "a", "--segment", "b"], spec: spec)
    expectEqual(parsed.positional, ["in.mp4"], "positional arguments")
    expectEqual(try parsed.double("fps", default: 4), 2.5, "a number option")
    expectEqual(try parsed.double("end", default: 0), -1, "a negative value is a value, not an option")
    expectEqual(try parsed.integer("missing", default: 9), 9, "defaults")
    expect(parsed.has("fast"), "a flag that was given")
    expectEqual(parsed.strings("segment"), ["a", "b"], "repeated options keep every value")
  } catch {
    expect(false, "a valid command line threw \(error)")
  }
  let wrongCommandLines: [([String], String)] = [
    (["in.mp4", "--bogus"], "unknown option --bogus"),
    (["in.mp4", "--fps"], "--fps needs a value"),
    ([], "expected 1 file or folder name(s), but got 0"),
  ]
  for (arguments, expectedProblem) in wrongCommandLines {
    do {
      _ = try parseCommandLine(arguments, spec: spec)
      expect(false, "\(arguments) must be a usage error")
    } catch let failure as ToolFailure {
      expectEqual(failure.code, ExitCode.usage, "usage errors exit with code 1")
      expect(failure.message.contains(expectedProblem), "message for \(arguments): \(failure.message)")
      expect(failure.message.contains("usage: tool <in>"), "the usage line is shown")
    } catch {
      expect(false, "unexpected error \(error)")
    }
  }
  do {
    let parsed = try parseCommandLine(["in.mp4", "--fps", "fast"], spec: spec)
    _ = try parsed.double("fps", default: 4)
    expect(false, "text where a number belongs must be a usage error")
  } catch let failure as ToolFailure {
    expect(failure.message.contains("--fps needs a number"), "message for a bad number: \(failure.message)")
  } catch {
    expect(false, "unexpected error \(error)")
  }
}

// MARK: - Boxes, times, sampling grid

func checkGeometry() {
  // The examples of the review: left and top round down, right and bottom round up.
  expectEqual(pixelRect(for: NormalizedBox(x1: 0.5, y1: 0.0, x2: 1.0, y2: 0.08), frameWidth: 540, frameHeight: 1170),
              PixelRect(left: 270, top: 0, width: 270, height: 94), "level label box at 540x1170")
  expectEqual(pixelRect(for: NormalizedBox(x1: 0.05, y1: 0.2, x2: 0.95, y2: 0.85), frameWidth: 540, frameHeight: 1170),
              PixelRect(left: 27, top: 234, width: 486, height: 761), "board box at 540x1170")
  expectEqual(pixelRect(for: .fullFrame, frameWidth: 1170, frameHeight: 2532),
              PixelRect(left: 0, top: 0, width: 1170, height: 2532), "the whole frame")
  expectEqual(pixelRect(for: NormalizedBox(x1: 0.999, y1: 0.999, x2: 1, y2: 1), frameWidth: 10, frameHeight: 10),
              PixelRect(left: 9, top: 9, width: 1, height: 1), "a tiny box still covers a pixel")
  expectEqual(parseBox("0.1, 0.2,0.5,0.9"), NormalizedBox(x1: 0.1, y1: 0.2, x2: 0.5, y2: 0.9), "a box from text")
  expectEqual(parseBox("0.5,0.2,0.1,0.9"), nil, "x1 must be left of x2")
  expectEqual(parseBox("0,0,1.2,1"), nil, "a box must lie inside the frame")
  expectEqual(parseBox("0,0,1"), nil, "a box has four numbers")
  let rect = PixelRect(left: 27, top: 234, width: 486, height: 761)
  expectEqual(normalizedBox(for: rect, frameWidth: 540, frameHeight: 1170),
              NormalizedBox(x1: 27.0 / 540, y1: 234.0 / 1170, x2: 513.0 / 540, y2: 995.0 / 1170), "pixels back to fractions")
}

func checkFrameTimes() {
  let request = frameRequestTime(milliseconds: 12_500)
  expectEqual(request.value, 12_500_500, "the request time is half a millisecond later, in microseconds")
  expectEqual(request.timescale, 1_000_000, "the request time uses a microsecond scale")
  expectEqual(frameMilliseconds(CMTime(value: 8, timescale: 30)), 267, "8/30 s is named 267 ms")
  expectEqual(frameMilliseconds(CMTime(value: 1001, timescale: 30_000)), 33, "an NTSC frame time")
  expectEqual(frameName(prefix: "v1", milliseconds: 12_500), "v1_00012500", "frame names have eight digits")
  expectEqual(frameMilliseconds(inFileName: "v1_00012500.jpg", prefix: "v1"), 12_500, "a name back to its time")
  expectEqual(frameMilliseconds(inFileName: "v10_00012500.jpg", prefix: "v1"), nil, "v10 is not v1")
  expectEqual(frameMilliseconds(inFileName: "my_game_00000250.jpg", prefix: "my_game"), 250, "a prefix with underscores")
  expectEqual(frameMilliseconds(inFileName: "v1_board.png", prefix: "v1"), nil, "not a frame name")
}

func checkSamplingGrid() {
  let four = SamplingGrid(framesPerSecond: 4)
  expectEqual((0..<5).map { four.instant($0) }, [0, 250, 500, 750, 1000], "4 per second")
  let three = SamplingGrid(framesPerSecond: 3)
  expectEqual((0..<4).map { three.instant($0) }, [0, 333, 667, 1000], "3 per second rounds to the nearest ms")
  let sixteen = SamplingGrid(framesPerSecond: 16)
  expectEqual((0..<3).map { sixteen.instant($0) }, [0, 63, 125], "62.5 ms rounds up, as in tools.py")
  expectEqual(four.firstIndex(atOrAfter: 0), 0, "the grid starts at 0")
  expectEqual(four.firstIndex(atOrAfter: 1), 1, "the first instant after 1 ms")
  expectEqual(four.firstIndex(atOrAfter: 250), 1, "an instant counts as 'at or after' itself")
  expectEqual(four.firstIndex(atOrAfter: 35_000), 140, "35 s at 4 per second: 140 instants before the end")
  expectEqual(three.firstIndex(atOrAfter: 667), 2, "a rounded instant is found again")
  expectEqual(three.firstIndex(atOrAfter: 668), 3, "one millisecond later belongs to the next instant")
  expectEqual(four.index(ofInstantAt: 8750), 35, "a name on the grid")
  expectEqual(four.index(ofInstantAt: 8767), nil, "a name that is not on the grid")
  expectEqual(SamplingGrid(framesPerSecond: 1000).firstIndex(atOrAfter: 77), 77, "one instant per millisecond")
}

// MARK: - Rotation

func checkRotation() {
  expectEqual(Rotation(preferredTransform: .identity), .none, "no transform")
  expectEqual(Rotation(preferredTransform: CGAffineTransform(a: 0, b: 1, c: -1, d: 0, tx: 360, ty: 0)), .clockwise90, "90 degrees")
  expectEqual(Rotation(preferredTransform: CGAffineTransform(a: -1, b: 0, c: 0, d: -1, tx: 0, ty: 0)), .upsideDown, "180 degrees")
  expectEqual(Rotation(preferredTransform: CGAffineTransform(a: 0, b: -1, c: 1, d: 0, tx: 0, ty: 640)), .clockwise270, "270 degrees")
  let shown = Rotation.clockwise90.displaySize(storedWidth: 640, storedHeight: 360)
  expectEqual([shown.width, shown.height], [360, 640], "a sideways picture swaps its sides")

  // Every pixel of a display rectangle must land inside the stored rectangle, and fill it.
  let displayWidth = 6, displayHeight = 10
  let rect = PixelRect(left: 1, top: 2, width: 3, height: 4)
  for rotation in [Rotation.none, .clockwise90, .upsideDown, .clockwise270] {
    let stored = rotation.storedRect(forDisplayRect: rect, displayWidth: displayWidth, displayHeight: displayHeight)
    var covered = Set<Int>()
    for y in rect.top..<rect.bottom {
      for x in rect.left..<rect.right {
        let point = rotation.storedPoint(displayX: x, displayY: y, displayWidth: displayWidth, displayHeight: displayHeight)
        let inside = point.x >= stored.left && point.x < stored.right && point.y >= stored.top && point.y < stored.bottom
        expect(inside, "\(rotation): display pixel \(x),\(y) lies in the stored rectangle")
        covered.insert(point.y * 1000 + point.x)
      }
    }
    expectEqual(covered.count, stored.width * stored.height, "\(rotation): the stored rectangle is filled exactly")
  }
  expectEqual(Rotation.clockwise90.storedRect(forDisplayRect: rect, displayWidth: displayWidth, displayHeight: displayHeight),
              PixelRect(left: 2, top: 2, width: 4, height: 3), "90 degrees, worked by hand")
}

// MARK: - Brightness comparison and the skip rule

/// A plane filled with one brightness, with some pixels set differently.
func plane(width: Int, height: Int, fill: UInt8, changes: [(x: Int, y: Int, value: UInt8)] = []) -> LumaPlane {
  var values = [UInt8](repeating: fill, count: width * height)
  for change in changes { values[change.y * width + change.x] = change.value }
  return LumaPlane(width: width, height: height, values: values)
}

/// Sets all four pixels of the 2x2 cell at (cellX, cellY).
func cell(_ cellX: Int, _ cellY: Int, _ value: UInt8) -> [(x: Int, y: Int, value: UInt8)] {
  return [(cellX * 2, cellY * 2, value), (cellX * 2 + 1, cellY * 2, value),
          (cellX * 2, cellY * 2 + 1, value), (cellX * 2 + 1, cellY * 2 + 1, value)]
}

func checkChangedCells() {
  let base = plane(width: 8, height: 6, fill: 100)
  expectEqual(changedCellCount(base, base, cellThreshold: 24, stopAt: 99), 0, "identical planes")
  let noisy = plane(width: 8, height: 6, fill: 100, changes: [(3, 2, 190)])
  expectEqual(changedCellCount(base, noisy, cellThreshold: 24, stopAt: 99), 0,
              "one pixel off by 90 moves its cell mean by 22.5: below the threshold")
  let onePixelMore = plane(width: 8, height: 6, fill: 100, changes: [(3, 2, 200)])
  expectEqual(changedCellCount(base, onePixelMore, cellThreshold: 24, stopAt: 99), 1,
              "one pixel off by 100 moves its cell mean by 25: above the threshold")
  let twoCells = plane(width: 8, height: 6, fill: 100, changes: cell(0, 0, 130) + cell(3, 2, 60))
  expectEqual(changedCellCount(base, twoCells, cellThreshold: 24, stopAt: 99), 2, "two changed cells")
  expectEqual(changedCellCount(base, twoCells, cellThreshold: 24, stopAt: 1), 1, "counting stops at the limit")
  let exactlyAtThreshold = plane(width: 8, height: 6, fill: 100, changes: cell(1, 1, 124))
  expectEqual(changedCellCount(base, exactlyAtThreshold, cellThreshold: 24, stopAt: 99), 0,
              "a change of exactly the threshold does not count")
  let otherSize = plane(width: 6, height: 6, fill: 100)
  expectEqual(changedCellCount(base, otherSize, cellThreshold: 24, stopAt: 2), 2, "different sizes count as changed")
  expectEqual(meanAbsoluteDifference([0, 10, 20], [10, 10, 0]), 10, "mean absolute difference")
  expectEqual(meanAbsoluteDifference([1, 2], [1]), 255, "thumbnails of different sizes are fully different")
}

func checkSkipRule() {
  let still = plane(width: 8, height: 6, fill: 100)
  let changed = plane(width: 8, height: 6, fill: 100, changes: cell(0, 0, 200) + cell(1, 0, 200))
  let auditEvery = 2000
  var state = RegionSkipState()

  func step(_ picture: LumaPlane, at milliseconds: Int, reads strings: [String]) -> (RegionDecision, Bool) {
    let decision = state.decide(plane: picture, milliseconds: milliseconds, auditMilliseconds: auditEvery)
    var mismatch = false
    if decision.isRead {
      mismatch = state.recordRead(decision, plane: picture, strings: strings, milliseconds: milliseconds)
    }
    return (decision, mismatch)
  }

  expect(step(still, at: 0, reads: ["100"]) == (.readFirst, false), "the first frame of a run is read")
  expect(step(still, at: 250, reads: ["100"]) == (.readToConfirm, false), "the next frame confirms it")
  expect(step(still, at: 500, reads: []) == (.copy, false), "two equal reads: copying starts")
  expect(step(still, at: 1750, reads: []) == (.copy, false), "still copying before the audit is due")
  expect(step(still, at: 2250, reads: ["100"]) == (.readToAudit, false), "audit after 2000 ms without a read")
  expect(step(still, at: 2500, reads: []) == (.copy, false), "an audit that agrees keeps copying")

  expect(step(changed, at: 2750, reads: ["100"]) == (.readChanged, false), "changed pixels are read")
  expect(step(changed, at: 3000, reads: ["108"]) == (.readToConfirm, false),
         "a read after a change is confirmed even when it repeats the text from before the change")
  expect(step(changed, at: 3250, reads: ["108"]) == (.readToConfirm, false), "the two reads disagreed: read again")
  expect(step(changed, at: 3500, reads: []) == (.copy, false), "now two reads in a row agree")

  expect(step(changed, at: 5250, reads: ["1O8"]) == (.readToAudit, true), "an audit that disagrees is a mismatch")
  expect(step(changed, at: 5500, reads: ["108"]) == (.readToConfirm, false), "after a mismatch: back to confirming")
  expect(step(changed, at: 5750, reads: ["108"]) == (.readToConfirm, false), "until two reads agree")
  expect(step(changed, at: 6000, reads: []) == (.copy, false), "then copying resumes")

  state.reset()
  expect(step(changed, at: 6250, reads: ["108"]) == (.readFirst, false), "after a failed read everything starts over")

  // The comparison is with the frame last read, not with the previous frame: a slow fade adds up.
  var fading = RegionSkipState()
  _ = fading.recordRead(.readFirst, plane: plane(width: 8, height: 6, fill: 100), strings: [], milliseconds: 0)
  _ = fading.recordRead(.readToConfirm, plane: plane(width: 8, height: 6, fill: 100), strings: [], milliseconds: 250)
  expectEqual(fading.decide(plane: plane(width: 8, height: 6, fill: 115), milliseconds: 500, auditMilliseconds: 0), .copy,
              "a small step (15) is below the threshold")
  expectEqual(fading.decide(plane: plane(width: 8, height: 6, fill: 130), milliseconds: 750, auditMilliseconds: 0), .readChanged,
              "the second small step is 30 away from the frame last read")
  expectEqual(fading.decide(plane: plane(width: 8, height: 6, fill: 100), milliseconds: 60_000, auditMilliseconds: 0), .copy,
              "audits can be switched off")
}

// MARK: - Pixel buffers

/// A BGRA picture in which every pixel holds its own position: blue = x, green = y, red = 200.
func makeTestBuffer(width: Int, height: Int) -> CVPixelBuffer? {
  var created: CVPixelBuffer?
  CVPixelBufferCreate(nil, width, height, kCVPixelFormatType_32BGRA, nil, &created)
  guard let buffer = created else { return nil }
  CVPixelBufferLockBaseAddress(buffer, [])
  defer { CVPixelBufferUnlockBaseAddress(buffer, []) }
  guard let base = CVPixelBufferGetBaseAddress(buffer) else { return nil }
  let rowBytes = CVPixelBufferGetBytesPerRow(buffer)
  for y in 0..<height {
    for x in 0..<width {
      let pixel = base.advanced(by: y * rowBytes + x * 4).assumingMemoryBound(to: UInt8.self)
      pixel[0] = UInt8(x)
      pixel[1] = UInt8(y)
      pixel[2] = 200
      pixel[3] = 255
    }
  }
  return buffer
}

/// Brightness of a test pixel: (77 * red + 150 * green + 29 * blue) / 256, rounded down.
func expectedBrightness(ofTestPixelAtX x: Int, y: Int) -> UInt8 {
  let red = 200
  let weighted: Int = 77 * red + 150 * y + 29 * x
  return UInt8(weighted / 256)
}

func checkPixelBuffers() {
  guard let buffer = makeTestBuffer(width: 40, height: 20) else {
    expect(false, "could not create a test picture")
    return
  }
  let luma = lumaPlane(of: buffer, rect: PixelRect(left: 10, top: 5, width: 3, height: 2))
  let positions: [(x: Int, y: Int)] = [(10, 5), (11, 5), (12, 5), (10, 6), (11, 6), (12, 6)]
  let expected = positions.map { expectedBrightness(ofTestPixelAtX: $0.x, y: $0.y) }
  expectEqual(luma.values, expected, "brightness of a rectangle")
  expectEqual([luma.width, luma.height], [3, 2], "size of the brightness plane")

  let small = thumbnail(of: buffer)
  expectEqual(small.count, thumbnailWidth * 16, "40x20 gives a 32x16 thumbnail")
  expectEqual(small[0], expectedBrightness(ofTestPixelAtX: 0, y: 0), "the first sample is pixel 0,0")

  do {
    let upright = try makeImage(from: buffer, rotation: .none)
    expectEqual([upright.width, upright.height], [40, 20], "an upright image keeps its size")
    let turned = try makeImage(from: buffer, rotation: .clockwise90)
    expectEqual([turned.width, turned.height], [20, 40], "a sideways picture is turned")
    // After turning 90 degrees clockwise, the stored bottom-left pixel is the top-left one.
    if let data = turned.dataProvider?.data, let bytes = CFDataGetBytePtr(data) {
      expectEqual([bytes[0], bytes[1], bytes[2]], [0, 19, 200], "top-left pixel of the turned image (blue, green, red)")
      let last = (40 * 20 - 1) * 4
      expectEqual([bytes[last], bytes[last + 1], bytes[last + 2]], [39, 0, 200], "bottom-right pixel of the turned image")
    } else {
      expect(false, "the turned image has no pixel data")
    }
    let part = try makeImage(from: buffer, rotation: .clockwise90,
                             displayRect: PixelRect(left: 2, top: 3, width: 5, height: 4))
    expectEqual([part.width, part.height], [5, 4], "a part of the displayed picture")
    if let data = part.dataProvider?.data, let bytes = CFDataGetBytePtr(data) {
      expectEqual([bytes[0], bytes[1]], [3, 17], "the part starts at displayed pixel 2,3")
    }
  } catch {
    expect(false, "making an image threw \(error)")
  }
}

// MARK: - Run

// MARK: - Enlarged reading

/// A game screen with one small badge, and a number on it ("" = an empty badge).
func badgeBuffer(_ number: String, font name: String) -> CVPixelBuffer? {
  guard let buffer = makeTestBuffer(width: 240, height: 240) else { return nil }
  CVPixelBufferLockBaseAddress(buffer, [])
  defer { CVPixelBufferUnlockBaseAddress(buffer, []) }
  let bitmapInfo = CGImageAlphaInfo.noneSkipFirst.rawValue | CGBitmapInfo.byteOrder32Little.rawValue
  guard let context = CGContext(data: CVPixelBufferGetBaseAddress(buffer), width: 240, height: 240, bitsPerComponent: 8,
                                bytesPerRow: CVPixelBufferGetBytesPerRow(buffer), space: CGColorSpaceCreateDeviceRGB(),
                                bitmapInfo: bitmapInfo) else { return nil }
  context.setFillColor(red: 0.12, green: 0.1, blue: 0.3, alpha: 1)
  context.fill(CGRect(x: 0, y: 0, width: 240, height: 240))
  context.setFillColor(red: 0.87, green: 0.1, blue: 0.1, alpha: 1)
  context.fill(CGRect(x: 106, y: 106, width: 28, height: 28))
  let attributes: [CFString: Any] = [kCTFontAttributeName: CTFontCreateWithName(name as CFString, 20, nil),
                                     kCTForegroundColorAttributeName: CGColor(red: 1, green: 1, blue: 1, alpha: 1)]
  if let text = CFAttributedStringCreate(nil, number as CFString, attributes as CFDictionary) {
    let line = CTLineCreateWithAttributedString(text)
    let bounds = CTLineGetImageBounds(line, context)
    context.textPosition = CGPoint(x: 120 - bounds.midX, y: 120 - bounds.midY)
    CTLineDraw(line, context)
  }
  return buffer
}

func checkEnlargedReading() {
  expectEqual(quarterTurns(of: CGVector(dx: 0.2, dy: 0.01), width: 400, height: 400), 0, "upright text")
  expectEqual(quarterTurns(of: CGVector(dx: -0.2, dy: 0), width: 400, height: 400), 2, "text read upside down")
  expectEqual(quarterTurns(of: CGVector(dx: 0.01, dy: 0.2), width: 400, height: 400), 1, "text read upwards")
  expectEqual(quarterTurns(of: CGVector(dx: 0.2, dy: 0.3), width: 900, height: 100), 0, "directions are measured in pixels")
  expectEqual(uprightText("6", quarterTurns: 0), "6", "upright text is kept as it is")
  expectEqual(uprightText("9", quarterTurns: 2), "6", "a 9 read upside down is a 6")
  expectEqual(uprightText("N", quarterTurns: 1), nil, "a 2 lying on its side is not believed")
  expectEqual(uprightText("12", quarterTurns: 2), nil, "longer turned texts are not believed")
  expectEqual(enlargedRect(for: NormalizedBox(x1: 0, y1: 0.5, x2: 0.4, y2: 0.6), marginShare: 0.15, frameWidth: 100,
                           frameHeight: 100), PixelRect(left: 0, top: 44, width: 46, height: 22), "the margin stays in the frame")

  func reading(_ string: String, clipped: Bool = false) -> [EnlargedText] {
    return [EnlargedText(text: RecognizedText(string: string, x: 0, y: 0, width: 0.1, height: 0.1, confidence: 1,
                                              direction: CGVector(dx: 0.1, dy: 0)), clipped: clipped)]
  }
  expect(agreedReading([reading("6")]) == nil, "one view alone is not enough")
  expect(agreedReading([reading("6"), reading("9")]) == nil, "two different readings do not agree")
  expectEqual(agreedReading([reading("3", clipped: true), reading("8"), reading("3")])?.first?.clipped, false,
              "two views agree, and the one that saw the whole text is used")

  // Vision itself, on drawn badges whose digits are about 15 pixels high.
  let settings = RecognitionSettings(languages: ["en-US"], fast: false, minimumConfidence: 0.5)
  let badge = NormalizedBox(x1: 0.44, y1: 0.41, x2: 0.56, y2: 0.59)
  let empty = NormalizedBox(x1: 0.1, y1: 0.1, x2: 0.22, y2: 0.28)
  // Round digits (0, 6, 8, 9) are not found in every typeface; they may stay unread, never be wrong.
  let cases: [(number: String, font: String, box: NormalizedBox, expected: [String?])] = [
    ("3", "ArialRoundedMTBold", badge, ["3"]), ("2", "ArialRoundedMTBold", badge, ["2"]),
    ("12", "ArialRoundedMTBold", badge, ["12"]), ("0", "Impact", badge, ["0", nil]),
    ("6", "Arial-Black", badge, ["6", nil]), ("9", "Verdana-Bold", badge, ["9", nil]),
    ("", "ArialRoundedMTBold", badge, [nil]), ("3", "ArialRoundedMTBold", empty, [nil]),
  ]
  for item in cases {
    guard let buffer = badgeBuffer(item.number, font: item.font) else {
      expect(false, "could not draw a badge")
      continue
    }
    do {
      let texts = try readEnlarged(buffer, rotation: .none, box: item.box, settings: settings)
      expect(texts.count < 2 && item.expected.contains(texts.first?.text.string),
             "got \(texts.map { $0.text.string }) from the badge \"\(item.number)\" (\(item.font)), enlarged")
    } catch {
      expect(false, "reading a badge threw \(error)")
    }
  }
}

checkJSON()
checkCompleteLines()
checkArguments()
checkGeometry()
checkFrameTimes()
checkSamplingGrid()
checkRotation()
checkChangedCells()
checkSkipRule()
checkPixelBuffers()
checkEnlargedReading()

if failedChecks.isEmpty {
  print("selftest: \(checksRun) checks passed")
} else {
  for failure in failedChecks { printError(failure) }
  fail("\(failedChecks.count) of \(checksRun) checks failed", code: 1)
}
