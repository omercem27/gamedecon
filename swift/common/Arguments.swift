// Command-line parsing shared by all tools.
//
// Each tool declares what it accepts in a `CommandLineSpec`. Anything else (an unknown option, a
// missing value, text where a number belongs) is a usage error: the tool says what is wrong, shows
// its usage line and exits with code 1 instead of silently falling back to a default.
import Foundation

/// What a tool accepts on its command line.
struct CommandLineSpec {
  /// Shown after "usage:" whenever the command line is wrong, and for --help.
  let usage: String
  /// How many arguments without a leading "--" the tool takes.
  let positionalCount: ClosedRange<Int>
  /// Options followed by a value, without the dashes ("fps" for `--fps 4`). May be repeated.
  let valueOptions: Set<String>
  /// Options that are simply present or absent ("fast" for `--fast`).
  let flags: Set<String>
}

/// A parsed command line. Typed getters throw a usage error when a value has the wrong form.
struct ParsedArguments {
  let positional: [String]
  fileprivate let values: [String: [String]]
  fileprivate let presentFlags: Set<String>
  fileprivate let spec: CommandLineSpec

  /// True when the flag was given.
  func has(_ flag: String) -> Bool {
    return presentFlags.contains(flag)
  }

  /// Every value given for a repeatable option, in order.
  func strings(_ name: String) -> [String] {
    return values[name] ?? []
  }

  /// The value of an option (the last one when repeated), or nil when it was not given.
  func string(_ name: String) -> String? {
    return values[name]?.last
  }

  func string(_ name: String, default fallback: String) -> String {
    return string(name) ?? fallback
  }

  func double(_ name: String, default fallback: Double) throws -> Double {
    guard let text = string(name) else { return fallback }
    guard let number = Double(text), number.isFinite else {
      throw usageFailure("--\(name) needs a number, but got \"\(text)\"", spec: spec)
    }
    return number
  }

  func integer(_ name: String, default fallback: Int) throws -> Int {
    guard let text = string(name) else { return fallback }
    guard let number = Int(text) else {
      throw usageFailure("--\(name) needs a whole number, but got \"\(text)\"", spec: spec)
    }
    return number
  }

  /// A usage error for a problem the tool finds itself (for example a value out of range).
  func usageError(_ problem: String) -> ToolFailure {
    return usageFailure(problem, spec: spec)
  }
}

/// Builds the error for a wrong command line: the problem first, then how to call the tool.
func usageFailure(_ problem: String, spec: CommandLineSpec) -> ToolFailure {
  return ToolFailure(message: "\(problem)\nusage: \(spec.usage)", code: ExitCode.usage)
}

/// Splits the arguments (without the program name) into positional arguments, options and flags.
/// `--help` prints the usage and ends the tool successfully.
func parseCommandLine(_ arguments: [String], spec: CommandLineSpec) throws -> ParsedArguments {
  var positional: [String] = []
  var values: [String: [String]] = [:]
  var flags: Set<String> = []
  var index = 0
  while index < arguments.count {
    let argument = arguments[index]
    index += 1
    guard argument.hasPrefix("--") else {
      positional.append(argument)
      continue
    }
    let name = String(argument.dropFirst(2))
    if name == "help" {
      print("usage: \(spec.usage)")
      exit(0)
    }
    if spec.flags.contains(name) {
      flags.insert(name)
    } else if spec.valueOptions.contains(name) {
      guard index < arguments.count else {
        throw usageFailure("\(argument) needs a value after it", spec: spec)
      }
      values[name, default: []].append(arguments[index])
      index += 1
    } else {
      throw usageFailure("unknown option \(argument)", spec: spec)
    }
  }
  guard spec.positionalCount.contains(positional.count) else {
    let expected = spec.positionalCount.lowerBound == spec.positionalCount.upperBound
      ? "\(spec.positionalCount.lowerBound)"
      : "\(spec.positionalCount.lowerBound) to \(spec.positionalCount.upperBound)"
    throw usageFailure("expected \(expected) file or folder name(s), but got \(positional.count)", spec: spec)
  }
  return ParsedArguments(positional: positional, values: values, presentFlags: flags, spec: spec)
}
