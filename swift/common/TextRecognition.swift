// Text recognition with Apple's Vision framework, shared by scan and the legacy ocr tool.
//
// Vision recognises text on one serial queue per process, so calling it from several threads
// gains nothing, and many queued calls can even deadlock. Callers therefore read one frame after
// the other (speed comes from several scan processes, see gamedecon/tools.py). The classic
// VNRecognizeTextRequest is used on purpose: the newer Swift-only request crashed under load and
// drops small text by default (see the review notes).
import Foundation
import Vision

/// How texts are recognised.
struct RecognitionSettings {
  /// Language codes such as "en-US", most important first.
  let languages: [String]
  /// Vision's fast level instead of the accurate one.
  let fast: Bool
  /// Texts with a lower confidence (0-1) are left out.
  let minimumConfidence: Double
}

/// One recognised piece of text. The box is in fractions of the full displayed frame with the
/// origin at the top-left, whichever part of the frame was read.
struct RecognizedText {
  let string: String
  let x: Double
  let y: Double
  let width: Double
  let height: Double
  let confidence: Double
  /// From the start of the text to its end, in fractions of the part that was read, y upwards:
  /// to the right for upright text, to the left for text that was read upside down.
  let direction: CGVector
}

/// Reads the text inside `box` (fractions of the frame, origin top-left) and returns it in reading
/// order. A fresh request is made for every call; reusing requests brought no speed.
func recognizeText(with handler: VNImageRequestHandler, in box: NormalizedBox,
                   settings: RecognitionSettings) throws -> [RecognizedText] {
  let request = VNRecognizeTextRequest()
  request.recognitionLevel = settings.fast ? .fast : .accurate
  // Game screens show numbers and short labels; language correction would "fix" them into words.
  request.usesLanguageCorrection = false
  request.recognitionLanguages = settings.languages
  let boxWidth = box.x2 - box.x1
  let boxHeight = box.y2 - box.y1
  // Vision measures from the bottom-left corner, and reports positions relative to the region.
  request.regionOfInterest = CGRect(x: box.x1, y: 1 - box.y2, width: boxWidth, height: boxHeight)
  try handler.perform([request])

  var texts: [RecognizedText] = []
  for observation in request.results ?? [] {
    guard let best = observation.topCandidates(1).first,
          Double(best.confidence) >= settings.minimumConfidence else { continue }
    let found = observation.boundingBox
    texts.append(RecognizedText(string: best.string,
                                x: box.x1 + Double(found.minX) * boxWidth,
                                y: box.y1 + (1 - Double(found.maxY)) * boxHeight,
                                width: Double(found.width) * boxWidth,
                                height: Double(found.height) * boxHeight,
                                confidence: Double(best.confidence),
                                direction: CGVector(dx: observation.topRight.x - observation.topLeft.x,
                                                    dy: observation.topRight.y - observation.topLeft.y)))
  }
  return texts
}

/// Decimals kept for positions (a thousandth of the frame) and for confidences.
private let positionDecimals = 3
private let confidenceDecimals = 2

/// The text as the first six members of an ocr.jsonl item: text, x, y, width, height, confidence.
func jsonMembers(of text: RecognizedText) -> [JSONValue] {
  return [.string(text.string),
          .number(text.x, decimals: positionDecimals), .number(text.y, decimals: positionDecimals),
          .number(text.width, decimals: positionDecimals), .number(text.height, decimals: positionDecimals),
          .number(text.confidence, decimals: confidenceDecimals)]
}
