// selftest: checks the shared Swift helpers (swift/common) against made-up data.
//
// usage: selftest
//
// The command line tools ship without XCTest, so this is a plain program: it runs every check,
// prints the ones that fail and exits with code 1 if there were any. `make test` runs it. No video
// is needed.
import Foundation
import CoreMedia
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
    ("n", .integer(7)),
  ])
  expectEqual(line.text, "{\"f\": \"v1_00000250.jpg\", \"t\": [[\"Coins 1250\", 0.037, 1]], \"n\": 7}",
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
  let spec = CommandLineSpec(usage: "tool <in> [--fps 4] [--fast]", positionalCount: 1,
                             valueOptions: ["fps", "end"], flags: ["fast"])
  do {
    let parsed = try parseCommandLine(["in.mp4", "--fps", "2.5", "--fast", "--end", "-1"], spec: spec)
    expectEqual(parsed.positional, ["in.mp4"], "positional arguments")
    expectEqual(try parsed.double("fps", default: 4), 2.5, "a number option")
    expectEqual(try parsed.double("end", default: 0), -1, "a negative value is a value, not an option")
    expectEqual(try parsed.integer("missing", default: 9), 9, "defaults")
    expect(parsed.has("fast"), "a flag that was given")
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
  expectEqual(pixelRect(for: NormalizedBox(x1: 0, y1: 0, x2: 1, y2: 1), frameWidth: 1170, frameHeight: 2532),
              PixelRect(left: 0, top: 0, width: 1170, height: 2532), "the whole frame")
  expectEqual(pixelRect(for: NormalizedBox(x1: 0.999, y1: 0.999, x2: 1, y2: 1), frameWidth: 10, frameHeight: 10),
              PixelRect(left: 9, top: 9, width: 1, height: 1), "a tiny box still covers a pixel")
  expectEqual(parseBox("0.1, 0.2,0.5,0.9"), NormalizedBox(x1: 0.1, y1: 0.2, x2: 0.5, y2: 0.9), "a box from text")
  expectEqual(parseBox("0.5,0.2,0.1,0.9"), nil, "x1 must be left of x2")
  expectEqual(parseBox("0,0,1.2,1"), nil, "a box must lie inside the frame")
  expectEqual(parseBox("0,0,1"), nil, "a box has four numbers")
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

func checkPixelBuffers() {
  guard let buffer = makeTestBuffer(width: 40, height: 20) else {
    expect(false, "could not create a test picture")
    return
  }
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
  } catch {
    expect(false, "making an image threw \(error)")
  }
}

// MARK: - Run

checkJSON()
checkCompleteLines()
checkArguments()
checkGeometry()
checkFrameTimes()
checkSamplingGrid()
checkRotation()
checkPixelBuffers()

if failedChecks.isEmpty {
  print("selftest: \(checksRun) checks passed")
} else {
  for failure in failedChecks { printError(failure) }
  fail("\(failedChecks.count) of \(checksRun) checks failed", code: 1)
}
