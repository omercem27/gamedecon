// The skip-unchanged rule: when may scan copy a region's previous texts instead of reading it again?
//
// The rule is deliberately cautious, because a wrong copy silently repeats a wrong value:
//  1. A region is compared with the frame on which it was last really read, never with the
//     previous frame, so a slow fade cannot drift through unnoticed.
//  2. After a change the next sampled frame is read as well (the confirmation read): the first
//     frame after a screen change is the worst-encoded one and is the most likely to be misread.
//     Copying starts only when two reads in a row returned the same strings.
//  3. A copied region is read anyway every `auditMilliseconds` (the audit) and compared with the copy.
// The state machine below only compares brightness planes, so it is tested with made-up ones.
import Foundation

/// A 2x2-pixel cell counts as changed when its mean brightness moved by more than this (0-255).
/// Measured on test recordings: codec noise on a static label stays below it.
let skipCellThreshold = 24
/// A region counts as changed when at least this many cells changed. Measured: the weakest real
/// change (one 12-pixel digit turning from 3 to 8) moves 5 cells; a static label moves 0 or 1.
let skipMinimumChangedCells = 2

/// What scan does with one region of one new stored frame.
enum RegionDecision: Equatable {
  /// The region has not been read yet in this run (or its last read failed).
  case readFirst
  /// The pixels changed since the last read.
  case readChanged
  /// The pixels did not change, but the last read has not been confirmed by a second one yet.
  case readToConfirm
  /// Nothing changed for `auditMilliseconds`: read anyway and compare with the copy.
  case readToAudit
  /// Nothing changed: use the texts of the last read.
  case copy

  var isRead: Bool { return self != .copy }
}

/// The memory scan keeps for one region while skip-unchanged is on.
struct RegionSkipState {
  /// Brightness of the region on the frame that was last really read.
  private var reference: LumaPlane?
  /// The strings returned by the last read, in order.
  private var lastStrings: [String] = []
  /// True until two reads in a row returned the same strings.
  private var awaitingConfirmation = true
  /// When the region was last really read (video time).
  private var lastReadMilliseconds = 0

  /// Decides what to do with the region on a new stored frame shown at `milliseconds`.
  /// `auditMilliseconds` of 0 switches audits off.
  func decide(plane: LumaPlane, milliseconds: Int, auditMilliseconds: Int) -> RegionDecision {
    guard let reference = reference else { return .readFirst }
    let changedCells = changedCellCount(reference, plane, cellThreshold: skipCellThreshold,
                                        stopAt: skipMinimumChangedCells)
    if changedCells >= skipMinimumChangedCells { return .readChanged }
    if awaitingConfirmation { return .readToConfirm }
    if auditMilliseconds > 0 && milliseconds - lastReadMilliseconds >= auditMilliseconds { return .readToAudit }
    return .copy
  }

  /// Records a finished read. Returns true when this was an audit and its strings differ from the
  /// copy that had been used since the previous read (an audit mismatch).
  mutating func recordRead(_ decision: RegionDecision, plane: LumaPlane, strings: [String],
                           milliseconds: Int) -> Bool {
    let sameAsLastRead = strings == lastStrings
    switch decision {
    case .readFirst, .readChanged:
      // The picture is new: whatever was read before says nothing about this read.
      awaitingConfirmation = true
    case .readToConfirm:
      awaitingConfirmation = !sameAsLastRead
    case .readToAudit:
      awaitingConfirmation = !sameAsLastRead
    case .copy:
      return false
    }
    reference = plane
    lastStrings = strings
    lastReadMilliseconds = milliseconds
    return decision == .readToAudit && !sameAsLastRead
  }

  /// Forgets everything after a failed read, so the next frame is read from scratch.
  mutating func reset() {
    self = RegionSkipState()
  }
}
