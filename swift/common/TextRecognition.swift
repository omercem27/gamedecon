// Text recognition with Apple's Vision framework, shared by scan and the benchmark.
//
// Vision recognises text on one serial queue per process, so calling it from several threads
// gains nothing, and many queued calls can even deadlock. Callers therefore read one frame after
// the other (speed comes from several scan processes, see gamedecon/tools.py). The classic
// VNRecognizeTextRequest is used on purpose: the newer Swift-only request crashed under load and
// drops small text by default.
import Foundation
import Vision

/// How texts are recognised.
struct RecognitionSettings {
  /// Language codes such as "en-US", most important first.
  let languages: [String]
  /// Vision's fast level instead of the accurate one.
  let fast: Bool
}

/// The languages that the text recognition of this macOS knows. Vision itself ignores the others
/// without a word and reads as if it had been asked for English.
func knownLanguages(fast: Bool) throws -> [String] {
  let request = VNRecognizeTextRequest()
  request.recognitionLevel = fast ? .fast : .accurate
  return try request.supportedRecognitionLanguages()
}

/// One recognised piece of text. The box is in fractions of the displayed frame with the origin
/// at the top-left.
struct RecognizedText {
  let string: String
  let x: Double
  let y: Double
  let width: Double
  let height: Double
  let confidence: Double
}

/// Reads the text of a frame and returns it in reading order. A fresh request is made for every
/// call; reusing requests brought no speed.
func recognizeText(with handler: VNImageRequestHandler, settings: RecognitionSettings) throws -> [RecognizedText] {
  let request = VNRecognizeTextRequest()
  request.recognitionLevel = settings.fast ? .fast : .accurate
  // Game screens show numbers and short labels; language correction would "fix" them into words.
  request.usesLanguageCorrection = false
  request.recognitionLanguages = settings.languages
  try handler.perform([request])

  var texts: [RecognizedText] = []
  for observation in request.results ?? [] {
    guard let best = observation.topCandidates(1).first else { continue }
    // Vision measures from the bottom-left corner.
    let found = observation.boundingBox
    texts.append(RecognizedText(string: best.string, x: Double(found.minX), y: 1 - Double(found.maxY),
                                width: Double(found.width), height: Double(found.height),
                                confidence: Double(best.confidence)))
  }
  return texts
}
