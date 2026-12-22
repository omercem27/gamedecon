// The one place where GameDecon writes image files (scan --save-frames, grab).
//
// Images are written with ImageIO and keep the pixel values the video decoder produced: there is
// no colour conversion on the way to the file. The Python side compares colours and matches icons
// on the stored values, so every image it sees must come through this writer.
import Foundation
import CoreGraphics
import CoreVideo
import ImageIO
import UniformTypeIdentifiers

/// The image formats the tools can write, named by their file extension.
enum ImageFormat: String {
  case jpeg = "jpg"
  case png = "png"

  fileprivate var typeIdentifier: CFString {
    switch self {
    case .jpeg: return UTType.jpeg.identifier as CFString
    case .png: return UTType.png.identifier as CFString
    }
  }
}

/// Moves a finished temporary file to its final name in one step, replacing an older file.
/// Readers therefore never see a half-written file.
func moveIntoPlace(temporary: URL, final: URL) throws {
  guard rename(temporary.path, final.path) == 0 else {
    let reason = String(cString: strerror(errno))
    try? FileManager.default.removeItem(at: temporary)
    throw ToolFailure(message: "cannot write \(final.path): \(reason)", code: ExitCode.media)
  }
}

/// Writes the image to `url` (first to `<url>.tmp`, then renamed). `quality` (0-1) applies to JPEG only.
func writeImageFile(_ image: CGImage, to url: URL, format: ImageFormat, quality: Double) throws {
  let temporary = url.appendingPathExtension("tmp")
  guard let destination = CGImageDestinationCreateWithURL(temporary as CFURL, format.typeIdentifier, 1, nil) else {
    throw ToolFailure(message: "cannot create \(url.path). Check that the folder exists and is writable.",
                      code: ExitCode.media)
  }
  var properties: [CFString: Any] = [:]
  if format == .jpeg {
    properties[kCGImageDestinationLossyCompressionQuality] = quality
  }
  CGImageDestinationAddImage(destination, image, properties as CFDictionary)
  guard CGImageDestinationFinalize(destination) else {
    try? FileManager.default.removeItem(at: temporary)
    throw ToolFailure(message: "cannot write \(url.path). Is the disk full?", code: ExitCode.media)
  }
  try moveIntoPlace(temporary: temporary, final: url)
}

/// Bytes per pixel of a 32BGRA picture.
private let bytesPerPixel = 4

/// An upright image holding exactly the decoded pixel values of a 32BGRA frame. A frame that is
/// stored sideways is turned pixel by pixel, so no value changes on the way. With `displayRect` only
/// that rectangle of the displayed picture is copied; it must lie inside the frame.
func makeImage(from buffer: CVPixelBuffer, rotation: Rotation, displayRect: PixelRect? = nil) throws -> CGImage {
  CVPixelBufferLockBaseAddress(buffer, .readOnly)
  defer { CVPixelBufferUnlockBaseAddress(buffer, .readOnly) }
  let storedWidth = CVPixelBufferGetWidth(buffer)
  let storedHeight = CVPixelBufferGetHeight(buffer)
  let size = rotation.displaySize(storedWidth: storedWidth, storedHeight: storedHeight)
  let rect = displayRect ?? PixelRect(left: 0, top: 0, width: size.width, height: size.height)
  guard let base = CVPixelBufferGetBaseAddress(buffer) else {
    throw ToolFailure(message: "a decoded frame has no pixel data.", code: ExitCode.media)
  }
  let storedRowBytes = CVPixelBufferGetBytesPerRow(buffer)
  var pixels = Data(count: rect.width * rect.height * bytesPerPixel)
  pixels.withUnsafeMutableBytes { (raw: UnsafeMutableRawBufferPointer) in
    let destination = raw.bindMemory(to: UInt32.self)
    for y in 0..<rect.height {
      for x in 0..<rect.width {
        let stored = rotation.storedPoint(displayX: rect.left + x, displayY: rect.top + y,
                                          displayWidth: size.width, displayHeight: size.height)
        let offset = stored.y * storedRowBytes + stored.x * bytesPerPixel
        destination[y * rect.width + x] = base.load(fromByteOffset: offset, as: UInt32.self)
      }
    }
  }
  let bitmapInfo = CGBitmapInfo(rawValue: CGImageAlphaInfo.noneSkipFirst.rawValue | CGBitmapInfo.byteOrder32Little.rawValue)
  guard let provider = CGDataProvider(data: pixels as CFData),
        let image = CGImage(width: rect.width, height: rect.height, bitsPerComponent: 8,
                            bitsPerPixel: 8 * bytesPerPixel, bytesPerRow: rect.width * bytesPerPixel,
                            space: colorSpace(of: buffer), bitmapInfo: bitmapInfo, provider: provider,
                            decode: nil, shouldInterpolate: false, intent: .defaultIntent) else {
    throw ToolFailure(message: "cannot turn a decoded frame into an image.", code: ExitCode.media)
  }
  return image
}

/// The colour space the decoder attached to the frame (it is only written into the file as a
/// profile; pixel values are not converted). Video without that information is treated as Rec. 709,
/// the standard for HD video.
private func colorSpace(of buffer: CVPixelBuffer) -> CGColorSpace {
  if let attachments = CVBufferCopyAttachments(buffer, .shouldPropagate),
     let space = CVImageBufferCreateColorSpaceFromAttachments(attachments)?.takeRetainedValue() {
    return space
  }
  return CGColorSpace(name: CGColorSpace.itur_709) ?? CGColorSpaceCreateDeviceRGB()
}
