// Recordings that are stored sideways.
//
// A video track stores its pictures in one orientation and carries a "preferred transform" that
// says how to turn them for display. GameDecon always works in display space: boxes, text positions
// and reported sizes describe the picture the way the player saw it. Vision is told the
// orientation; code that touches pixels maps display rectangles into the stored picture itself.
import Foundation
import CoreGraphics
import CoreImage
import ImageIO

/// How far the stored picture must be turned clockwise to be shown upright.
enum Rotation: Int {
  case none = 0
  case clockwise90 = 90
  case upsideDown = 180
  case clockwise270 = 270

  /// Reads the rotation out of a track's preferred transform (a rotation by a multiple of 90 degrees).
  init(preferredTransform transform: CGAffineTransform) {
    let degrees = Int((atan2(Double(transform.b), Double(transform.a)) * 180 / Double.pi).rounded())
    self = Rotation(rawValue: ((degrees % 360) + 360) % 360) ?? .none
  }

  /// The orientation Vision needs so that it reads the stored picture upright and reports
  /// positions in display space (measured on stored-sideways test videos, see the review notes).
  var visionOrientation: CGImagePropertyOrientation {
    switch self {
    case .none: return .up
    case .clockwise90: return .right
    case .upsideDown: return .down
    case .clockwise270: return .left
    }
  }

  /// True when width and height swap between the stored and the displayed picture.
  var swapsSides: Bool {
    return self == .clockwise90 || self == .clockwise270
  }

  /// The displayed size of a stored picture.
  func displaySize(storedWidth: Int, storedHeight: Int) -> (width: Int, height: Int) {
    return swapsSides ? (storedHeight, storedWidth) : (storedWidth, storedHeight)
  }

  /// Where the displayed pixel (x, y) lies in the stored picture.
  func storedPoint(displayX x: Int, displayY y: Int, displayWidth: Int, displayHeight: Int) -> (x: Int, y: Int) {
    switch self {
    case .none: return (x, y)
    case .clockwise90: return (y, displayWidth - 1 - x)
    case .upsideDown: return (displayWidth - 1 - x, displayHeight - 1 - y)
    case .clockwise270: return (displayHeight - 1 - y, x)
    }
  }

  /// The rectangle of the stored picture that shows the given rectangle of the displayed picture.
  func storedRect(forDisplayRect rect: PixelRect, displayWidth: Int, displayHeight: Int) -> PixelRect {
    switch self {
    case .none:
      return rect
    case .clockwise90:
      return PixelRect(left: rect.top, top: displayWidth - rect.right, width: rect.height, height: rect.width)
    case .upsideDown:
      return PixelRect(left: displayWidth - rect.right, top: displayHeight - rect.bottom,
                       width: rect.width, height: rect.height)
    case .clockwise270:
      return PixelRect(left: displayHeight - rect.bottom, top: rect.left, width: rect.height, height: rect.width)
    }
  }
}

/// Turns a decoded picture upright in Core Image. The preferred transform is defined for a
/// top-left origin while Core Image has its origin at the bottom-left, so the two off-diagonal
/// terms change sign; using the numbers unchanged (as GameDecon 0.1.0 did) turns sideways
/// recordings upside down. The result is moved back to the origin.
func uprightImage(_ image: CIImage, preferredTransform transform: CGAffineTransform) -> CIImage {
  if transform.isIdentity { return image }
  let rotation = CGAffineTransform(a: transform.a, b: -transform.b, c: -transform.c, d: transform.d, tx: 0, ty: 0)
  let rotated = image.transformed(by: rotation)
  return rotated.transformed(by: CGAffineTransform(translationX: -rotated.extent.minX, y: -rotated.extent.minY))
}
