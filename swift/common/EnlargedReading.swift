// Reading a small box a second time, enlarged.
//
// Vision finds text by looking at the whole picture at a limited size, so one small digit on its
// own (a badge with a "3") is often not found on a full frame although it is perfectly sharp.
// Cropped and enlarged, the same digit is read. What was measured on badges of two recordings and
// on drawn badges in five typefaces (245 boxes, 75 of them without a number) set the rules here:
//  1. The size of the enlarged picture decides, not the factor, so the crop is brought to a fixed
//     height. No single size finds every digit, so there are several views of the crop.
//  2. One view alone can see a digit in a picture (a "6" in a small padlock). A text counts only
//     when two views agree on it; that kept every real digit and left no false one.
//  3. A lone digit is sometimes read upside down (a 6 as "9") or sideways (a 2 as "N"). Vision
//     tells the direction of the text, so these are turned back or left out, never believed.
// Not covered: a "0" on its own is mostly not found at any size or margin. It stays unread.
import Foundation
import CoreGraphics
import CoreVideo
import Vision

/// One way of showing the crop to Vision.
struct EnlargedView {
  /// How much is shown around the box, as a share of its longer side.
  let marginShare: Double
  /// The crop is scaled to this height in pixels.
  let height: Int
  /// True to put the crop in the middle of a plain area twice as wide and high.
  let bordered: Bool
}

/// The views in the order they are tried, best first.
let enlargedViews = [EnlargedView(marginShare: 0.15, height: 400, bordered: false),
                     EnlargedView(marginShare: 0, height: 400, bordered: false),
                     EnlargedView(marginShare: 0, height: 320, bordered: true),
                     EnlargedView(marginShare: 0.3, height: 400, bordered: false),
                     EnlargedView(marginShare: 0, height: 200, bordered: true)]
/// This many views must return the same text.
let enlargedAgreement = 2
/// An enlarged picture is never made wider than this (a long, flat box is enlarged less).
let enlargedMaximumWidth = 1600
/// A text that ends closer than this to the edge of the crop (share of its size) may be cut off.
let enlargedEdgeShare = 0.01

/// A text read from an enlarged box; positions are fractions of the full displayed frame.
struct EnlargedText {
  let text: RecognizedText
  /// The text touches the edge of the crop, so part of it may be missing.
  let clipped: Bool
}

/// How many quarter turns away from upright a text was read (0 = upright, 2 = upside down).
func quarterTurns(of direction: CGVector, width: Int, height: Int) -> Int {
  let right = Double(direction.dx) * Double(width)
  let up = Double(direction.dy) * Double(height)
  if abs(right) >= abs(up) { return right >= 0 ? 0 : 2 }
  return up > 0 ? 1 : 3
}

/// What an enlarged text really says: itself when it was read upright, the digit seen the right way
/// up when a single digit was read upside down, and nil for every other turned text.
func uprightText(_ string: String, quarterTurns turns: Int) -> String? {
  if turns == 0 { return string }
  guard turns == 2 else { return nil }
  return ["0": "0", "O": "0", "6": "9", "8": "8", "9": "6"][string]
}

/// The box with its margin, in whole pixels of the displayed frame.
func enlargedRect(for box: NormalizedBox, marginShare: Double, frameWidth: Int, frameHeight: Int) -> PixelRect {
  let rect = pixelRect(for: box, frameWidth: frameWidth, frameHeight: frameHeight)
  let margin = Int(Double(max(rect.width, rect.height)) * marginShare)
  let left = max(0, rect.left - margin)
  let top = max(0, rect.top - margin)
  return PixelRect(left: left, top: top, width: min(frameWidth, rect.right + margin) - left,
                   height: min(frameHeight, rect.bottom + margin) - top)
}

/// Reads the texts whose centre lies in `box`, enlarged: the first ones that two views agree on.
func readEnlarged(_ buffer: CVPixelBuffer, rotation: Rotation, box: NormalizedBox,
                  settings: RecognitionSettings) throws -> [EnlargedText] {
  let size = rotation.displaySize(storedWidth: CVPixelBufferGetWidth(buffer),
                                  storedHeight: CVPixelBufferGetHeight(buffer))
  var readings: [[EnlargedText]] = []
  for (number, view) in enlargedViews.enumerated() {
    let rect = enlargedRect(for: box, marginShare: view.marginShare, frameWidth: size.width, frameHeight: size.height)
    guard rect.width > 0, rect.height > 0 else { return [] }
    let crop = try makeImage(from: buffer, rotation: rotation, displayRect: rect)
    let area = normalizedBox(for: rect, frameWidth: size.width, frameHeight: size.height)
    let texts = try readView(view, of: crop, area: area, settings: settings).filter { found in
      let centreX = found.text.x + found.text.width / 2
      let centreY = found.text.y + found.text.height / 2
      return centreX >= box.x1 && centreX <= box.x2 && centreY >= box.y1 && centreY <= box.y2
    }
    if !texts.isEmpty {
      readings.append(texts)
      if let agreed = agreedReading(readings) { return agreed }
    }
    // Too few views are left for an agreement.
    if readings.count + enlargedViews.count - number - 1 < enlargedAgreement { return [] }
  }
  return []
}

/// The reading that enough views share, or nil. A view with more margin sees a text whole that
/// another view cuts, so an unclipped version is preferred.
func agreedReading(_ readings: [[EnlargedText]]) -> [EnlargedText]? {
  for reading in readings {
    let same = readings.filter { $0.map { $0.text.string } == reading.map { $0.text.string } }
    if same.count >= enlargedAgreement {
      return same.first { texts in !texts.contains { $0.clipped } } ?? reading
    }
  }
  return nil
}

/// One view of the crop, which shows `area` of the frame.
private func readView(_ view: EnlargedView, of crop: CGImage, area: NormalizedBox,
                      settings: RecognitionSettings) throws -> [EnlargedText] {
  let scale = min(Double(view.height) / Double(crop.height), Double(enlargedMaximumWidth) / Double(crop.width))
  let width = max(1, Int((Double(crop.width) * scale).rounded()))
  let height = max(1, Int((Double(crop.height) * scale).rounded()))
  let left = view.bordered ? width / 2 : 0
  let top = view.bordered ? height / 2 : 0
  let fullWidth = view.bordered ? 2 * width : width
  let fullHeight = view.bordered ? 2 * height : height
  guard let space = crop.colorSpace,
        let context = CGContext(data: nil, width: fullWidth, height: fullHeight, bitsPerComponent: 8, bytesPerRow: 0,
                                space: space, bitmapInfo: crop.bitmapInfo.rawValue) else {
    throw ToolFailure(message: "cannot enlarge a part of a frame.", code: ExitCode.media)
  }
  if view.bordered, let colour = edgeColour(of: crop, space: space) {
    context.setFillColor(colour)
    context.fill(CGRect(x: 0, y: 0, width: fullWidth, height: fullHeight))
  }
  context.interpolationQuality = .high
  // Core Graphics counts from the bottom, and the border is the same above and below.
  context.draw(crop, in: CGRect(x: left, y: fullHeight - top - height, width: width, height: height))
  guard let picture = context.makeImage() else {
    throw ToolFailure(message: "cannot enlarge a part of a frame.", code: ExitCode.media)
  }
  let handler = VNImageRequestHandler(cgImage: picture, options: [:])
  return try recognizeText(with: handler, in: .fullFrame, settings: settings).compactMap { found in
    let turns = quarterTurns(of: found.direction, width: fullWidth, height: fullHeight)
    guard let string = uprightText(found.string, quarterTurns: turns) else { return nil }
    // From the picture to the crop, then from the crop to the frame.
    let x1 = (found.x * Double(fullWidth) - Double(left)) / Double(width)
    let y1 = (found.y * Double(fullHeight) - Double(top)) / Double(height)
    let x2 = x1 + found.width * Double(fullWidth) / Double(width)
    let y2 = y1 + found.height * Double(fullHeight) / Double(height)
    let areaWidth = area.x2 - area.x1
    let areaHeight = area.y2 - area.y1
    let text = RecognizedText(string: string, x: area.x1 + x1 * areaWidth, y: area.y1 + y1 * areaHeight,
                              width: (x2 - x1) * areaWidth, height: (y2 - y1) * areaHeight,
                              confidence: found.confidence, direction: found.direction)
    let clipped = (area.x1 > 0 && x1 < enlargedEdgeShare) || (area.x2 < 1 && x2 > 1 - enlargedEdgeShare)
      || (area.y1 > 0 && y1 < enlargedEdgeShare) || (area.y2 < 1 && y2 > 1 - enlargedEdgeShare)
    return EnlargedText(text: text, clipped: clipped)
  }
}

/// The middle colour (by brightness) of the crop's top and bottom rows, for the plain border.
private func edgeColour(of crop: CGImage, space: CGColorSpace) -> CGColor? {
  guard let data = crop.dataProvider?.data, let bytes = CFDataGetBytePtr(data) else { return nil }
  var pixels: [(blue: Int, green: Int, red: Int)] = []
  for row in [0, crop.height - 1] {
    for column in 0..<crop.width {
      let offset = row * crop.bytesPerRow + column * 4
      pixels.append((Int(bytes[offset]), Int(bytes[offset + 1]), Int(bytes[offset + 2])))
    }
  }
  pixels.sort { $0.blue + $0.green + $0.red < $1.blue + $1.green + $1.red }
  let middle = pixels[pixels.count / 2]
  return CGColor(colorSpace: space, components: [middle.red, middle.green, middle.blue].map { CGFloat($0) / 255 } + [1])
}
