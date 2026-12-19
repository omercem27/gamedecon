// How every GameDecon tool stops: one exit-code vocabulary, one error type, one way out.
//
// Functions throw `ToolFailure`; the top of each main.swift catches everything and leaves through
// `fail(with:)`, so no Swift error ever reaches the user as a crash report.
import Foundation

/// Exit codes shared by all tools. `gamedecon/tools.py` turns them into plain-language messages.
enum ExitCode {
  /// The command line or an input file (for example a regions file) is wrong.
  static let usage: Int32 = 1
  /// The output was started with other settings, or the video changed since then.
  static let settingsMismatch: Int32 = 2
  /// A video, image or output file could not be read or written (also: missing or damaged video).
  static let media: Int32 = 3
  /// Nothing to do because the video has no audio track (audio tool only).
  static let noAudio: Int32 = 4
}

/// An error a tool stops with: one sentence for the user and the exit code that goes with it.
struct ToolFailure: Error {
  let message: String
  let code: Int32
}

/// Name of the running tool ("scan", "grab", ...), used as the prefix of every message.
let toolName = URL(fileURLWithPath: CommandLine.arguments.first ?? "gamedecon").lastPathComponent

/// Writes one line to standard error, prefixed with the tool name.
func printError(_ message: String) {
  FileHandle.standardError.write(Data("\(toolName): \(message)\n".utf8))
}

/// Prints the message on standard error and ends the tool with the given exit code.
func fail(_ message: String, code: Int32) -> Never {
  printError(message)
  exit(code)
}

/// Ends the tool for any thrown error. Errors that are not a `ToolFailure` come from the media
/// frameworks (a file that cannot be opened, decoded or written), so they leave with the media code.
func fail(with error: Error) -> Never {
  if let failure = error as? ToolFailure {
    fail(failure.message, code: failure.code)
  }
  fail(error.localizedDescription, code: ExitCode.media)
}
