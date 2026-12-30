// Boxes and pixel rectangles.
//
// `grab --box` describes an area as fractions of the displayed frame (0-1, origin at the top-left),
// like the boxes of answers.json.
import Foundation

/// An area of the displayed frame as fractions: x1, y1 is the top-left corner, x2, y2 the bottom-right.
struct NormalizedBox: Equatable {
  let x1: Double
  let y1: Double
  let x2: Double
  let y2: Double

  /// True when the box lies inside the frame and has a positive width and height.
  var isValid: Bool {
    return x1 >= 0 && y1 >= 0 && x2 <= 1 && y2 <= 1 && x1 < x2 && y1 < y2
  }
}

/// A rectangle in whole pixels, origin at the top-left.
struct PixelRect: Equatable {
  let left: Int
  let top: Int
  let width: Int
  let height: Int
}

/// Reads "x1,y1,x2,y2" (fractions of the frame). Returns nil when the text is not a valid box.
func parseBox(_ text: String) -> NormalizedBox? {
  let parts = text.split(separator: ",", omittingEmptySubsequences: false)
  let numbers = parts.compactMap { Double($0.trimmingCharacters(in: .whitespaces)) }
  guard parts.count == 4, numbers.count == 4 else { return nil }
  let box = NormalizedBox(x1: numbers[0], y1: numbers[1], x2: numbers[2], y2: numbers[3])
  return box.isValid ? box : nil
}

/// The box-to-pixel rule: the left and top edges are rounded down, the right and bottom edges are
/// rounded up, and the result is clamped to the frame. A box therefore never loses a pixel it touches.
func pixelRect(for box: NormalizedBox, frameWidth: Int, frameHeight: Int) -> PixelRect {
  let left = clamp(Int((box.x1 * Double(frameWidth)).rounded(.down)), to: 0...frameWidth)
  let top = clamp(Int((box.y1 * Double(frameHeight)).rounded(.down)), to: 0...frameHeight)
  let right = clamp(Int((box.x2 * Double(frameWidth)).rounded(.up)), to: left...frameWidth)
  let bottom = clamp(Int((box.y2 * Double(frameHeight)).rounded(.up)), to: top...frameHeight)
  return PixelRect(left: left, top: top, width: right - left, height: bottom - top)
}

func clamp(_ value: Int, to range: ClosedRange<Int>) -> Int {
  return min(max(value, range.lowerBound), range.upperBound)
}
