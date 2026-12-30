// ocr_files: read the text of every picture in a folder, one after the other.
//
// usage: ocr_files <folder>
//
// This is the second half of the usual way (frames to disk, then OCR), with the same text
// recognition as scan. Only the benchmark (tools/bench.py) uses it, to compare that way with scan.
import Foundation
import Vision

do {
  let parsed = try parseCommandLine(Array(CommandLine.arguments.dropFirst()),
                                    spec: CommandLineSpec(usage: "ocr_files <folder>", positionalCount: 1,
                                                          valueOptions: [], flags: []))
  let folder = URL(fileURLWithPath: parsed.positional[0], isDirectory: true)
  let settings = RecognitionSettings(languages: ["en-US"], fast: false)
  for picture in try FileManager.default.contentsOfDirectory(at: folder, includingPropertiesForKeys: nil) {
    try autoreleasepool {
      _ = try recognizeText(with: VNImageRequestHandler(url: picture, options: [:]), settings: settings)
    }
  }
} catch {
  fail(with: error)
}
