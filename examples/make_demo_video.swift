// make_demo_video: writes a fake "game recording" and the exact script of what is in it, so the
// whole pipeline can be tried and tested without a real recording.
//
// usage: make_demo_video <outdir> [--script full|classic] [--parts N] [--scale S] [--name NAME]
//                        [--rotate]
//
//   --script full     (default) a 131-second session of a made-up block puzzle ("Demo Blocks"):
//                     coins, a level timer, difficulty banners, a booster bar, a board of coloured
//                     cells with two blocker types, tutorial popups, wins, a fail, an ad, a paid
//                     continue, a shop purchase, a quit, a loading screen and an unfinished level.
//                     Writes <name>_part1.mp4 ... (or <name>.mp4 with --parts 1) and
//                     <name>.truth.json, the exact script in session milliseconds.
//   --script classic  the 35-second video of GameDecon 0.1, drawn exactly as before (no audio).
//                     Writes <name>.mp4 (default name demo_classic).
//   --parts N         split the full session into N files, as if the recording had been
//                     stopped and started again (default 2; the split falls inside a level).
//   --scale S         multiply the 540x1170 picture by S (2.1667 gives a 1170-wide video).
//   --rotate          store the picture sideways with a 90-degree display transform, like
//                     some phones do.
//
// The script is data (`buildScript`): every frame is drawn from it and the truth file is
// computed from it, so the two cannot drift apart. All script times are multiples of 100 ms,
// which are exact frame boundaries at 30 frames per second.
import Foundation
import AVFoundation
import CoreText
import CoreGraphics

// MARK: - Fixed sizes and settings

let baseWidth = 540                 // the picture is designed at this size and scaled by --scale
let baseHeight = 1170
let framesPerSecond: Int32 = 30
let keyFrameInterval = 30           // one key frame per second keeps passthrough clip cuts short
let audioSampleRate = 44100.0
let audioChunkSamples = 1024
let noiseBedAmplitude: Float = 0.003  // a quiet bed so the loudness median is never exactly zero
let jingleAmplitude: Float = 0.3
let writerIdleLimitMilliseconds = 10000
let firstPartCreationDate = "2026-01-15T12:00:00Z"

// MARK: - Command line

struct Options {
  var outputDirectory = ""
  var script = "full"
  var parts = 2
  var scale = 1.0
  var name = ""
  var rotate = false
}

func stop(_ message: String) -> Never {
  FileHandle.standardError.write(Data("make_demo_video: \(message)\n".utf8))
  exit(1)
}

let usage = "usage: make_demo_video <outdir> [--script full|classic] [--parts N] [--scale S] [--name NAME] [--rotate]"

func parseOptions(_ arguments: [String]) -> Options {
  var options = Options()
  var index = 0
  func value(after flag: String) -> String {
    index += 1
    guard index < arguments.count else { stop("\(flag) needs a value\n\(usage)") }
    return arguments[index]
  }
  while index < arguments.count {
    let argument = arguments[index]
    switch argument {
    case "--script": options.script = value(after: argument)
    case "--parts":
      guard let parts = Int(value(after: argument)), parts >= 1 else { stop("--parts needs a whole number of 1 or more") }
      options.parts = parts
    case "--scale":
      guard let scale = Double(value(after: argument)), scale >= 0.5, scale <= 4 else { stop("--scale needs a number from 0.5 to 4") }
      options.scale = scale
    case "--name": options.name = value(after: argument)
    case "--rotate": options.rotate = true
    case "--help": print(usage); exit(0)
    default:
      if argument.hasPrefix("--") { stop("unknown option \(argument)\n\(usage)") }
      guard options.outputDirectory.isEmpty else { stop("only one output folder, please\n\(usage)") }
      options.outputDirectory = argument
    }
    index += 1
  }
  guard !options.outputDirectory.isEmpty else { stop(usage) }
  guard options.script == "full" || options.script == "classic" else { stop("--script must be full or classic") }
  if options.name.isEmpty { options.name = options.script == "classic" ? "demo_classic" : "demo" }
  return options
}

// MARK: - Colours (sRGB, 0-255)

struct RGB {
  let red: Int
  let green: Int
  let blue: Int
  var cgColor: CGColor {
    return CGColor(srgbRed: CGFloat(red) / 255, green: CGFloat(green) / 255, blue: CGFloat(blue) / 255, alpha: 1)
  }
  var json: [Int] { return [red, green, blue] }
}

// Cell colours are at least 25 degrees of hue apart and away from the hue-name boundaries the
// layout analysis uses (15, 40, 70, 160, 200, 255, 290, 345 degrees).
let cellPalette: [(name: String, color: RGB)] = [
  ("red", RGB(red: 220, green: 60, blue: 60)),
  ("yellow", RGB(red: 235, green: 200, blue: 40)),
  ("green", RGB(red: 60, green: 180, blue: 80)),
  ("blue", RGB(red: 60, green: 110, blue: 230)),
  ("purple", RGB(red: 160, green: 80, blue: 210)),
]
let white = RGB(red: 255, green: 255, blue: 255)
let emptySlotColor = RGB(red: 46, green: 52, blue: 82)     // clearly lighter than the play background
let iceColor = RGB(red: 175, green: 225, blue: 242)
let iceDetailColor = RGB(red: 40, green: 90, blue: 150)
let chainColor = RGB(red: 120, green: 120, blue: 132)
let chainDetailColor = RGB(red: 30, green: 30, blue: 36)
let backgrounds: [ScreenKind: RGB] = [
  .home: RGB(red: 30, green: 115, blue: 140), .play: RGB(red: 22, green: 26, blue: 48),
  .tutorial: RGB(red: 22, green: 26, blue: 48), .complete: RGB(red: 40, green: 140, blue: 75),
  .failed: RGB(red: 155, green: 40, blue: 50), .ad: RGB(red: 230, green: 230, blue: 230),
  .continueOffer: RGB(red: 70, green: 30, blue: 90), .shop: RGB(red: 128, green: 82, blue: 25),
  .loading: RGB(red: 10, green: 10, blue: 10),
]
let panelColor = RGB(red: 12, green: 14, blue: 30)
let difficultyStripColor = RGB(red: 170, green: 40, blue: 40)
let boosterSlotColor = RGB(red: 40, green: 46, blue: 80)

// MARK: - Layout of the picture (base coordinates, origin top-left)

let coinsPosition = (x: 24.0, y: 20.0, size: 30.0)
let levelPosition = (right: 516.0, y: 20.0, size: 32.0)
let timerPosition = (y: 82.0, size: 40.0)
let difficultyStrip = (y: 140.0, height: 50.0, size: 32.0)
let boardTop = 230.0
let cellPitch = 64.0                 // 56 px cell + 8 px gap at 540 px width
let cellGap = 8.0
let boosterCentres = [120.0, 270.0, 420.0]
let boosterIconTop = 890.0
let boosterIconSize = 72.0
let boosterCountY = 972.0
let boosterCountSize = 38.0
let bannerY = 470.0
let overlayTextY = 520.0

// MARK: - The script as data

enum ScreenKind: String {
  case home, play, tutorial, complete, failed, ad, loading, shop
  case continueOffer = "continue"

  /// The screen name the demo rules give this screen ("other" = no rule matches it).
  var ruleName: String { return self == .loading ? "other" : rawValue }

  var role: String {
    switch self {
    case .home: return "menu"
    case .play: return "play"
    case .tutorial: return "overlay"
    case .complete: return "win"
    case .failed: return "fail"
    case .ad: return "ad"
    case .loading: return "other"
    case .shop: return "shop"
    case .continueOffer: return "continue"
    }
  }
}

enum Cell: Equatable {
  case empty
  case color(Int)                     // index into cellPalette
  case blocker(String)                // "Ice" or "Chain"

  var truthName: String {
    switch self {
    case .empty: return "empty"
    case .color(let index): return cellPalette[index].name
    case .blocker(let name): return name
    }
  }
}

struct BoardSpec {
  let rows: Int
  let cols: Int
  let colors: [Int]                   // palette indices used on this board
  let empty: Int
  let ice: Int
  let chain: Int
  let seed: UInt64
}

struct Level {
  let number: Int
  let showsLabel: Bool
  let difficulty: String              // "Normal", "Hard", "Very Hard"
  let timerSeconds: Int
  let board: BoardSpec
}

struct Popup {
  let kind: String                    // "booster" or "blocker"
  let name: String
  let lines: [String]                 // heading, name, description
}

/// One stretch of the session showing one screen.
struct Scene {
  let kind: ScreenKind
  let startMs: Int
  let endMs: Int
  var level: Level? = nil
  var attempt: Int? = nil             // index into Script.attempts
  var timerAtStart: Int? = nil        // play: the timer value when this stretch starts
  var popup: Popup? = nil
  var shortBanner = false
}

struct CounterChange {
  let counter: String                 // "coins" or "booster:<name>"
  let ms: Int
  let value: Int?                     // nil = the counter shows "---"
}

struct TextOverlay {
  let text: String
  let startMs: Int
  let endMs: Int
}

struct EconomyEvent {
  let ms: Int
  let settledMs: Int
  let delta: Int
  let before: Int
  let after: Int
  let screen: String
  let level: Int?
  let attempt: Int?
  let label: String
}

struct AttemptTruth {
  let index: Int
  let level: Level
  let levelSource: String
  let tryNumber: Int
  var playSegments: [(start: Int, end: Int)] = []
  var result = "open"
  var resultMs: Int? = nil
  var endReason = ""
  var continues = 0
  var boostersUsed: [String] = []
  var board: [[Cell]] = []
  var clearOrder: [(Int, Int)] = []
}

struct Script {
  var scenes: [Scene] = []
  var attempts: [AttemptTruth] = []
  var changes: [CounterChange] = []
  var overlays: [TextOverlay] = []
  var economy: [EconomyEvent] = []
  var popups: [(ms: Int, popup: Popup, level: Int)] = []
  var adWinWords: (start: Int, end: Int)? = nil
  var jingles: [(ms: Int, kind: String)] = []
  var durationMs: Int { return scenes.last?.endMs ?? 0 }
}

// MARK: - Deterministic boards

/// A small linear congruential generator: the same seed gives the same board on every Mac.
struct SeededRandom {
  var state: UInt64
  mutating func next(below bound: Int) -> Int {
    state = state &* 6364136223846793005 &+ 1442695040888963407
    return Int((state >> 33) % UInt64(bound))
  }
}

/// A board: every cell gets a colour, then some cells become empty or blockers.
func makeBoard(_ spec: BoardSpec) -> (cells: [[Cell]], clearOrder: [(Int, Int)]) {
  var random = SeededRandom(state: spec.seed)
  var cells: [[Cell]] = []
  for _ in 0..<spec.rows {
    var row: [Cell] = []
    for _ in 0..<spec.cols { row.append(.color(spec.colors[random.next(below: spec.colors.count)])) }
    cells.append(row)
  }
  // Positions in a shuffled order; the first ones become empty, then blockers.
  var positions: [(Int, Int)] = []
  for row in 0..<spec.rows { for col in 0..<spec.cols { positions.append((row, col)) } }
  for index in stride(from: positions.count - 1, to: 0, by: -1) {
    positions.swapAt(index, random.next(below: index + 1))
  }
  var cursor = 0
  func take(_ count: Int, as cell: Cell) {
    for _ in 0..<count {
      let (row, col) = positions[cursor]
      cells[row][col] = cell
      cursor += 1
    }
  }
  take(spec.empty, as: .empty)
  take(spec.ice, as: .blocker("Ice"))
  take(spec.chain, as: .blocker("Chain"))
  // The rest are coloured; they are cleared in this order while the level is played.
  let clearOrder = Array(positions[cursor...])
  return (cells, clearOrder)
}

/// Play time after which the n-th cell (0-based) is cleared: 1.5 s, 2.5 s, 3.5 s, ...
func clearTime(_ number: Int) -> Int { return 1500 + 1000 * number }

// MARK: - Building the script

/// Appends scenes one after another and records the truth as it goes.
struct ScriptBuilder {
  var script = Script()
  var now = 0
  var coins = 0
  var boosterCounts: [String: Int] = [:]
  var tries: [Int: Int] = [:]

  mutating func setCoins(_ value: Int?, at ms: Int) {
    script.changes.append(CounterChange(counter: "coins", ms: ms, value: value))
    if let value = value { coins = value }
  }

  mutating func setBooster(_ name: String, _ value: Int, at ms: Int) {
    script.changes.append(CounterChange(counter: "booster:" + name, ms: ms, value: value))
    boosterCounts[name] = value
  }

  mutating func screen(_ kind: ScreenKind, _ durationMs: Int) {
    script.scenes.append(Scene(kind: kind, startMs: now, endMs: now + durationMs))
    now += durationMs
  }

  mutating func beginAttempt(_ level: Level, source: String) -> Int {
    tries[level.number, default: 0] += 1
    var attempt = AttemptTruth(index: script.attempts.count + 1, level: level, levelSource: source,
                               tryNumber: tries[level.number]!)
    let board = makeBoard(level.board)
    attempt.board = board.cells
    attempt.clearOrder = board.clearOrder
    script.attempts.append(attempt)
    return script.attempts.count - 1
  }

  mutating func popup(_ popup: Popup, level: Level, attempt: Int, durationMs: Int) {
    script.scenes.append(Scene(kind: .tutorial, startMs: now, endMs: now + durationMs, level: level,
                               attempt: attempt, timerAtStart: level.timerSeconds, popup: popup))
    script.popups.append((ms: now, popup: popup, level: level.number))
    now += durationMs
  }

  mutating func play(_ attempt: Int, durationMs: Int, timer: Int) {
    let level = script.attempts[attempt].level
    script.scenes.append(Scene(kind: .play, startMs: now, endMs: now + durationMs, level: level,
                               attempt: attempt, timerAtStart: timer))
    script.attempts[attempt].playSegments.append((start: now, end: now + durationMs))
    now += durationMs
  }

  /// Elapsed play time of an attempt at a session time (counts only its play stretches).
  func playElapsed(_ attempt: Int, at ms: Int) -> Int {
    var elapsed = 0
    for segment in script.attempts[attempt].playSegments where segment.start < ms {
      elapsed += min(ms, segment.end) - segment.start
    }
    return elapsed
  }

  mutating func boosterUse(_ attempt: Int, name: String, afterPlayMs offset: Int, price: Int?) {
    let ms = now + offset
    setBooster(name, boosterCounts[name]! - 1, at: ms)
    script.overlays.append(TextOverlay(text: name.uppercased() + "!", startMs: ms, endMs: ms + 1000))
    script.attempts[attempt].boostersUsed.append(name)
    if let price = price {
      let before = coins
      setCoins(before - price, at: ms)
      script.economy.append(EconomyEvent(ms: ms, settledMs: ms, delta: -price, before: before, after: coins,
                                         screen: "play", level: script.attempts[attempt].level.number,
                                         attempt: attempt + 1, label: "booster:" + name))
    }
  }

  /// A result screen. A win pays `reward` coins, counting up in steps of 10 every 100 ms
  /// from 500 ms into the screen (`countUp`), or at once on the first frame.
  mutating func result(_ attempt: Int, won: Bool, durationMs: Int, reward: Int = 0, countUp: Bool = true,
                       shortBanner: Bool = false) {
    let kind: ScreenKind = won ? .complete : .failed
    var scene = Scene(kind: kind, startMs: now, endMs: now + durationMs)
    scene.shortBanner = shortBanner
    script.scenes.append(scene)
    script.attempts[attempt].result = won ? "win" : "fail"
    script.attempts[attempt].resultMs = now
    script.jingles.append((ms: now, kind: won ? "win" : "fail"))
    if reward > 0 {
      let before = coins
      let start = countUp ? now + 500 : now
      let steps = countUp ? reward / 10 : 1
      for step in 1...steps {
        setCoins(before + reward * step / steps, at: start + 100 * (step - 1))
      }
      script.economy.append(EconomyEvent(ms: start, settledMs: start + 100 * (steps - 1), delta: reward,
                                         before: before, after: coins, screen: kind.ruleName, level: script.attempts[attempt].level.number,
                                         attempt: attempt + 1, label: "level_reward"))
    }
    now += durationMs
  }
}

func level(_ number: Int, label: Bool = true, difficulty: String = "Normal", timer: Int,
           _ board: BoardSpec) -> Level {
  return Level(number: number, showsLabel: label, difficulty: difficulty, timerSeconds: timer, board: board)
}

/// The full demo session. Each step says which rule of the analysis it exercises.
func buildScript() -> Script {
  var b = ScriptBuilder()
  b.setCoins(1250, at: 0)
  b.setBooster("Hammer", 3, at: 0)
  b.setBooster("Shuffle", 2, at: 0)
  b.setBooster("Bomb", 1, at: 0)

  let l1 = level(1, timer: 90, BoardSpec(rows: 6, cols: 6, colors: [0, 1, 2, 3], empty: 3, ice: 0, chain: 0, seed: 11))
  let l2 = level(2, difficulty: "Hard", timer: 90, BoardSpec(rows: 7, cols: 7, colors: [0, 2, 3, 4], empty: 4, ice: 3, chain: 0, seed: 23))
  let l3 = level(3, difficulty: "Very Hard", timer: 40, BoardSpec(rows: 8, cols: 7, colors: [0, 1, 2, 3, 4], empty: 5, ice: 2, chain: 3, seed: 37))
  let l4 = level(4, label: false, timer: 12, BoardSpec(rows: 6, cols: 6, colors: [1, 2, 3], empty: 2, ice: 0, chain: 0, seed: 41))
  let l5 = level(5, difficulty: "Hard", timer: 90, BoardSpec(rows: 7, cols: 7, colors: [0, 1, 3, 4], empty: 3, ice: 0, chain: 2, seed: 53))
  let l6 = level(6, timer: 90, BoardSpec(rows: 7, cols: 6, colors: [0, 2, 4], empty: 4, ice: 1, chain: 0, seed: 67))

  b.screen(.home, 3000)
  // Level 1: a booster tutorial (overlay) before play, then a win with a coin count-up.
  let a1 = b.beginAttempt(l1, source: "label")
  b.popup(Popup(kind: "booster", name: "Hammer", lines: ["NEW BOOSTER", "Hammer", "Tap a block to smash it"]),
          level: l1, attempt: a1, durationMs: 2500)
  b.play(a1, durationMs: 8500, timer: 90)
  b.result(a1, won: true, durationMs: 3000, reward: 50)
  b.screen(.home, 2000)
  // Level 2: a blocker tutorial, a fail, an interstitial ad that shows the win words for half a
  // second (the impossible fail -> win the state machine must reject, T3), a retry that wins.
  let a2 = b.beginAttempt(l2, source: "label")
  b.popup(Popup(kind: "blocker", name: "Ice", lines: ["NEW BLOCKER", "Ice", "Clear it twice to break it"]),
          level: l2, attempt: a2, durationMs: 2500)
  b.play(a2, durationMs: 6500, timer: 90)
  b.result(a2, won: false, durationMs: 2500)
  b.script.adWinWords = (start: b.now + 1500, end: b.now + 2000)
  b.screen(.ad, 4000)
  let a3 = b.beginAttempt(l2, source: "label")
  b.boosterUse(a3, name: "Hammer", afterPlayMs: 4000, price: nil)
  b.play(a3, durationMs: 9500, timer: 90)
  b.result(a3, won: true, durationMs: 3000, reward: 50)
  b.screen(.home, 2000)
  // Level 3: a second blocker tutorial, a close call (28 s left), and a result banner that is on
  // screen for only 600 ms between quarter-second instants (caught at 4 fps, missed at 1 fps).
  // The recording file is split inside this level.
  let a4 = b.beginAttempt(l3, source: "label")
  b.popup(Popup(kind: "blocker", name: "Chain", lines: ["NEW BLOCKER", "Chain", "Clear the blocks next to it"]),
          level: l3, attempt: a4, durationMs: 2500)
  b.play(a4, durationMs: 12600, timer: 40)
  b.result(a4, won: true, durationMs: 600, reward: 100, countUp: false, shortBanner: true)
  b.screen(.home, 2300)
  // Level 4: no level label anywhere (the level is carried from level 3, T8), the coin counter
  // shows "---" for one second, the timer runs out and a continue is bought with coins.
  let a5 = b.beginAttempt(l4, source: "carried")
  b.play(a5, durationMs: 12000, timer: 12)
  b.setCoins(nil, at: b.now - 9000)
  b.setCoins(b.coins, at: b.now - 8000)
  let continueStart = b.now
  b.screen(.continueOffer, 3000)
  let beforeContinue = b.coins
  b.setCoins(beforeContinue - 200, at: continueStart + 1000)
  b.script.economy.append(EconomyEvent(ms: continueStart + 1000, settledMs: continueStart + 1000, delta: -200,
                                       before: beforeContinue, after: b.coins, screen: "continue", level: 4,
                                       attempt: a5 + 1, label: "continue"))
  b.script.attempts[a5].continues = 1
  b.play(a5, durationMs: 5500, timer: 10)
  b.result(a5, won: true, durationMs: 3000, reward: 50)
  b.screen(.home, 2000)
  // Level 5: the player quits to the home screen (result unknown, left_to_menu), buys a bundle
  // in the shop, waits through a loading screen no rule knows, and wins on the second try
  // using a booster that also costs coins.
  let a6 = b.beginAttempt(l5, source: "label")
  b.play(a6, durationMs: 5500, timer: 90)
  b.script.attempts[a6].result = "unknown"
  b.script.attempts[a6].endReason = "left_to_menu"
  b.screen(.home, 2500)
  let shopStart = b.now
  b.screen(.shop, 4000)
  let beforeShop = b.coins
  b.setCoins(beforeShop - 500, at: shopStart + 1500)
  b.script.economy.append(EconomyEvent(ms: shopStart + 1500, settledMs: shopStart + 1500, delta: -500,
                                       before: beforeShop, after: b.coins, screen: "shop", level: nil,
                                       attempt: nil, label: "purchase"))
  b.screen(.home, 2000)
  b.screen(.loading, 4000)
  let a7 = b.beginAttempt(l5, source: "label")
  b.boosterUse(a7, name: "Shuffle", afterPlayMs: 3000, price: 100)
  b.play(a7, durationMs: 9500, timer: 90)
  b.result(a7, won: true, durationMs: 3000, reward: 50)
  b.screen(.home, 2000)
  // Level 6: the recording ends while the level is played (result open).
  let a8 = b.beginAttempt(l6, source: "label")
  b.play(a8, durationMs: 6000, timer: 90)
  b.script.attempts[a8].endReason = "recording_ended"
  // Changes were recorded in the order the steps were written; the frames need them in time order.
  b.script.changes = b.script.changes.enumerated().sorted { ($0.element.ms, $0.offset) < ($1.element.ms, $1.offset) }.map { $0.element }
  return b.script
}

// MARK: - What is on screen at one frame

/// Everything that is drawn at one moment of the session.
struct FrameState {
  let scene: Scene
  let ms: Int
  let script: Script

  func counterValue(_ counter: String) -> Int?? {
    var value: Int?? = .none
    for change in script.changes where change.counter == counter && change.ms <= ms {
      value = .some(change.value)
    }
    return value
  }

  var coinsText: String {
    guard case .some(let value) = counterValue("coins") else { return "" }
    return value.map { "Coins \($0)" } ?? "Coins ---"
  }

  func boosterText(_ name: String) -> String {
    guard case .some(.some(let value)) = counterValue("booster:" + name) else { return "" }
    return "x\(value)"
  }

  /// The timer: counts down once per second of play and stands still on overlays.
  var timerText: String? {
    guard let start = scene.timerAtStart else { return nil }
    let elapsed = scene.kind == .play ? (ms - scene.startMs) / 1000 : 0
    let seconds = max(0, start - elapsed)
    return String(format: "%d:%02d", seconds / 60, seconds % 60)
  }

  /// The board of the attempt, with the cells cleared so far.
  var board: [[Cell]]? {
    guard let attempt = scene.attempt else { return nil }
    let truth = script.attempts[attempt]
    var cells = truth.board
    let elapsed = playElapsed(attempt)
    for (number, position) in truth.clearOrder.enumerated() where clearTime(number) <= elapsed {
      cells[position.0][position.1] = .empty
    }
    return cells
  }

  func playElapsed(_ attempt: Int) -> Int {
    var elapsed = 0
    for segment in script.attempts[attempt].playSegments where segment.start < ms + 1 {
      elapsed += min(ms, segment.end) - segment.start
    }
    return max(0, elapsed)
  }

  var overlayText: String? {
    return script.overlays.first(where: { $0.startMs <= ms && ms < $0.endMs })?.text
  }

  var showsAdWinWords: Bool {
    guard let words = script.adWinWords else { return false }
    return words.start <= ms && ms < words.end
  }
}

func scene(at ms: Int, in script: Script) -> Scene {
  return script.scenes.first(where: { $0.startMs <= ms && ms < $0.endMs }) ?? script.scenes[script.scenes.count - 1]
}

// MARK: - Drawing

/// Draws in base coordinates (540x1170, origin top-left) into a context of any size.
struct Painter {
  let context: CGContext

  init(context: CGContext, pixelWidth: Int, pixelHeight: Int) {
    self.context = context
    context.scaleBy(x: CGFloat(pixelWidth) / CGFloat(baseWidth), y: CGFloat(pixelHeight) / CGFloat(baseHeight))
  }

  func fill(_ color: RGB, x: Double, y: Double, width: Double, height: Double) {
    context.setFillColor(color.cgColor)
    context.fill(CGRect(x: x, y: Double(baseHeight) - y - height, width: width, height: height))
  }

  func stroke(_ color: RGB, lineWidth: Double, points: [(Double, Double)]) {
    context.setStrokeColor(color.cgColor)
    context.setLineWidth(CGFloat(lineWidth))
    context.beginPath()
    for (index, point) in points.enumerated() {
      let location = CGPoint(x: point.0, y: Double(baseHeight) - point.1)
      if index == 0 { context.move(to: location) } else { context.addLine(to: location) }
    }
    context.strokePath()
  }

  func strokeEllipse(_ color: RGB, lineWidth: Double, x: Double, y: Double, width: Double, height: Double) {
    context.setStrokeColor(color.cgColor)
    context.setLineWidth(CGFloat(lineWidth))
    context.strokeEllipse(in: CGRect(x: x, y: Double(baseHeight) - y - height, width: width, height: height))
  }

  enum Alignment { case left, centre, right }

  /// Draws one line of text whose top edge is at `y` (base coordinates).
  func text(_ string: String, size: Double, x: Double, y: Double, alignment: Alignment = .centre, color: RGB = white) {
    let font = CTFontCreateWithName("Helvetica-Bold" as CFString, CGFloat(size), nil)
    let attributes: [NSAttributedString.Key: Any] = [
      NSAttributedString.Key(kCTFontAttributeName as String): font,
      NSAttributedString.Key(kCTForegroundColorAttributeName as String): color.cgColor]
    let line = CTLineCreateWithAttributedString(NSAttributedString(string: string, attributes: attributes))
    let width = Double(CTLineGetTypographicBounds(line, nil, nil, nil))
    let left: Double
    switch alignment {
    case .left: left = x
    case .centre: left = x - width / 2
    case .right: left = x - width
    }
    let ascent = Double(CTFontGetAscent(font))
    context.textPosition = CGPoint(x: left, y: Double(baseHeight) - y - ascent)
    CTLineDraw(line, context)
  }
}

func drawCell(_ cell: Cell, painter: Painter, x: Double, y: Double) {
  let size = cellPitch - cellGap
  switch cell {
  case .empty:
    painter.fill(emptySlotColor, x: x, y: y, width: size, height: size)
  case .color(let index):
    painter.fill(cellPalette[index].color, x: x, y: y, width: size, height: size)
  case .blocker("Ice"):
    painter.fill(iceColor, x: x, y: y, width: size, height: size)
    painter.stroke(iceDetailColor, lineWidth: 4, points: [(x + 12, y + 12), (x + size - 12, y + size - 12)])
    painter.stroke(iceDetailColor, lineWidth: 4, points: [(x + size - 12, y + 12), (x + 12, y + size - 12)])
    painter.stroke(iceDetailColor, lineWidth: 4, points: [(x + size / 2, y + 8), (x + size / 2, y + size - 8)])
  case .blocker(_):
    painter.fill(chainColor, x: x, y: y, width: size, height: size)
    painter.strokeEllipse(chainDetailColor, lineWidth: 5, x: x + 8, y: y + 14, width: 24, height: 28)
    painter.strokeEllipse(chainDetailColor, lineWidth: 5, x: x + 24, y: y + 14, width: 24, height: 28)
  }
}

func boardOrigin(rows: Int, cols: Int) -> (x: Double, y: Double) {
  return (x: Double(baseWidth) / 2 - Double(cols) * cellPitch / 2 + cellGap / 2, y: boardTop)
}

func drawBoard(_ cells: [[Cell]], painter: Painter) {
  let origin = boardOrigin(rows: cells.count, cols: cells[0].count)
  for (row, line) in cells.enumerated() {
    for (col, cell) in line.enumerated() {
      drawCell(cell, painter: painter, x: origin.x + Double(col) * cellPitch, y: origin.y + Double(row) * cellPitch)
    }
  }
}

func drawBoosterIcon(_ name: String, painter: Painter, centre: Double) {
  let left = centre - boosterIconSize / 2
  let top = boosterIconTop
  painter.fill(boosterSlotColor, x: left, y: top, width: boosterIconSize, height: boosterIconSize)
  switch name {
  case "Hammer":
    painter.fill(RGB(red: 150, green: 100, blue: 50), x: centre - 5, y: top + 22, width: 10, height: 42)
    painter.fill(RGB(red: 190, green: 190, blue: 200), x: centre - 22, y: top + 10, width: 44, height: 16)
  case "Shuffle":
    painter.stroke(RGB(red: 90, green: 220, blue: 120), lineWidth: 6, points: [(left + 14, top + 22), (left + 58, top + 50)])
    painter.stroke(RGB(red: 90, green: 220, blue: 120), lineWidth: 6, points: [(left + 14, top + 50), (left + 58, top + 22)])
  default:
    painter.context.setFillColor(RGB(red: 20, green: 20, blue: 20).cgColor)
    painter.context.fillEllipse(in: CGRect(x: left + 16, y: Double(baseHeight) - top - 64, width: 40, height: 40))
    painter.stroke(RGB(red: 240, green: 160, blue: 40), lineWidth: 4, points: [(centre + 8, top + 26), (centre + 20, top + 10)])
  }
}

func drawHUD(_ state: FrameState, painter: Painter, timer: Bool, levelLabel: Bool) {
  painter.text(state.coinsText, size: coinsPosition.size, x: coinsPosition.x, y: coinsPosition.y, alignment: .left)
  if levelLabel, let level = state.scene.level, level.showsLabel {
    painter.text("Level \(level.number)", size: levelPosition.size, x: levelPosition.right, y: levelPosition.y, alignment: .right)
  }
  if timer, let text = state.timerText {
    painter.text(text, size: timerPosition.size, x: Double(baseWidth) / 2, y: timerPosition.y)
  }
}

func drawPlayfield(_ state: FrameState, painter: Painter) {
  drawHUD(state, painter: painter, timer: true, levelLabel: true)
  if let level = state.scene.level, level.difficulty != "Normal" {
    painter.fill(difficultyStripColor, x: 0, y: difficultyStrip.y, width: Double(baseWidth), height: difficultyStrip.height)
    painter.text(level.difficulty.uppercased(), size: difficultyStrip.size, x: Double(baseWidth) / 2, y: difficultyStrip.y + 9)
  }
  if let cells = state.board { drawBoard(cells, painter: painter) }
  for (index, name) in ["Hammer", "Shuffle", "Bomb"].enumerated() {
    drawBoosterIcon(name, painter: painter, centre: boosterCentres[index])
    painter.text(state.boosterText(name), size: boosterCountSize, x: boosterCentres[index], y: boosterCountY)
  }
}

func drawFrame(_ state: FrameState, painter: Painter) {
  let kind = state.scene.kind
  painter.fill(backgrounds[kind]!, x: 0, y: 0, width: Double(baseWidth), height: Double(baseHeight))
  switch kind {
  case .home:
    drawHUD(state, painter: painter, timer: false, levelLabel: false)
    painter.text("PLAY", size: 90, x: Double(baseWidth) / 2, y: 640)
  case .play:
    drawPlayfield(state, painter: painter)
    if let overlay = state.overlayText {
      painter.fill(panelColor, x: 60, y: overlayTextY - 20, width: 420, height: 90)
      painter.text(overlay, size: 50, x: Double(baseWidth) / 2, y: overlayTextY)
    }
  case .tutorial:
    drawPlayfield(state, painter: painter)
    painter.fill(panelColor, x: 40, y: 360, width: 460, height: 340)
    let lines = state.scene.popup!.lines
    painter.text(lines[0], size: 40, x: Double(baseWidth) / 2, y: 400)
    painter.text(lines[1], size: 46, x: Double(baseWidth) / 2, y: 475)
    painter.text(lines[2], size: 26, x: Double(baseWidth) / 2, y: 570)
  case .complete:
    drawHUD(state, painter: painter, timer: false, levelLabel: false)
    painter.text("LEVEL COMPLETE!", size: 54, x: Double(baseWidth) / 2, y: bannerY)
  case .failed:
    drawHUD(state, painter: painter, timer: false, levelLabel: false)
    painter.text("LEVEL FAILED", size: 56, x: Double(baseWidth) / 2, y: bannerY)
    painter.text("Try again", size: 40, x: Double(baseWidth) / 2, y: 640)
  case .ad:
    painter.text("ADVERTISEMENT", size: 24, x: Double(baseWidth) / 2, y: 80, color: RGB(red: 60, green: 60, blue: 60))
    if state.showsAdWinWords {
      painter.text("LEVEL COMPLETE!", size: 54, x: Double(baseWidth) / 2, y: bannerY, color: RGB(red: 30, green: 120, blue: 40))
    } else {
      painter.text("SUPER FARM", size: 64, x: Double(baseWidth) / 2, y: bannerY, color: RGB(red: 200, green: 90, blue: 20))
    }
    painter.text("Install now", size: 36, x: Double(baseWidth) / 2, y: 760, color: RGB(red: 60, green: 60, blue: 60))
  case .continueOffer:
    drawHUD(state, painter: painter, timer: false, levelLabel: false)
    painter.text("CONTINUE?", size: 56, x: Double(baseWidth) / 2, y: bannerY)
    painter.text("+10 seconds", size: 34, x: Double(baseWidth) / 2, y: 580)
    painter.text("200 coins", size: 34, x: Double(baseWidth) / 2, y: 640)
  case .shop:
    drawHUD(state, painter: painter, timer: false, levelLabel: false)
    painter.text("SHOP", size: 80, x: Double(baseWidth) / 2, y: 180)
    painter.text("Starter Bundle 500", size: 40, x: Double(baseWidth) / 2, y: 480)
    painter.text("No Ads 900", size: 40, x: Double(baseWidth) / 2, y: 640)
  case .loading:
    painter.text("Loading...", size: 40, x: Double(baseWidth) / 2, y: 560)
  }
}

// MARK: - Sound

/// One sample of the session's sound: a quiet noise bed plus the result jingles.
struct Soundtrack {
  let jingles: [(start: Int, kind: String)]   // start in samples
  var noise = SeededRandom(state: 99)

  static let winNotes: [Double] = [523.25, 659.25, 783.99]   // C, E, G rising
  static let failNotes: [Double] = [392.0, 261.63]           // G, C falling
  static let noteSamples = Int(audioSampleRate * 0.15)

  mutating func sample(_ index: Int) -> Float {
    var value = noiseBedAmplitude * (Float(noise.next(below: 2001)) / 1000 - 1)
    for jingle in jingles where index >= jingle.start {
      let notes = jingle.kind == "win" ? Soundtrack.winNotes : Soundtrack.failNotes
      let offset = index - jingle.start
      let note = offset / Soundtrack.noteSamples
      if note < notes.count {
        value += jingleAmplitude * Float(sin(2 * Double.pi * notes[note] * Double(offset) / audioSampleRate))
      }
    }
    return value
  }
}

// MARK: - Writing a video file

func evenPixels(_ value: Double) -> Int { return max(2, Int((value / 2).rounded()) * 2) }

func makeWriter(url: URL, storedWidth: Int, storedHeight: Int, rotate: Bool, withAudio: Bool,
                creationDate: String?) throws -> (AVAssetWriter, AVAssetWriterInput, AVAssetWriterInputPixelBufferAdaptor, AVAssetWriterInput?) {
  try? FileManager.default.removeItem(at: url)
  let writer = try AVAssetWriter(outputURL: url, fileType: .mp4)
  let video = AVAssetWriterInput(mediaType: .video, outputSettings: [
    AVVideoCodecKey: AVVideoCodecType.h264, AVVideoWidthKey: storedWidth, AVVideoHeightKey: storedHeight,
    AVVideoCompressionPropertiesKey: [AVVideoMaxKeyFrameIntervalKey: keyFrameInterval]])
  video.expectsMediaDataInRealTime = false
  if rotate {
    video.transform = CGAffineTransform(a: 0, b: 1, c: -1, d: 0, tx: CGFloat(storedHeight), ty: 0)
  }
  let adaptor = AVAssetWriterInputPixelBufferAdaptor(assetWriterInput: video, sourcePixelBufferAttributes: [
    kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32BGRA,
    kCVPixelBufferWidthKey as String: storedWidth, kCVPixelBufferHeightKey as String: storedHeight])
  writer.add(video)
  var audio: AVAssetWriterInput? = nil
  if withAudio {
    let input = AVAssetWriterInput(mediaType: .audio, outputSettings: [
      AVFormatIDKey: kAudioFormatMPEG4AAC, AVSampleRateKey: audioSampleRate, AVNumberOfChannelsKey: 1,
      AVEncoderBitRateKey: 64000])
    input.expectsMediaDataInRealTime = false
    writer.add(input)
    audio = input
  }
  if let date = creationDate {
    let item = AVMutableMetadataItem()
    item.identifier = .commonIdentifierCreationDate
    item.value = date as NSString
    writer.metadata = [item]
  }
  guard writer.startWriting() else { stop("cannot write \(url.path): \(String(describing: writer.error))") }
  writer.startSession(atSourceTime: .zero)
  return (writer, video, adaptor, audio)
}

/// A PCM buffer of `count` samples starting at sample `offset` of this file.
func audioBuffer(samples: [Float], offset: Int, format: CMAudioFormatDescription) -> CMSampleBuffer {
  var block: CMBlockBuffer?
  let bytes = samples.count * MemoryLayout<Float>.size
  CMBlockBufferCreateWithMemoryBlock(allocator: nil, memoryBlock: nil, blockLength: bytes, blockAllocator: nil,
                                     customBlockSource: nil, offsetToData: 0, dataLength: bytes, flags: 0, blockBufferOut: &block)
  samples.withUnsafeBytes { raw in
    _ = CMBlockBufferReplaceDataBytes(with: raw.baseAddress!, blockBuffer: block!, offsetIntoDestination: 0, dataLength: bytes)
  }
  var buffer: CMSampleBuffer?
  CMAudioSampleBufferCreateReadyWithPacketDescriptions(
    allocator: nil, dataBuffer: block!, formatDescription: format, sampleCount: samples.count,
    presentationTimeStamp: CMTime(value: CMTimeValue(offset), timescale: CMTimeScale(audioSampleRate)),
    packetDescriptions: nil, sampleBufferOut: &buffer)
  return buffer!
}

func pcmFormat() -> CMAudioFormatDescription {
  var description = AudioStreamBasicDescription(
    mSampleRate: audioSampleRate, mFormatID: kAudioFormatLinearPCM,
    mFormatFlags: kAudioFormatFlagIsFloat | kAudioFormatFlagIsPacked, mBytesPerPacket: 4, mFramesPerPacket: 1,
    mBytesPerFrame: 4, mChannelsPerFrame: 1, mBitsPerChannel: 32, mReserved: 0)
  var format: CMAudioFormatDescription?
  CMAudioFormatDescriptionCreate(allocator: nil, asbd: &description, layoutSize: 0, layout: nil, magicCookieSize: 0,
                                 magicCookie: nil, extensions: nil, formatDescriptionOut: &format)
  return format!
}

/// Renders one frame of the full script into a pixel buffer of the stored size.
func render(_ state: FrameState, into buffer: CVPixelBuffer, displayWidth: Int, displayHeight: Int, rotate: Bool) {
  let space = CGColorSpace(name: CGColorSpace.sRGB)!
  let info = CGImageAlphaInfo.premultipliedFirst.rawValue | CGBitmapInfo.byteOrder32Little.rawValue
  CVPixelBufferLockBaseAddress(buffer, [])
  defer { CVPixelBufferUnlockBaseAddress(buffer, []) }
  let base = CVPixelBufferGetBaseAddress(buffer)!
  let rowBytes = CVPixelBufferGetBytesPerRow(buffer)
  if !rotate {
    let context = CGContext(data: base, width: displayWidth, height: displayHeight, bitsPerComponent: 8,
                            bytesPerRow: rowBytes, space: space, bitmapInfo: info)!
    drawFrame(state, painter: Painter(context: context, pixelWidth: displayWidth, pixelHeight: displayHeight))
    return
  }
  // Sideways: draw upright, then copy every pixel to where a 90-degree display rotation reads it.
  let context = CGContext(data: nil, width: displayWidth, height: displayHeight, bitsPerComponent: 8,
                          bytesPerRow: displayWidth * 4, space: space, bitmapInfo: info)!
  drawFrame(state, painter: Painter(context: context, pixelWidth: displayWidth, pixelHeight: displayHeight))
  let upright = context.data!.assumingMemoryBound(to: UInt32.self)
  let stored = base.assumingMemoryBound(to: UInt8.self)
  for storedY in 0..<displayWidth {
    let row = (stored + storedY * rowBytes).withMemoryRebound(to: UInt32.self, capacity: displayHeight) { $0 }
    for storedX in 0..<displayHeight {
      // Stored pixel (x, y) is shown at display (displayWidth - 1 - y, x).
      row[storedX] = upright[storedX * displayWidth + (displayWidth - 1 - storedY)]
    }
  }
}

/// Writes the frames and sound of the session range [startMs, endMs) to one file.
func writePart(script: Script, url: URL, startMs: Int, endMs: Int, options: Options, creationDate: String) async {
  let displayWidth = evenPixels(Double(baseWidth) * options.scale)
  let displayHeight = evenPixels(Double(baseHeight) * options.scale)
  let stored = options.rotate ? (displayHeight, displayWidth) : (displayWidth, displayHeight)
  let (writer, video, adaptor, audio) = try! makeWriter(url: url, storedWidth: stored.0, storedHeight: stored.1,
                                                        rotate: options.rotate, withAudio: true, creationDate: creationDate)
  let firstFrame = startMs * Int(framesPerSecond) / 1000
  let frameCount = (endMs - startMs) * Int(framesPerSecond) / 1000
  let firstSample = startMs * Int(audioSampleRate) / 1000
  let sampleCount = (endMs - startMs) * Int(audioSampleRate) / 1000
  var soundtrack = Soundtrack(jingles: script.jingles.map { (start: $0.ms * Int(audioSampleRate) / 1000, kind: $0.kind) })
  for _ in 0..<firstSample { _ = soundtrack.sample(0) }  // keep the noise sequence continuous across parts
  let format = pcmFormat()
  var nextFrame = 0
  var samplesWritten = 0
  var idle = 0
  while nextFrame < frameCount || samplesWritten < sampleCount {
    var progressed = false
    if nextFrame < frameCount && video.isReadyForMoreMediaData {
      // Frame times in whole frames keep every 100 ms script time on an exact frame boundary.
      let sessionFrame = firstFrame + nextFrame
      let ms = sessionFrame * 1000 / Int(framesPerSecond)
      let state = FrameState(scene: scene(at: ms, in: script), ms: ms, script: script)
      var buffer: CVPixelBuffer?
      CVPixelBufferPoolCreatePixelBuffer(nil, adaptor.pixelBufferPool!, &buffer)
      render(state, into: buffer!, displayWidth: displayWidth, displayHeight: displayHeight, rotate: options.rotate)
      guard adaptor.append(buffer!, withPresentationTime: CMTime(value: CMTimeValue(nextFrame), timescale: framesPerSecond)) else {
        stop("cannot add a video frame: \(String(describing: writer.error))")
      }
      nextFrame += 1
      progressed = true
      if nextFrame == frameCount { video.markAsFinished() }
    }
    if samplesWritten < sampleCount, let input = audio, input.isReadyForMoreMediaData {
      let count = min(audioChunkSamples, sampleCount - samplesWritten)
      var samples = [Float](repeating: 0, count: count)
      for index in 0..<count { samples[index] = soundtrack.sample(firstSample + samplesWritten + index) }
      guard input.append(audioBuffer(samples: samples, offset: samplesWritten, format: format)) else {
        stop("cannot add sound: \(String(describing: writer.error))")
      }
      samplesWritten += count
      progressed = true
      if samplesWritten == sampleCount { input.markAsFinished() }
    }
    if progressed {
      idle = 0
    } else {
      usleep(1000)
      idle += 1
      if idle > writerIdleLimitMilliseconds { stop("the video writer accepted no data for 10 seconds") }
    }
  }
  writer.endSession(atSourceTime: CMTime(value: CMTimeValue(endMs - startMs), timescale: 1000))
  await writer.finishWriting()
  guard writer.status == .completed else { stop("cannot finish \(url.path): \(String(describing: writer.error))") }
}

// MARK: - The truth file

func objectGroups(_ cells: [[Cell]]) -> Int {
  var seen = Set<Int>()
  var groups = 0
  let rows = cells.count, cols = cells[0].count
  for row in 0..<rows {
    for col in 0..<cols {
      guard case .color(let color) = cells[row][col], !seen.contains(row * cols + col) else { continue }
      groups += 1
      var stack = [(row, col)]
      seen.insert(row * cols + col)
      while let (r, c) = stack.popLast() {
        for (dr, dc) in [(0, 1), (1, 0), (0, -1), (-1, 0)] {
          let (nr, nc) = (r + dr, c + dc)
          guard nr >= 0, nr < rows, nc >= 0, nc < cols, !seen.contains(nr * cols + nc),
                cells[nr][nc] == .color(color) else { continue }
          seen.insert(nr * cols + nc)
          stack.append((nr, nc))
        }
      }
    }
  }
  return groups
}

func boardTruth(_ cells: [[Cell]]) -> [String: Any] {
  var colors: [String: Int] = [:]
  var blockers: [String: Int] = [:]
  var empty = 0
  for row in cells {
    for cell in row {
      switch cell {
      case .empty: empty += 1
      case .color(let index): colors[cellPalette[index].name, default: 0] += 1
      case .blocker(let name): blockers[name, default: 0] += 1
      }
    }
  }
  return ["rows": cells.count, "cols": cells[0].count, "cells": cells.map { $0.map { $0.truthName } },
          "color_counts": colors, "blocker_counts": blockers, "object_count": objectGroups(cells), "empty_cells": empty]
}

/// The last 4-per-second sampling instant before `ms` (part boundaries are whole seconds).
let truthSamplingStepMs = 250
func lastInstant(before ms: Int) -> Int { return ((ms - 1) / truthSamplingStepMs) * truthSamplingStepMs }

func attemptTruth(_ attempt: AttemptTruth, script: Script) -> [String: Any] {
  let firstPlay = attempt.playSegments.first!.start
  let lastPlay = attempt.playSegments.last!.end
  let playMs = attempt.playSegments.reduce(0) { $0 + $1.end - $1.start }
  let finalInstant = lastInstant(before: lastPlay)
  var elapsedAtFinal = 0
  for segment in attempt.playSegments where segment.start <= finalInstant {
    elapsedAtFinal += min(finalInstant, segment.end) - segment.start
  }
  let cleared = attempt.clearOrder.indices.filter { clearTime($0) <= elapsedAtFinal }.count
  let lastScene = script.scenes.last(where: { $0.attempt == attempt.index - 1 && $0.kind == .play })!
  // The timer as shown on the last sampled play frame (a tick exactly at the end is never seen).
  let timerEnd = lastScene.timerAtStart! - (finalInstant - lastScene.startMs) / 1000
  let blockers = Array(Set(attempt.board.flatMap { $0 }.compactMap { cell -> String? in
    if case .blocker(let name) = cell { return name }
    return nil
  })).sorted()
  var truth: [String: Any] = [
    "index": attempt.index, "level": attempt.level.number, "level_source": attempt.levelSource,
    "try": attempt.tryNumber, "start_ms": firstPlay, "end_ms": lastPlay, "result": attempt.result,
    "end_reason": attempt.endReason, "continues": attempt.continues, "play_ms": playMs,
    "difficulty": attempt.level.difficulty, "timer_start": attempt.level.timerSeconds, "timer_end": timerEnd,
    "boosters_used": attempt.boostersUsed, "blockers": blockers, "board": boardTruth(attempt.board),
    "cleared_cells": cleared,
  ]
  truth["result_ms"] = attempt.resultMs.map { $0 as Any } ?? NSNull()
  return truth
}

func screensTruth(_ script: Script, boundaries: [Int]) -> [[String: Any]] {
  var screens: [[String: Any]] = []
  for scene in script.scenes {
    let level: Any = (scene.kind == .play || scene.kind == .tutorial) && (scene.level?.showsLabel ?? false)
      ? scene.level!.number as Any : NSNull()
    var start = scene.startMs
    for boundary in boundaries where boundary > scene.startMs && boundary < scene.endMs {
      screens.append(["screen": scene.kind.ruleName, "role": scene.kind.role, "start_ms": start, "end_ms": boundary, "level": level])
      start = boundary
    }
    screens.append(["screen": scene.kind.ruleName, "role": scene.kind.role, "start_ms": start, "end_ms": scene.endMs, "level": level])
  }
  return screens
}

func writeTruth(_ script: Script, url: URL, parts: [(file: String, start: Int, end: Int)], options: Options) {
  let width = evenPixels(Double(baseWidth) * options.scale)
  let height = evenPixels(Double(baseHeight) * options.scale)
  var counters: [String: [[String: Any]]] = [:]
  for change in script.changes {
    counters[change.counter, default: []].append(["ms": change.ms, "value": change.value.map { $0 as Any } ?? NSNull()])
  }
  let economy: [[String: Any]] = script.economy.map { event in
    ["ms": event.ms, "settled_ms": event.settledMs, "counter": "coins", "delta": event.delta, "before": event.before,
     "after": event.after, "screen": event.screen, "level": event.level.map { $0 as Any } ?? NSNull(),
     "attempt": event.attempt.map { $0 as Any } ?? NSNull(), "label": event.label]
  }
  let popups: [[String: Any]] = script.popups.map {
    ["ms": $0.ms, "kind": $0.popup.kind, "name": $0.popup.name, "level": $0.level, "text": $0.popup.lines.joined(separator: " ")]
  }
  var firstLevel: [String: Int] = [:]
  for attempt in script.attempts {
    for row in attempt.board { for cell in row { if case .blocker(let name) = cell, firstLevel[name] == nil { firstLevel[name] = attempt.level.number } } }
  }
  let words = script.adWinWords!
  let loading = script.scenes.first(where: { $0.kind == .loading })!
  let dashes = script.changes.first(where: { $0.counter == "coins" && $0.value == nil })!
  var coverage: [[String: Any]] = [
    ["kind": "unmatched_frames", "start_ms": loading.startMs, "end_ms": loading.endMs],
    ["kind": "counter_unreadable", "start_ms": dashes.ms, "end_ms": dashes.ms + 1000],
    ["kind": "state_correction", "start_ms": words.start, "end_ms": words.end],
  ]
  for attempt in script.attempts where attempt.result == "unknown" || attempt.result == "open" {
    coverage.append(["kind": "attempt_without_result", "attempt": attempt.index])
  }
  for attempt in script.attempts where attempt.levelSource != "label" {
    coverage.append(["kind": "level_assumed", "attempt": attempt.index])
  }
  for part in parts.dropFirst() {
    coverage.append(["kind": "recording_boundary", "start_ms": part.start])
  }
  var palette: [String: [Int]] = [:]
  for entry in cellPalette { palette[entry.name] = entry.color.json }
  let truth: [String: Any] = [
    "video": ["width": width, "height": height, "fps": Int(framesPerSecond), "duration_ms": script.durationMs,
              "recorded": firstPartCreationDate,
              "parts": parts.map { ["file": $0.file, "start_ms": $0.start, "end_ms": $0.end, "gap_ms": 0] }],
    "screens": screensTruth(script, boundaries: parts.dropFirst().map { $0.start }),
    "attempts": script.attempts.map { attemptTruth($0, script: script) },
    "counters": counters,
    "economy": economy,
    "popups": popups,
    "boosters": ["Hammer", "Shuffle", "Bomb"].map { ["name": $0, "type": "Gameplay", "first_level": 1] },
    "blockers": firstLevel.keys.sorted().map { ["name": $0, "first_level": firstLevel[$0]!] },
    "corrections": [["start_ms": words.start, "end_ms": words.end, "observed": "complete", "corrected": "ad"]],
    "coverage": coverage,
    "palette": palette,
    "audio": script.jingles.map { ["ms": $0.ms, "kind": $0.kind] },
  ]
  let data = try! JSONSerialization.data(withJSONObject: truth, options: [.prettyPrinted, .sortedKeys])
  try! data.write(to: url)
}

// MARK: - The full script

/// Part boundaries: the session cut into `parts` pieces at whole seconds. Each cut is moved into
/// the middle of the play stretch nearest to it, so a level continues across the two files (the
/// way a recording that was stopped and restarted mid-level looks).
func partRanges(script: Script, parts: Int) -> [(start: Int, end: Int)] {
  let plays = script.scenes.filter { $0.kind == .play }
  var edges = [0]
  for number in 1..<max(parts, 1) {
    let wanted = script.durationMs * number / parts
    let nearest = plays.min(by: { abs(($0.startMs + $0.endMs) / 2 - wanted) < abs(($1.startMs + $1.endMs) / 2 - wanted) })!
    edges.append(((nearest.startMs + nearest.endMs) / 2 / 1000) * 1000)
  }
  edges.append(script.durationMs)
  return (0..<parts).map { (start: edges[$0], end: edges[$0 + 1]) }
}

func creationDate(offsetMs: Int) -> String {
  let formatter = ISO8601DateFormatter()
  let start = formatter.date(from: firstPartCreationDate)!
  return formatter.string(from: start.addingTimeInterval(Double(offsetMs) / 1000))
}

func writeFull(_ options: Options) async {
  let script = buildScript()
  let folder = URL(fileURLWithPath: options.outputDirectory, isDirectory: true)
  var parts: [(file: String, start: Int, end: Int)] = []
  for (number, range) in partRanges(script: script, parts: options.parts).enumerated() {
    let file = options.parts == 1 ? "\(options.name).mp4" : "\(options.name)_part\(number + 1).mp4"
    await writePart(script: script, url: folder.appendingPathComponent(file), startMs: range.start, endMs: range.end,
                    options: options, creationDate: creationDate(offsetMs: range.start))
    parts.append((file: file, start: range.start, end: range.end))
    print("wrote \(folder.appendingPathComponent(file).path): \(String(format: "%.1f", Double(range.end - range.start) / 1000)) s")
  }
  writeTruth(script, url: folder.appendingPathComponent("\(options.name).truth.json"), parts: parts, options: options)
  print("wrote \(folder.appendingPathComponent("\(options.name).truth.json").path)")
}

// MARK: - The classic script of GameDecon 0.1 (kept exactly as it was drawn then)

func writeClassic(_ options: Options) async {
  let W = 540, H = 1170, FPS: Int32 = 30
  let out = URL(fileURLWithPath: options.outputDirectory).appendingPathComponent("\(options.name).mp4")
  try? FileManager.default.removeItem(at: out)
  let writer = try! AVAssetWriter(outputURL: out, fileType: .mp4)
  let input = AVAssetWriterInput(mediaType: .video, outputSettings: [AVVideoCodecKey: AVVideoCodecType.h264, AVVideoWidthKey: W, AVVideoHeightKey: H])
  let adaptor = AVAssetWriterInputPixelBufferAdaptor(assetWriterInput: input, sourcePixelBufferAttributes: [
    kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32BGRA, kCVPixelBufferWidthKey as String: W, kCVPixelBufferHeightKey as String: H])
  writer.add(input); writer.startWriting(); writer.startSession(atSourceTime: .zero)
  let scenes: [(seconds: Double, kind: String, level: Int)] = [
    (3, "home", 1), (8, "play", 1), (2, "complete", 1), (2, "home", 2), (6, "play", 2), (2, "failed", 2),
    (7, "play", 2), (2, "complete", 2), (3, "shop", 3)]
  func text(_ ctx: CGContext, _ s: String, _ size: CGFloat, _ x: CGFloat, _ yFromTop: CGFloat, center: Bool = true) {
    let font = CTFontCreateWithName("Helvetica-Bold" as CFString, size, nil)
    let attr = NSAttributedString(string: s, attributes: [NSAttributedString.Key(kCTFontAttributeName as String): font,
                                                           NSAttributedString.Key(kCTForegroundColorAttributeName as String): CGColor(gray: 1, alpha: 1)])
    let line = CTLineCreateWithAttributedString(attr)
    let width = CTLineGetTypographicBounds(line, nil, nil, nil)
    ctx.textPosition = CGPoint(x: center ? x - CGFloat(width) / 2 : x, y: CGFloat(H) - yFromTop)
    CTLineDraw(line, ctx)
  }
  var frame: Int64 = 0
  for sc in scenes {
    for i in 0..<Int(sc.seconds * Double(FPS)) {
      while !input.isReadyForMoreMediaData { usleep(1000) }
      var pb: CVPixelBuffer?
      CVPixelBufferPoolCreatePixelBuffer(nil, adaptor.pixelBufferPool!, &pb)
      CVPixelBufferLockBaseAddress(pb!, [])
      let ctx = CGContext(data: CVPixelBufferGetBaseAddress(pb!), width: W, height: H, bitsPerComponent: 8, bytesPerRow: CVPixelBufferGetBytesPerRow(pb!),
                          space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.premultipliedFirst.rawValue | CGBitmapInfo.byteOrder32Little.rawValue)!
      let colors: [String: (CGFloat, CGFloat, CGFloat)] = ["home": (0.12, 0.45, 0.55), "play": (0.15, 0.18, 0.32), "complete": (0.16, 0.55, 0.3),
                                                           "failed": (0.6, 0.16, 0.2), "shop": (0.5, 0.32, 0.1)]
      let c = colors[sc.kind]!
      ctx.setFillColor(CGColor(red: c.0, green: c.1, blue: c.2, alpha: 1)); ctx.fill(CGRect(x: 0, y: 0, width: W, height: H))
      switch sc.kind {
      case "home": text(ctx, "PLAY", 90, CGFloat(W) / 2, 700); text(ctx, "Coins 1250", 30, 30, 60, center: false)
      case "play":
        text(ctx, "Level \(sc.level)", 34, CGFloat(W) - 150, 60, center: false)
        // moving blocks so consecutive frames really differ
        let t = CGFloat(i) / CGFloat(FPS)
        for k in 0..<6 {
          ctx.setFillColor(CGColor(red: 0.9, green: 0.5 + 0.08 * CGFloat(k), blue: 0.2, alpha: 1))
          ctx.fill(CGRect(x: 40 + (CGFloat(k) * 80 + t * 60).truncatingRemainder(dividingBy: CGFloat(W - 100)), y: 300 + CGFloat(k) * 90, width: 60, height: 60))
        }
      case "complete": text(ctx, "LEVEL COMPLETE!", 54, CGFloat(W) / 2, 560); text(ctx, "Level \(sc.level)", 34, CGFloat(W) - 150, 60, center: false)
      case "failed": text(ctx, "LEVEL FAILED", 60, CGFloat(W) / 2, 560); text(ctx, "Try again", 40, CGFloat(W) / 2, 700)
      default: text(ctx, "SHOP", 80, CGFloat(W) / 2, 220); text(ctx, "Starter Bundle", 44, CGFloat(W) / 2, 520); text(ctx, "No Ads", 44, CGFloat(W) / 2, 680)
      }
      CVPixelBufferUnlockBaseAddress(pb!, [])
      adaptor.append(pb!, withPresentationTime: CMTime(value: frame, timescale: FPS))
      frame += 1
    }
  }
  input.markAsFinished()
  await writer.finishWriting()
  print("wrote \(out.path): \(frame) frames, \(Double(frame) / Double(FPS))s")
}

// MARK: - Entry point

let options = parseOptions(Array(CommandLine.arguments.dropFirst()))
try? FileManager.default.createDirectory(atPath: options.outputDirectory, withIntermediateDirectories: true)
if options.script == "classic" {
  await writeClassic(options)
} else {
  await writeFull(options)
}
