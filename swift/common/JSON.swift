// Writing JSON Lines.
//
// The tools write their own JSON text instead of using JSONSerialization for two reasons: keys keep
// the order they are given in (a header line reads the same in every file), and numbers are written
// with a fixed number of decimals (0.037, not 0.036999999999999998).
import Foundation

/// A JSON value whose objects keep the order of their keys.
indirect enum JSONValue {
  case string(String)
  case integer(Int)
  /// A number with at most `decimals` decimals; trailing zeros are dropped (0.5, 4, 0.037).
  case number(Double, decimals: Int)
  /// Like `number`, but always written with a decimal point (30.0), so readers see a float.
  case float(Double, decimals: Int)
  case bool(Bool)
  case array([JSONValue])
  case object([(String, JSONValue)])

  /// The value as compact JSON text on one line.
  var text: String {
    switch self {
    case .string(let value):
      return jsonQuoted(value)
    case .integer(let value):
      return String(value)
    case .number(let value, let decimals):
      return fixedDecimal(value, decimals: decimals)
    case .float(let value, let decimals):
      let digits = fixedDecimal(value, decimals: decimals)
      return digits.contains(".") ? digits : digits + ".0"
    case .bool(let value):
      return value ? "true" : "false"
    case .array(let items):
      return "[" + items.map { $0.text }.joined(separator: ", ") + "]"
    case .object(let members):
      let parts = members.map { jsonQuoted($0.0) + ": " + $0.1.text }
      return "{" + parts.joined(separator: ", ") + "}"
    }
  }
}

/// A number with at most `decimals` decimals and no trailing zeros: 0.25, 4, 0.037.
func fixedDecimal(_ value: Double, decimals: Int) -> String {
  var digits = String(format: "%.\(decimals)f", value)
  if digits.contains(".") {
    while digits.hasSuffix("0") { digits.removeLast() }
    if digits.hasSuffix(".") { digits.removeLast() }
  }
  return digits == "-0" ? "0" : digits
}

/// The string as a JSON string literal, with quotes, backslashes and control characters escaped.
func jsonQuoted(_ value: String) -> String {
  var quoted = "\""
  for scalar in value.unicodeScalars {
    switch scalar {
    case "\"": quoted += "\\\""
    case "\\": quoted += "\\\\"
    case "\n": quoted += "\\n"
    case "\r": quoted += "\\r"
    case "\t": quoted += "\\t"
    default:
      if scalar.value < 0x20 {
        quoted += String(format: "\\u%04x", scalar.value)
      } else {
        quoted.unicodeScalars.append(scalar)
      }
    }
  }
  return quoted + "\""
}

/// Appends JSON lines to a file. Every line is handed to the system in one write, so a tool that
/// is stopped leaves whole lines behind (at worst one torn last line, which a resume cuts off).
final class JSONLineWriter {
  private let handle: FileHandle
  private let path: String

  /// Opens the file for appending and creates it when it does not exist.
  init(path: String) throws {
    self.path = path
    if !FileManager.default.fileExists(atPath: path) {
      guard FileManager.default.createFile(atPath: path, contents: nil) else {
        throw ToolFailure(message: "cannot create \(path). Check that the folder exists and is writable.",
                          code: ExitCode.media)
      }
    }
    guard let opened = FileHandle(forWritingAtPath: path) else {
      throw ToolFailure(message: "cannot open \(path) for writing.", code: ExitCode.media)
    }
    handle = opened
    do {
      try handle.seekToEnd()
    } catch {
      throw ToolFailure(message: "cannot write to \(path): \(error.localizedDescription)", code: ExitCode.media)
    }
  }

  /// Writes the value as one line.
  func write(_ value: JSONValue) throws {
    do {
      try handle.write(contentsOf: Data((value.text + "\n").utf8))
    } catch {
      throw ToolFailure(message: "cannot write to \(path): \(error.localizedDescription). Is the disk full?",
                        code: ExitCode.media)
    }
  }

  func close() {
    try? handle.close()
  }
}

/// The complete lines of a JSON Lines file that a tool wants to continue.
///
/// A tool that was stopped while writing can leave a torn last line (text without a line break).
/// That piece is cut off the file, so the next line is appended cleanly; the caller simply reads
/// the frame again. Returns no lines when the file does not exist yet.
func readCompleteLines(path: String) throws -> [String] {
  guard FileManager.default.fileExists(atPath: path) else { return [] }
  guard let content = FileManager.default.contents(atPath: path) else {
    throw ToolFailure(message: "cannot read \(path).", code: ExitCode.media)
  }
  let lineBreak = UInt8(ascii: "\n")
  var wholeLength = content.count
  if let last = content.last, last != lineBreak {
    wholeLength = (content.lastIndex(of: lineBreak).map { $0 + 1 }) ?? 0
    guard let handle = FileHandle(forWritingAtPath: path) else {
      throw ToolFailure(message: "cannot open \(path) for writing.", code: ExitCode.media)
    }
    defer { try? handle.close() }
    do {
      try handle.truncate(atOffset: UInt64(wholeLength))
    } catch {
      throw ToolFailure(message: "cannot repair \(path): \(error.localizedDescription)", code: ExitCode.media)
    }
  }
  let text = String(decoding: content.prefix(wholeLength), as: UTF8.self)
  return text.split(separator: "\n", omittingEmptySubsequences: true).map(String.init)
}

/// One line of a JSON Lines file as a dictionary. A whole line that is not a JSON object means the
/// file is damaged, and continuing would mix good and bad data, so this stops with an explanation.
func parseJSONLine(_ line: String, number: Int, path: String) throws -> [String: Any] {
  guard let object = try? JSONSerialization.jsonObject(with: Data(line.utf8)),
        let dictionary = object as? [String: Any] else {
    throw ToolFailure(message: "line \(number) of \(path) is damaged. Delete the file and run again.",
                      code: ExitCode.media)
  }
  return dictionary
}
