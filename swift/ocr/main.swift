// ocr: read the on-screen text of every extracted frame with Apple's Vision framework.
//
// usage: ocr <framesdir> <out.jsonl> [--prefix v1] [--fast] [--lang en-US,tr-TR] [--min-conf 0.3]
//
// One JSON line per frame: {"f": "v1_00012500.jpg", "t": [[text, x, y, w, h, confidence], ...]}
// Boxes are fractions of the frame (0-1) with the origin at the TOP-left, so y = 0 is the top of
// the screen. Frames already present in out.jsonl are skipped, so an interrupted run can simply be
// started again.
//
// This is the second half of the legacy two-step path (extract, then ocr). The pipeline now uses
// `scan`; ocr stays as a standalone tool and as the "before" of the benchmark, with its 0.1.0
// behaviour. Lines are written as frames finish, so they are not in time order.
import Foundation
import Vision

// MARK: - Options

struct OCROptions {
  let framesDirectory: String
  let outputPath: String
  let prefix: String
  let recognition: RecognitionSettings
}

let ocrSpec = CommandLineSpec(
  usage: "ocr <framesdir> <out.jsonl> [--prefix v1] [--fast] [--lang en-US,tr-TR] [--min-conf 0.3]",
  positionalCount: 2...2,
  valueOptions: ["prefix", "lang", "min-conf"],
  flags: ["fast"])

func parseOCROptions(_ arguments: [String]) throws -> OCROptions {
  let parsed = try parseCommandLine(arguments, spec: ocrSpec)
  let languages = parsed.string("lang", default: "en-US").split(separator: ",").map(String.init)
  let recognition = RecognitionSettings(languages: languages, fast: parsed.has("fast"),
                                        minimumConfidence: try parsed.double("min-conf", default: 0.3))
  return OCROptions(framesDirectory: parsed.positional[0], outputPath: parsed.positional[1],
                    prefix: parsed.string("prefix", default: ""), recognition: recognition)
}

// MARK: - Which frames are left to read

/// The frame names already present in the output file (a torn last line is cut off first).
func finishedFrames(in outputPath: String) throws -> Set<String> {
  var finished = Set<String>()
  let lines = try readCompleteLines(path: outputPath)
  for (index, line) in lines.enumerated() {
    let record = try parseJSONLine(line, number: index + 1, path: outputPath)
    if let name = record["f"] as? String { finished.insert(name) }
  }
  return finished
}

/// The JPEG frames of this prefix that have not been read yet, in name (time) order.
func framesToRead(_ options: OCROptions, finished: Set<String>) throws -> [String] {
  let allFiles: [String]
  do {
    allFiles = try FileManager.default.contentsOfDirectory(atPath: options.framesDirectory)
  } catch {
    throw ToolFailure(message: "cannot list the frames folder \(options.framesDirectory): " +
                      error.localizedDescription, code: ExitCode.media)
  }
  let wanted = allFiles.filter { $0.hasSuffix(".jpg") && $0.hasPrefix(options.prefix) && !finished.contains($0) }
  return wanted.sorted()
}

// MARK: - Reading

/// A progress line is printed every this many frames.
let progressEveryFrames = 500

/// Collects finished lines from the reading threads and writes them one at a time.
final class SharedLineWriter: @unchecked Sendable {
  private let writer: JSONLineWriter
  private let lock = NSLock()
  private let total: Int
  private let started = Date()
  private var written = 0
  private var firstFailure: Error?

  init(path: String, total: Int) throws {
    writer = try JSONLineWriter(path: path)
    self.total = total
  }

  func write(_ line: JSONValue) {
    lock.lock()
    defer { lock.unlock() }
    do {
      try writer.write(line)
    } catch {
      if firstFailure == nil { firstFailure = error }
      return
    }
    written += 1
    if written % progressEveryFrames == 0 {
      print("ocr: \(written)/\(total), \(Int(Date().timeIntervalSince(started)))s")
      fflush(stdout)
    }
  }

  /// Closes the file and reports a write error, if there was one.
  func finish() throws {
    writer.close()
    if let failure = firstFailure { throw failure }
  }
}

/// The ocr.jsonl line for one frame file. A frame that cannot be read still gets its line, marked
/// with "err" (0.1.0 wrote a line without texts and said nothing), and a message on standard error.
func readFrame(named name: String, options: OCROptions) -> JSONValue {
  let url = URL(fileURLWithPath: options.framesDirectory).appendingPathComponent(name)
  let handler = VNImageRequestHandler(url: url, options: [:])
  do {
    let texts = try recognizeText(with: handler, in: .fullFrame, settings: options.recognition)
    return .object([("f", .string(name)), ("t", .array(texts.map { .array(jsonMembers(of: $0)) }))])
  } catch {
    let problem = "text recognition failed: \(error.localizedDescription)"
    printError("\(name): \(problem)")
    return .object([("f", .string(name)), ("t", .array([])), ("err", .string(problem))])
  }
}

/// Reads all frames, several at a time. (Vision itself works through them one by one, so this is
/// no faster than a simple loop; it is kept as the unchanged 0.1.0 baseline.)
func readFrames(_ names: [String], options: OCROptions) throws {
  let output = try SharedLineWriter(path: options.outputPath, total: names.count)
  DispatchQueue.concurrentPerform(iterations: names.count) { index in
    autoreleasepool {
      output.write(readFrame(named: names[index], options: options))
    }
  }
  try output.finish()
}

// MARK: - Entry point

do {
  let options = try parseOCROptions(Array(CommandLine.arguments.dropFirst()))
  let finished = try finishedFrames(in: options.outputPath)
  let names = try framesToRead(options, finished: finished)
  if names.isEmpty {
    print("ocr: nothing to do (\(finished.count) frames already read)")
  } else {
    let started = Date()
    try readFrames(names, options: options)
    print("ocr: read \(names.count) frames in " + String(format: "%.1f", Date().timeIntervalSince(started)) + "s")
  }
} catch {
  fail(with: error)
}
