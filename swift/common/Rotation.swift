// Recordings that are stored sideways.
//
// A video track stores its pictures in one orientation and carries a "preferred transform" that
// says how to turn them for display. GameDecon always works in display space: boxes, text positions
// and reported sizes describe the picture the way the player saw it. Vision is told the
// orientation; code that touches pixels maps display positions into the stored picture itself.
import Foundation
import CoreGraphics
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
  /// positions in display space (measured on stored-sideways test videos).
  var visionOrientation: CGImagePropertyOrientation {
    switch self {
    case .none: return .up
    case .clockwise90: return .right
    case .upsideDown: return .down
    case .clockwise270: return .left
    }
  }

  /// The displayed size of a stored picture.
  func displaySize(storedWidth: Int, storedHeight: Int) -> (width: Int, height: Int) {
    let sideways = self == .clockwise90 || self == .clockwise270
    return sideways ? (storedHeight, storedWidth) : (storedWidth, storedHeight)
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
}
