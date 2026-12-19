// clip: cut short clips out of recordings without re-encoding them.
//
// usage: clip <out.mp4> --segment <video>:<start_ms>:<end_ms> [--segment ...]
//        clip --list FILE
//
// A clip is one or more segments joined in order (an attempt can start in one recording file and
// end in the next). The list file has one clip per line:
//   out.mp4<TAB>video:start_ms:end_ms[<TAB>video:start_ms:end_ms ...]
// Segments are read from the right, because a path may itself contain ":".
//
// Times follow the frame naming rule: a cut at `ms` is placed half a millisecond later, so the clip
// starts with the frame named start_ms and still shows the frame named end_ms.
//
// Every clip is built as an AVMutableComposition and written with the passthrough export preset,
// so the video samples are copied, not re-encoded. Because a copy can only start on a key frame,
// the file may hold up to one key-frame interval of hidden lead-in before its first visible frame;
// QuickTime Player, Quick Look and Safari skip it.
//
// Clips that already exist are kept. Each clip is written to a temporary file and renamed. A
// missing source or a start past the end fails that clip (no file is left behind) and the exit code
// is 3 after the remaining clips are done. An end past the end of the video is cut to the video's
// length and reported. For every clip written, one line "<out>\t<duration_ms>\t<bytes>" is printed.
import Foundation
import AVFoundation

let clipSpec = CommandLineSpec(
  usage: "clip <out.mp4> --segment <video>:<start_ms>:<end_ms> [--segment ...]  |  clip --list FILE",
  positionalCount: 0...1,
  valueOptions: ["segment", "list"],
  flags: [])

struct Segment {
  let path: String
  let startMilliseconds: Int
  let endMilliseconds: Int
}

struct ClipRequest {
  let output: URL
  let segments: [Segment]
}

/// Reads "path:start:end" from the right.
func parseSegment(_ text: String) -> Segment? {
  let parts = text.split(separator: ":", omittingEmptySubsequences: false)
  guard parts.count >= 3,
        let start = Int(parts[parts.count - 2]), let end = Int(parts[parts.count - 1]),
        start >= 0, end > start else { return nil }
  let path = parts[0..<(parts.count - 2)].joined(separator: ":")
  guard !path.isEmpty else { return nil }
  return Segment(path: path, startMilliseconds: start, endMilliseconds: end)
}

func parseRequest(output: String, segmentTexts: [String], parsed: ParsedArguments) throws -> ClipRequest {
  var segments: [Segment] = []
  for text in segmentTexts {
    guard let segment = parseSegment(text) else {
      throw parsed.usageError("cannot understand the segment \"\(text)\"; expected <video>:<start_ms>:<end_ms> " +
                              "with start before end")
    }
    segments.append(segment)
  }
  guard !segments.isEmpty else { throw parsed.usageError("\(output) needs at least one segment") }
  return ClipRequest(output: URL(fileURLWithPath: output), segments: segments)
}

func parseClipRequests(_ arguments: [String]) throws -> [ClipRequest] {
  let parsed = try parseCommandLine(arguments, spec: clipSpec)
  if let listPath = parsed.string("list") {
    guard parsed.positional.isEmpty, parsed.strings("segment").isEmpty else {
      throw parsed.usageError("use either --list or an output file with --segment, not both")
    }
    guard let content = try? String(contentsOfFile: listPath, encoding: .utf8) else {
      throw parsed.usageError("cannot read the list file \(listPath)")
    }
    var requests: [ClipRequest] = []
    for line in content.split(whereSeparator: { $0.isNewline }) where !line.trimmingCharacters(in: .whitespaces).isEmpty {
      let fields = line.split(separator: "\t").map(String.init)
      requests.append(try parseRequest(output: fields[0], segmentTexts: Array(fields.dropFirst()), parsed: parsed))
    }
    return requests
  }
  guard parsed.positional.count == 1 else { throw parsed.usageError("give the output file, or --list FILE") }
  return [try parseRequest(output: parsed.positional[0], segmentTexts: parsed.strings("segment"), parsed: parsed)]
}

// MARK: - Building one clip

/// A cut time for a frame name's milliseconds (the shared frame time rule).
func cutTime(_ milliseconds: Int) -> CMTime {
  return frameRequestTime(milliseconds: milliseconds)
}

/// Adds one segment to the composition at `cursor` and returns the length that was added.
func appendSegment(_ segment: Segment, to composition: AVMutableComposition, at cursor: CMTime,
                   tracks: inout [AVMediaType: AVMutableCompositionTrack], notes: inout [String]) async throws -> CMTime {
  let asset = try openAsset(path: segment.path)
  let duration: CMTime
  do {
    duration = try await asset.load(.duration)
  } catch {
    throw ToolFailure(message: "cannot open \(segment.path): \(error.localizedDescription)", code: ExitCode.media)
  }
  let durationMilliseconds = frameMilliseconds(duration)
  guard segment.startMilliseconds < durationMilliseconds else {
    throw ToolFailure(message: "the segment starts at \(segment.startMilliseconds) ms, after the end of " +
                      "\(segment.path) (\(durationMilliseconds) ms)", code: ExitCode.media)
  }
  var end = cutTime(segment.endMilliseconds)
  if end > duration {
    end = duration
    notes.append("shortened to the end of \(segment.path) at \(durationMilliseconds) ms")
  }
  let range = CMTimeRange(start: cutTime(segment.startMilliseconds), end: end)
  for mediaType in [AVMediaType.video, AVMediaType.audio] {
    guard let source = try await asset.loadTracks(withMediaType: mediaType).first else { continue }
    if tracks[mediaType] == nil {
      guard let track = composition.addMutableTrack(withMediaType: mediaType,
                                                    preferredTrackID: kCMPersistentTrackID_Invalid) else {
        throw ToolFailure(message: "cannot prepare the clip's \(mediaType.rawValue) track", code: ExitCode.media)
      }
      if mediaType == .video { track.preferredTransform = try await source.load(.preferredTransform) }
      tracks[mediaType] = track
    }
    try tracks[mediaType]?.insertTimeRange(range, of: source, at: cursor)
  }
  return range.duration
}

/// The temporary file a clip is exported to. It keeps the .mp4 extension, which the exporter wants.
func temporaryURL(for output: URL) -> URL {
  return output.deletingLastPathComponent().appendingPathComponent("." + output.lastPathComponent + ".tmp.mp4")
}

func makeClip(_ request: ClipRequest) async throws {
  let output = request.output
  if FileManager.default.fileExists(atPath: output.path) { return }
  try FileManager.default.createDirectory(at: output.deletingLastPathComponent(), withIntermediateDirectories: true)
  let composition = AVMutableComposition()
  var tracks: [AVMediaType: AVMutableCompositionTrack] = [:]
  var notes: [String] = []
  var cursor = CMTime.zero
  for segment in request.segments {
    cursor = cursor + (try await appendSegment(segment, to: composition, at: cursor, tracks: &tracks, notes: &notes))
  }
  guard let session = AVAssetExportSession(asset: composition, presetName: AVAssetExportPresetPassthrough) else {
    throw ToolFailure(message: "passthrough export is not available for \(output.lastPathComponent)", code: ExitCode.media)
  }
  let temporary = temporaryURL(for: output)
  try? FileManager.default.removeItem(at: temporary)
  do {
    try await session.export(to: temporary, as: .mp4)
  } catch {
    try? FileManager.default.removeItem(at: temporary)
    throw ToolFailure(message: "cannot write \(output.path): \(error.localizedDescription)", code: ExitCode.media)
  }
  try moveIntoPlace(temporary: temporary, final: output)
  let bytes = (try? FileManager.default.attributesOfItem(atPath: output.path)[.size] as? Int) ?? 0
  print("\(output.path)\t\(frameMilliseconds(cursor))\t\(bytes)")
  for note in notes { print("\(output.path): \(note)") }
}

// MARK: - Entry point

do {
  let requests = try parseClipRequests(Array(CommandLine.arguments.dropFirst()))
  var failures = 0
  for request in requests {
    do {
      try await makeClip(request)
    } catch let failure as ToolFailure {
      printError("\(request.output.lastPathComponent): \(failure.message)")
      failures += 1
    }
  }
  if failures > 0 { exit(ExitCode.media) }
} catch {
  fail(with: error)
}
