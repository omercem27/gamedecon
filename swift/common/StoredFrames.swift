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

/// Calls `body` for every decoded frame in presentation order until it returns false or the video
/// ends. Returns true when the video ended.
func forEachStoredFrame(_ frames: FrameReader, _ body: (StoredFrame) throws -> Bool) throws -> Bool {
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
      return true
    }
    if !wantsMore { return false }
  }
}
