// Decoded frames in presentation order, and where a reader has to start to get them right.
//
// scan and grab both walk through stored frames with these helpers, so a frame name always
// stands for the same pixels in both tools.
import Foundation
import AVFoundation
import CoreMedia

/// One decoded frame as stored in the video.
struct StoredFrame {
  /// nil when the frame could not be decoded.
  let pixels: CVPixelBuffer?
  let time: CMTime
  /// Position in the decoding order of this run; tells two frames apart.
  let serial: Int
}

/// A reader that starts after the beginning of the video delivers, as its first frame, the frame
/// on screen at its start time stamped with that start time instead of its own. Readers therefore
/// start this long before the first frame they need, so that frame arrives with its true time.
let prerollMilliseconds = 1000

/// The time at which reading must start so that everything from `milliseconds` on is exact.
func prerollStart(before milliseconds: Int, source: VideoSource) -> CMTime {
  // Start inside the video track even when the wanted time lies after its end (the sound of a
  // recording can run a little longer than its picture): the last frame is then still delivered.
  let anchor = min(milliseconds, frameMilliseconds(source.videoEnd))
  return CMTime(value: CMTimeValue(max(0, anchor - prerollMilliseconds)), timescale: 1000)
}

/// Calls `body` for every wanted time (whole milliseconds, rising) with the stored frame on screen
/// at that time, or nil when the video shows nothing yet. After the last stored frame, that frame
/// stays on screen.
func forEachFrame(onScreenAt times: [Int], source: VideoSource, decodedWidth: Int, decodedHeight: Int,
                  _ body: (Int, StoredFrame?) throws -> Void) throws {
  guard let first = times.first else { return }
  let frames = try makeFrameReader(source, from: prerollStart(before: first, source: source),
                                   decodedWidth: decodedWidth, decodedHeight: decodedHeight)
  // Reading stops at the last wanted frame, not at the end of the video. A reader that is left
  // like that keeps its decoder and its decoded frames in memory until the tool ends: with
  // hundreds of readers for a long recording that is many gigabytes.
  defer { frames.reader.cancelReading() }
  var next = 0
  var onScreen: StoredFrame?
  try forEachStoredFrame(frames) { frame in
    // Every wanted time before this frame appears shows the frame before it. A frame is on
    // screen at a time when its own time is not later than that plus half a millisecond.
    while next < times.count, frameRequestTime(milliseconds: times[next]) < frame.time {
      try body(times[next], onScreen)
      next += 1
    }
    onScreen = frame
    return next < times.count
  }
  while next < times.count {
    try body(times[next], onScreen)
    next += 1
  }
}

/// Calls `body` for every decoded frame in presentation order until it returns false or the video
/// ends.
func forEachStoredFrame(_ frames: FrameReader, _ body: (StoredFrame) throws -> Bool) throws {
  var serial = 0
  while true {
    let outcome: Bool? = try autoreleasepool {
      guard let sample = frames.output.copyNextSampleBuffer() else { return nil }
      let time = CMSampleBufferGetPresentationTimeStamp(sample)
      // A buffer without a time cannot be placed on the timeline; decoders use them as markers.
      guard time.isNumeric else { return true }
      serial += 1
      return try body(StoredFrame(pixels: CMSampleBufferGetImageBuffer(sample), time: time, serial: serial))
    }
    guard let wantsMore = outcome else {
      try frames.checkCompleted()
      return
    }
    if !wantsMore { return }
  }
}
