// Opening a video and reading its frames in order.
//
// Asset properties are loaded with the current async AVFoundation calls, which throw for a missing
// or damaged file. Everything is loaded once, up front, into a plain `VideoSource`; the tools then
// do their work in ordinary synchronous functions.
import Foundation
import AVFoundation

/// A video opened for reading, with the facts the tools need about it.
struct VideoSource {
  let path: String
  let asset: AVURLAsset
  let track: AVAssetTrack
  let duration: CMTime
  /// Size of the pictures as stored in the file.
  let storedWidth: Int
  let storedHeight: Int
  /// How the stored pictures are turned for display.
  let preferredTransform: CGAffineTransform
  let rotation: Rotation
  /// Average frames per second. Screen recordings store frames only when the screen changes, so
  /// this is a description of the file, never something to compute frame times from.
  let nominalFramesPerSecond: Double
  /// Where the video track ends. The file can be a little longer (its sound may run on).
  let videoEnd: CMTime
  /// When the recording started, and where that date comes from ("metadata" or "file").
  let recorded: Date
  let recordedSource: String

  var durationMilliseconds: Int { return frameMilliseconds(duration) }

  /// Size of the picture as the player saw it.
  var displayWidth: Int { return rotation.displaySize(storedWidth: storedWidth, storedHeight: storedHeight).width }
  var displayHeight: Int { return rotation.displaySize(storedWidth: storedWidth, storedHeight: storedHeight).height }
}

/// Opens a media file, or says plainly that it is not there.
func openAsset(path: String) throws -> AVURLAsset {
  guard FileManager.default.fileExists(atPath: path) else {
    throw ToolFailure(message: "cannot find the video \(path). Check the path and try again.", code: ExitCode.media)
  }
  return AVURLAsset(url: URL(fileURLWithPath: path))
}

/// Opens a video and loads what the tools need to know about it.
func loadVideoSource(path: String) async throws -> VideoSource {
  let asset = try openAsset(path: path)
  do {
    guard let track = try await asset.loadTracks(withMediaType: .video).first else {
      throw ToolFailure(message: "\(path) has no video track, so there are no frames to read.", code: ExitCode.media)
    }
    let duration = try await asset.load(.duration)
    let (size, transform, frameRate) = try await track.load(.naturalSize, .preferredTransform, .nominalFrameRate)
    let trackRange = try await track.load(.timeRange)
    let (recorded, recordedSource) = try await loadRecordingStart(asset: asset, path: path, duration: duration)
    return VideoSource(path: path, asset: asset, track: track, duration: duration,
                       storedWidth: Int(size.width.rounded()), storedHeight: Int(size.height.rounded()),
                       preferredTransform: transform, rotation: Rotation(preferredTransform: transform),
                       nominalFramesPerSecond: Double(frameRate), videoEnd: trackRange.end,
                       recorded: recorded, recordedSource: recordedSource)
  } catch let failure as ToolFailure {
    throw failure
  } catch {
    throw ToolFailure(message: "cannot open the video \(path) (\(error.localizedDescription)). " +
                      "The file may be damaged or not a video.", code: ExitCode.media)
  }
}

/// When the recording started: the creation date stored in the file ("metadata"), or else the
/// file's modification date minus the duration ("file"), which is right for a file that was saved
/// when the recording stopped and not edited since.
private func loadRecordingStart(asset: AVURLAsset, path: String, duration: CMTime) async throws -> (Date, String) {
  if let item = try await asset.load(.creationDate), let date = try await item.load(.dateValue) {
    return (date, "metadata")
  }
  let attributes = try FileManager.default.attributesOfItem(atPath: path)
  let modified = attributes[.modificationDate] as? Date ?? Date()
  return (modified.addingTimeInterval(-duration.seconds), "file")
}

/// A started reader that delivers decoded frames (32BGRA) in presentation order.
struct FrameReader {
  let reader: AVAssetReader
  let output: AVAssetReaderTrackOutput
  let videoPath: String

  /// Call after the last frame: a reader that stopped because of an error (and not because the
  /// video ended) must not be mistaken for a short video.
  func checkCompleted() throws {
    if reader.status == .failed {
      let reason = reader.error?.localizedDescription ?? "unknown error"
      throw ToolFailure(message: "reading \(videoPath) stopped early (\(reason)). The file may be damaged.",
                        code: ExitCode.media)
    }
  }
}

/// Starts reading frames from `start` to `end`. `decodedWidth` x `decodedHeight` is the size of the
/// stored picture the decoder should deliver; a size smaller than the stored one makes the
/// (hardware) decoder scale, which is far cheaper than scaling afterwards.
///
/// Note for callers that start after 0: the first frame delivered is the one on screen at `start`,
/// stamped with `start` instead of its own presentation time. Later frames carry their true times.
func makeFrameReader(_ source: VideoSource, from start: CMTime, to end: CMTime,
                     decodedWidth: Int, decodedHeight: Int) throws -> FrameReader {
  var settings: [String: Any] = [kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32BGRA]
  if decodedWidth != source.storedWidth || decodedHeight != source.storedHeight {
    settings[kCVPixelBufferWidthKey as String] = decodedWidth
    settings[kCVPixelBufferHeightKey as String] = decodedHeight
  }
  let reader: AVAssetReader
  do {
    reader = try AVAssetReader(asset: source.asset)
  } catch {
    throw ToolFailure(message: "cannot read \(source.path): \(error.localizedDescription)", code: ExitCode.media)
  }
  let output = AVAssetReaderTrackOutput(track: source.track, outputSettings: settings)
  output.alwaysCopiesSampleData = false
  reader.add(output)
  reader.timeRange = CMTimeRange(start: start, end: end)
  guard reader.startReading() else {
    let reason = reader.error?.localizedDescription ?? "unknown error"
    throw ToolFailure(message: "cannot start reading \(source.path): \(reason)", code: ExitCode.media)
  }
  return FrameReader(reader: reader, output: output, videoPath: source.path)
}

/// The stored size the decoder should deliver so that the displayed picture is `displayWidth`
/// pixels wide (0 or anything not smaller than the original = original size). Sides are rounded to
/// even numbers, as video decoders expect.
func decodedSize(of source: VideoSource, forDisplayWidth displayWidth: Int) -> (width: Int, height: Int) {
  guard displayWidth > 0, displayWidth < source.displayWidth else {
    return (source.storedWidth, source.storedHeight)
  }
  let scale = Double(displayWidth) / Double(source.displayWidth)
  let width = Int((Double(source.storedWidth) * scale / 2).rounded()) * 2
  let height = Int((Double(source.storedHeight) * scale / 2).rounded()) * 2
  return (max(2, width), max(2, height))
}
