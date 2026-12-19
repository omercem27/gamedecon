// Frame names, frame times and the sampling grid.
//
// A frame name `<prefix>_<ms, 8 digits>` identifies the stored frame with the largest presentation
// time that is not later than ms + 0.5 ms. scan writes such names, grab and clip turn them back
// into times, and all of them use the helpers below so they always mean the same frame.
import Foundation
import CoreMedia

/// The time to ask the video for when a frame is named by `milliseconds`: half a millisecond later,
/// written exactly in microseconds. Asking at exactly the millisecond returns the frame before
/// whenever the name was rounded down from the real presentation time.
func frameRequestTime(milliseconds: Int) -> CMTime {
  return CMTime(value: CMTimeValue(milliseconds) * 1000 + 500, timescale: 1_000_000)
}

/// A presentation time as whole milliseconds, rounded to the nearest.
func frameMilliseconds(_ time: CMTime) -> Int {
  return Int((time.seconds * 1000).rounded())
}

/// The name of the frame at `milliseconds` of the video called `prefix` (v1, v2, ...).
func frameName(prefix: String, milliseconds: Int) -> String {
  return String(format: "%@_%08d", prefix, milliseconds)
}

/// The milliseconds in a frame file name such as "v1_00012500.jpg", or nil when the name does not
/// belong to this prefix. The prefix itself may contain underscores.
func frameMilliseconds(inFileName fileName: String, prefix: String) -> Int? {
  let stem = fileName.split(separator: ".", maxSplits: 1, omittingEmptySubsequences: false).first.map(String.init) ?? ""
  guard stem.hasPrefix(prefix + "_") else { return nil }
  let digits = stem.dropFirst(prefix.count + 1)
  guard !digits.isEmpty, digits.allSatisfy({ $0.isASCII && $0.isNumber }) else { return nil }
  return Int(digits)
}

/// The evenly spaced instants at which scan samples a video: instant k lies at round(k * 1000 / fps)
/// milliseconds (halves round up), anchored at the start of the video. Because the grid never moves,
/// a slice or a resumed scan writes exactly the names an uninterrupted scan writes.
/// `gamedecon/tools.py` computes the same instants to plan slices.
struct SamplingGrid {
  let framesPerSecond: Double

  /// The time of instant `index` in milliseconds.
  func instant(_ index: Int) -> Int {
    return Int((Double(index) * 1000 / framesPerSecond + 0.5).rounded(.down))
  }

  /// The index of the first instant at or after `milliseconds`.
  func firstIndex(atOrAfter milliseconds: Int) -> Int {
    var index = max(0, Int((Double(milliseconds) * framesPerSecond / 1000).rounded(.down)) - 1)
    while instant(index) < milliseconds { index += 1 }
    return index
  }

  /// The index of the instant that lies exactly at `milliseconds`, or nil when there is none.
  func index(ofInstantAt milliseconds: Int) -> Int? {
    let index = firstIndex(atOrAfter: milliseconds)
    return instant(index) == milliseconds ? index : nil
  }
}
