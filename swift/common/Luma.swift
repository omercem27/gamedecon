// Brightness comparisons on decoded frames (32BGRA pixel buffers).
//
// Two questions are answered here without any text recognition: "did this region of the screen
// change since it was last read?" (the skip-unchanged rule) and "did the whole screen change
// noticeably?" (the coarse scene-change thumbnail that GameDecon 0.1.0 introduced).
import Foundation
import CoreVideo

/// The brightness (0-255) of every pixel of a rectangle, row by row.
struct LumaPlane {
  let width: Int
  let height: Int
  let values: [UInt8]
}

/// Integer weights of red, green and blue in the brightness of a pixel (they add up to 256).
private let lumaRedWeight = 77
private let lumaGreenWeight = 150
private let lumaBlueWeight = 29

/// Brightness of one BGRA pixel.
@inline(__always)
private func luma(ofPixelAt pixel: UnsafePointer<UInt8>) -> UInt8 {
  let weighted = Int(pixel[2]) * lumaRedWeight + Int(pixel[1]) * lumaGreenWeight + Int(pixel[0]) * lumaBlueWeight
  return UInt8(weighted >> 8)
}

/// Copies the brightness of a rectangle of the stored picture. The rectangle must lie inside the buffer.
func lumaPlane(of buffer: CVPixelBuffer, rect: PixelRect) -> LumaPlane {
  CVPixelBufferLockBaseAddress(buffer, .readOnly)
  defer { CVPixelBufferUnlockBaseAddress(buffer, .readOnly) }
  var values = [UInt8](repeating: 0, count: rect.width * rect.height)
  guard let base = CVPixelBufferGetBaseAddress(buffer) else {
    return LumaPlane(width: rect.width, height: rect.height, values: values)
  }
  let pixels = base.assumingMemoryBound(to: UInt8.self)
  let bytesPerRow = CVPixelBufferGetBytesPerRow(buffer)
  values.withUnsafeMutableBufferPointer { destination in
    for row in 0..<rect.height {
      var pixel = UnsafePointer(pixels + (rect.top + row) * bytesPerRow + rect.left * 4)
      let rowStart = row * rect.width
      for column in 0..<rect.width {
        destination[rowStart + column] = luma(ofPixelAt: pixel)
        pixel += 4
      }
    }
  }
  return LumaPlane(width: rect.width, height: rect.height, values: values)
}

/// Counts the 2x2-pixel cells whose mean brightness differs by more than `cellThreshold` between
/// two planes of the same size. Averaging over a cell removes single-pixel codec noise, while a
/// changed glyph stroke still moves whole cells. Counting stops at `limit`, because callers only
/// need to know whether the limit was reached. Planes of different sizes count as fully changed.
func changedCellCount(_ first: LumaPlane, _ second: LumaPlane, cellThreshold: Int, stopAt limit: Int) -> Int {
  guard first.width == second.width, first.height == second.height else { return limit }
  let width = first.width
  let height = first.height
  let sumThreshold = cellThreshold * 4
  var changed = 0
  first.values.withUnsafeBufferPointer { a in
    second.values.withUnsafeBufferPointer { b in
      var row = 0
      while row + 1 < height && changed < limit {
        var index = row * width
        let lastColumnStart = index + width - 1
        while index < lastColumnStart {
          let sumA = Int(a[index]) + Int(a[index + 1]) + Int(a[index + width]) + Int(a[index + width + 1])
          let sumB = Int(b[index]) + Int(b[index + 1]) + Int(b[index + width]) + Int(b[index + width + 1])
          if abs(sumA - sumB) > sumThreshold { changed += 1 }
          index += 2
        }
        row += 2
      }
    }
  }
  return min(changed, limit)
}

/// Width of the scene-change thumbnail in samples (the 0.1.0 value).
let thumbnailWidth = 32
/// A thumbnail never has fewer rows than this, however wide the picture is.
let thumbnailMinimumHeight = 8

/// A tiny brightness picture of the whole frame: one sampled pixel per thumbnail cell.
func thumbnail(of buffer: CVPixelBuffer) -> [UInt8] {
  CVPixelBufferLockBaseAddress(buffer, .readOnly)
  defer { CVPixelBufferUnlockBaseAddress(buffer, .readOnly) }
  let width = CVPixelBufferGetWidth(buffer)
  let height = CVPixelBufferGetHeight(buffer)
  let rows = max(thumbnailMinimumHeight, thumbnailWidth * height / max(1, width))
  var samples = [UInt8](repeating: 0, count: thumbnailWidth * rows)
  guard let base = CVPixelBufferGetBaseAddress(buffer) else { return samples }
  let pixels = base.assumingMemoryBound(to: UInt8.self)
  let bytesPerRow = CVPixelBufferGetBytesPerRow(buffer)
  for row in 0..<rows {
    let y = min(height - 1, row * height / rows + height / rows / 2)
    for column in 0..<thumbnailWidth {
      let x = min(width - 1, column * width / thumbnailWidth + width / thumbnailWidth / 2)
      samples[row * thumbnailWidth + column] = luma(ofPixelAt: pixels + y * bytesPerRow + x * 4)
    }
  }
  return samples
}

/// The mean absolute difference (0-255) between two thumbnails of the same size.
func meanAbsoluteDifference(_ first: [UInt8], _ second: [UInt8]) -> Double {
  guard first.count == second.count, !first.isEmpty else { return 255 }
  var sum = 0
  for index in 0..<first.count {
    sum += abs(Int(first[index]) - Int(second[index]))
  }
  return Double(sum) / Double(first.count)
}
