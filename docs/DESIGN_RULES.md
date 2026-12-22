# GameDecon design rules

The rules the analysis follows, written down so that the code, the tests and the demo's
truth file agree on them. Every timeline rule (T1-T8) has a unit test in
`tests/test_timeline.py`; the number, counter and economy rules are tested in
`tests/test_numbers.py` and `tests/test_economy.py`.

## Time, sessions and traceability

- Videos given on the command line are `v1`, `v2`, ... in that order and form one session.
  Frames are ordered by (video index, ms), never by video name. `session_ms` = sum of the
  durations of the earlier videos + `ms`.
- **Durations**: a line stands for the time until the next line of the same video (the last
  line: until `duration_ms`, or `end_ms` of a partial scan). `ScreenRun.duration_ms`,
  `Attempt.play_ms` and `total_ms` are sums of these; the run durations of one video add up to
  its scanned time exactly (unit-tested). All thresholds are times, never line counts.
- A pause between lines longer than twice the sampling step (an unfinished scan, `--start/--end`,
  a version-1 file) is a `timeline_gap`; so is a stretch of unmatched frames longer than
  `coverage_gap_ms` (rules, default 3000). `share_unmatched` is time-weighted.
- **File boundaries**: screen runs never span files. `VideoInfo.gap_before_ms` = start of this
  video - end of the previous one, known only when both `recorded` values come from metadata
  and the result is plausible (>= -1000 ms). An attempt continues across a boundary when the
  gap is known and <= `max_gap_ms`; when the gap is unknown it continues with confidence at
  most medium and the problem "continues across two recording files"; when the gap is known
  and larger it ends with result `open` and a new attempt starts. Every boundary adds a
  `recording_boundary` coverage item with the gap. A counter whose value differs across a
  non-contiguous boundary gives an event labelled `between_recordings` (confidence low).
- Every row that describes something that happened carries a `FrameRef`. CSV rows show `video`,
  `time` (reading aid, `M:SS.s`, built from whole tenths rounded half up with carry),
  `session_time` and `frame` (the exact key). Rows that can cross a boundary also have
  `end_video`. Exported to `OUT/frames/`: the frames named in attempts.csv, economy.csv,
  coverage.csv and levels.csv and the first frame of each correction. Frames named only in
  frames.csv and counters.csv are regenerated on demand with `gamedecon frame`.

### Timeline rules (normative; each has a unit test)

- **T1 Roles.** Role lists in the rules: `play_screens` (default `[default_with_level]`),
  `win_screens`, `fail_screens`, `shop_screens`, `ad_screens`, `menu_screens`,
  `overlay_screens`, `continue_screens`. A screen name in two lists is a RulesError; a screen in
  none has role `other`. `ScreenRun.role` (play | win | fail | overlay | continue | shop | ad |
  menu | other) is filled by timeline.py; writers never derive roles.
- **T2 What the state machine may change.** (a) Frames with an error or the default
  (unmatched) screen may be relabelled. (b) A stretch of at most `flicker_ms` (default 750) of
  a non-result screen between two stretches of the same observed screen and level takes that
  screen. Only with `"level": {"none": true}`, being unmatched is not a screen that could go on
  behind another one: a short stretch that a rule recognised (any role but play) between two
  unmatched ones keeps its screen. It counts in the time split and its counters are read, but
  it may be a misread inside an unmatched ad, so it is marked (`restored`) and does not decide:
  no ad view starts from it (it counts as unrecognised there), it makes no rise an `ad_reward`
  and hides no continue, and no counter learns from it on which screens it is shown. T3 judges
  the unmatched stretch as a whole. A default screen that the author named by a screen rule or
  gave a role is a screen like any other. (c) An observed win or fail frame is never relabelled,
  except by T3's impossible case. The state machine never creates a win or fail frame. Every
  relabelled stretch gives one `Correction` and one `state_correction` coverage item.
- **T3 A result screen while no attempt is open.**
  - Same role as the result that ended the previous attempt, with no play or menu frame in
    between: it is the same result (the banner was re-read); no new attempt. The attempt's
    `result_end` moves to it only when nothing else was seen in between: a result shown again
    after an ad or a shop does not stretch the attempt (or its clip) over that ad.
  - Different role from the previous attempt's result, with no play frame and no unmatched
    stretch of at least `min_play_ms` in between: impossible (the brief's "fail -> win with no
    play in between"). The stretch is relabelled (to the enclosing screen when both neighbours
    agree, else to the default screen), with a Correction and a `state_correction` item of
    severity problem.
  - Otherwise, when an unmatched stretch of at least `min_play_ms` lies directly before it:
    that stretch is taken as play (relabelled, Correction "play assumed before a result"), and
    the attempt is built from it with confidence low and coverage `result_without_play`. This
    is also how games that never show a level number or a recognisable play screen get their
    attempts.
  - Otherwise (for example the recording starts on a result screen): an attempt with
    `play_ms` 0, start = result frame, confidence low, coverage `result_without_play`.
- **T4 What ends an attempt.** The first win or fail run (a single line is enough; confidence
  medium when the result was seen on one line only); a play run with a different level number
  (result `unknown`, end_reason `level_changed`); a menu-role run of at least `min_play_ms`
  (result `unknown`, end_reason `left_to_menu`); a non-contiguous file boundary or the end of
  the session (result `open`, end_reason `recording_ended`). Play runs of the same level are
  joined across overlay, continue, ad, shop and other runs, never across a menu run.
  A play run shorter than `min_play_ms` that does not belong to an attempt is kept in
  screens.csv and reported as `short_play_ignored`.
  With `"level": {"next_level_is_win": true}` an attempt ended by a level number exactly one
  higher is a `win`, end_reason `next_level_opened`, confidence medium, without a result frame,
  and the window of the next attempt starts after its last play run. It stays `unknown` when
  the number jumped or fell, when the new number has no attempt of its own, when the old level
  is played again right after it and the new one was not won (the number may be a misread,
  whatever ended its attempt), and when a continue offer was still open.
- **Recording edges.** An attempt still running when the recording ends is `open`. An attempt
  that is already running when the recording starts keeps its result but is flagged
  (`attempt_cut_by_recording`, confidence medium): its play time is incomplete.
- **T5 Continues.** Play resuming after a continue-role run adds 1 to `Attempt.continues`. An
  attempt that ends by T4 straight after a continue run without a fail screen gets result
  `fail`, end_reason `continue_declined`, confidence medium.
- **T6** Play of the same level resuming after a win run with no menu run in between flags both
  attempts low confidence.
- **T7** `play_ms` counts play-role time only. `total_ms` runs from `start` to `result_frame`
  (to `end` when there is no result). `min_play_ms` defaults to 750; `min_play_frames` from
  0.1.0 files is still accepted and converted with the sampling step (with a `rules_warning`).
- **T8 Levels.** The level of an attempt is the most common label on its play frames
  (`level_source` label). Without a label: the previous attempt's level, plus one if that
  attempt was won, when any earlier attempt had a label (`carried`); otherwise `first_level`
  (rules, default 1) plus the number of wins so far (`counted`). Each such attempt adds a
  `level_assumed` item; after an attempt with result `unknown` or `open` the following assumed
  levels are confidence low until a label is read again. `try_number` counts attempts per
  level in session order; attempts with level None are not numbered together.
- Confidence and problems: `Attempt` and `CounterEvent` have `flag(problem, confidence)`, which
  appends the problem and only ever lowers the confidence. No module assigns them directly.

## Numbers, counters, economy and per-attempt facts

- **Number recognition (`numbers.py`).** Split the box text into tokens. A token is number-like
  when it has at least one digit and every other character is a separator, a declared suffix,
  or a look-alike letter (O o D Q -> 0, I l | -> 1, Z -> 2, S -> 5, B -> 8; Cyrillic
  look-alikes are folded to Latin first). Try the token as written; only if it does not parse
  completely, replace the look-alikes and try again (status `repaired`). A number is accepted
  only when it uses the whole token; anything else is `unparsed`, never a number from part of a
  token. Without a suffix every `.`, `,` or space between digits is a grouping mark and must be
  followed by exactly three digits ("1.250" = "1,250" = 1250; "12.5" is unparsed unless
  `decimals`). With a K or M suffix at the end of the token the last separator is the decimal
  mark ("12.5K" = 12500, "1M" = 1000000) and `resolution` records the rounding. A clipped text
  never yields a value (status `clipped`). A unit clock (`h:m:s`) is `unparsed` when the word next
  to it is most likely a misread part of it ("Th 59m 44s"): the lost part is never guessed. Next
  to a clock that is all a `pattern` captures, a separate number is no such part ("5h 10m 3/5"),
  except before a clock without hours, where it may be the lost hour.
  A text rejected only for low confidence gives
  status `low_confidence` with the raw text kept. The level label is matched on the text as
  written and then on the repaired token; a repaired level caps the attempt at medium.
- **Enlarged reading (`zoom.py`, `swift/zoom`; opt-in, rules key `zoom`).** Vision often misses
  a small lone digit on a full frame. Where a counter's screen is showing (after the state
  machine, never on frames taken as an ad) and its box holds no text at all, the box is read
  again, enlarged. The texts are kept in `Frame.enlarged`, apart from `Frame.texts`, so screens,
  levels and other counters never see them, and a reading of the scan is never replaced. A text
  counts only when two views of the crop (different sizes and margins) agree on it and it fits
  the counter's pattern; a digit read upside down is turned back and other turned text is
  dropped. A lone "O" is 0 if the pattern accepts "0". An unchanged box is not read again (the
  skip-unchanged rule); a changing box in which nothing is found is tried once a second, so a
  count can first show up to a second late there. Results are kept per recording and box in
  `OUT/zoom.jsonl`; what cannot be read (a recording that moved) is an `evidence_unavailable`
  warning.
- **Counter cleaning (`counters.py`).** Works on times, per stretch of visibility. A spike is a
  value held for at most `spike_max_ms` (default two sampling steps, at most one second, at
  least one step) that leaves the range of its neighbours by more than twice the step between them
  (equal neighbours, or a digit misread while a balance counts up), or that is more than five
  times above both neighbours or below both; only spikes are removed (`spike_removed`). No median filter (it moves a real
  change one line early). Count-up/down animations apply to kind `currency` only: consecutive
  changes in one direction with less than `settle_ms` (default 750) between them form one
  event. By default only rises are merged (`"animation": "up"`): games count rewards up but
  take spends at once, and five quick purchases in a row must stay five events. A game that
  counts spends down sets `"animation": "both"`; `"none"` merges nothing; during it `value` holds the `before` value and the status is `animating`. Timers and
  moves are never collapsed (a timer that rises after a paid continue is kept as read).
  A currency page that opens may show the balance of an earlier visit first (`stale`): dropped
  when it comes after the counter was hidden, lasts at most 1500 ms (a counter's `stale_ms`),
  equals an earlier balance and lies below both neighbours while the balance rises. With
  `stale_ms` set the page may also count up from the old balance (steps less than `settle_ms`
  apart) and end at exactly the balance from before. A fall that would be labelled `reset` or
  `between_recordings` is never `stale`, however short the lower value shows. A currency
  with `"only_rises": true` never falls: a lower value is `out_of_order` and dropped (one
  `counter_out_of_order` coverage item), except where a drop would be labelled `reset` or
  `between_recordings`. The high value is dropped instead, as a misread, when at least two
  rising lower values follow, each stays for `settle_ms`, they show longer in all than the high
  one did, and the balance does not go on from the high one later.
  Not implemented yet: marking copied readings as `suspect` after an audit mismatch; audit
  mismatches are listed in the coverage report instead. Invariants: `CounterEvent.frame`
  shows a raw value different from `before`; `settled` shows `after`; before + delta = after;
  per counter, first value + sum of deltas = last value.
- **Economy events (`economy.py`).** `screen` is the screen of `frame`. `attempt_index` is the
  attempt whose span from `window_start` to `result_end` contains `frame`; `level` is that
  attempt's level (never the frame's own label). Label, first match wins:
  1. the change spans a non-contiguous file boundary -> `between_recordings`;
  1b. a drop on, or right after, one of the `reset_screens` (a prestige or rebirth that takes
     the currency away) -> `reset`. Like `between_recordings`, it counts as neither earned nor
     spent;
  2. a drop equal to the price of exactly one booster that has a use within `settle_ms`, or (no
     use seen) on a play or overlay screen equal to the price of exactly one booster ->
     `booster:<name>`;
  3. a drop whose frame is on a continue screen, or within `settle_ms` after one, or whose
     previous reading was on a continue offer with no shop in between ->  `continue` (attributed
     to the attempt of the offer);
  4. a drop on a shop screen -> `purchase`;
  5. any other drop inside an attempt -> `in_level_spend`;
  6. a rise on an ad screen, or seen within 5 s after the end of an ad run (a short bonus popup
     may come between) -> `ad_reward`. A rise after an ad and then longer play or menus, or
     after 5 s or more of play before the ad, all with the counter hidden, is not called an ad
     reward: it is `gain` (or `level_reward`) with a note that it may come from either. A
     balance seen no longer than a page may show an old one (`stale_ms`) does not count as seen;
  7. a rise that starts on a win screen, or first shows after one with the counter hidden in
     between, or comes within 10 s after a win with no play since (the reward added on the next
     menu), or shows on a play screen at most 1 s before the win screen of its own attempt
     (the reward added at the last move) -> `level_reward` (attributed to the won attempt). When
     the counter rises again on that attempt's win screens, or within 10 s after them with no
     play since and not from an ad, that later rise is the reward and the one before the banner
     stays `gain`. With `next_level_is_win`, where no win screen is seen, the rise nearest to the
     opening of the next level, from 1 s before the end of the won attempt's play to 1 s into
     the next one, is `level_reward` of the won attempt, with medium confidence;
  7b. a rise within 5 s after an ad on the screen that follows it, when that same screen first
     showed the balance from before the ad (or the balance was never seen before it and the ad
     is in the same recording), no play or result came in between and no other
     currency fell at that moment (an exchange) -> `ad_reward`; with 5 s or more of hidden play
     before the ad it stays `gain` with a note;
  8. otherwise `gain` or `spend`.
  A screen rule with a `reward` names the source of the next rise (`CounterEvent.source`): the
  first rise in the same file of exactly the amount read on the popup, at most 120 s after it;
  or, when the popup shows no amount, the first rise within 10 s. An amount that was seen but
  could not be read names no source; that first rise gets a note. The amount may use the default
  suffixes and those of its counter. A popup that comes back with the same amount (or none read
  on one side), with no rise of its counter and no play in between, is one popup. It never
  changes a label.
  Confidence is high only when `hidden_ms` is at most two sampling steps; otherwise medium with
  "the counter was not visible for N s before this change; several changes may be combined",
  and low when more than one screen role lies in between. An event whose before or after has
  `resolution` > 1 is low with "balance shown rounded to the nearest N".
- **Ads watched (`summary.py`).** Ad runs in a row are one ad, also across up to 3 s of
  unrecognised screens. An ad that follows another one within 15 s with only menus or other
  screens between is counted as a new ad and listed as `ad_may_continue` (info): an ad left and
  opened again cannot be told from two ads by its time. More than three places give one item.
- **Cycles (`cycles.py`).** Only with `"level": {"none": true}` and a currency that has
  `reset_screens`; otherwise `summary.json` has no `cycles` key and the report and workbook no
  table. Each such currency splits the session at its own `reset` events, and at the start of a
  file whose first balance is lower than the last one before it (a reset between two files; one
  after which the balance rose above the old one cannot be seen). Lengths are recorded time;
  `earned` leaves out changes between files. A cycle is cut at its start unless its reset was
  recorded or its first balance is 0, and cut at its end unless the closing reset was recorded.
  Falls on one visit to the reset screen (or within `settle_ms`) with no rise in between are one
  reset: the cycle starts at the first, with the balance after the last. A rise of another
  currency on the frame of the reset, within `settle_ms` after it, or within 5 s while the reset
  screen still shows, is what the balance was exchanged for: it counts in the closed cycle. One
  that shows later counts in the new cycle.
- **Private text (`shown.py`).** Coverage items, the report, the workbook, counters.csv and
  `assess` quote short texts only. A longer text with words in a counter box is "a text that is
  not a number"; when a value was read from it, only the part that is this value stays ("… 1200
  …"). On an unrecognised screen, and on a popup that names no single blocker or booster, it is
  "a longer text". The text of a popup that names one is its description in the workbook, in
  full. Only ocr.jsonl, zoom.jsonl, frames.csv, the discovery and the pictures and clips keep
  everything the screen showed.
- **Per-attempt facts (`features.py`), shared with the demo truth.** The window of an attempt
  is [`window_start`, `result_end`]. `timer_start` = the highest ok timer reading in the first
  2000 ms of play; `timer_end` = the last ok timer reading on a play line of the attempt (never
  a result-screen reading); both with evidence frames. Difficulty = the label whose text
  matches inside `difficulty.box` on any line of the window, longest text first; otherwise the
  default. `counter_start` and `counter_end` of a currency are its first and last balance in the
  window after cleaning; where a reading was rejected (`stale`, `out_of_order`,
  `spike_removed`) the balance read before it counts. `difficulty.default` and the label names must be Normal, Hard or Very Hard (the
  workbook's fixed list); on-screen texts are mapped to them in the rules. A booster is used
  when its count drops inside the window (`count_drop`), its overlay text appears (`overlay`),
  or an economy event is labelled `booster:<name>` (`price_paid`). A popup is one run of a
  `tutorial.screens` screen; its text is the texts inside `tutorial.box` from top to bottom
  joined by single spaces; it belongs to the blocker or booster whose name occurs in the text
  (any case), else `popup_unassigned`. First level of a blocker = the first level whose layout
  contains it or where its popup appears, whichever was played first; of a booster = the first
  level where its count is readable or its popup appears. When only the count says so and an
  earlier level has play lines on which the count was expected (status other than `hidden`) but
  never read, the booster may have been there unread or not available yet: the workbook then
  says "3 or earlier" instead of 3, and an info item `counter_unreadable` names the place to
  check.
- **Boards inside a frame.** When the outer ring of cells is mostly one colour that is in all
  four corners and missing inside, it may be a frame: the ring is kept, not cut off, and the
  board is uncertain, unless the rules settle it: `rows` and `cols` both declared and found, or
  the ring's colour declared in `colors`. A one-colour band beside the grid does not ask for a
  larger box. Only `board.frame_color`, `frame_cells` and `empty_color` make the reader look for the board
  inside its frame: the outer edges of the frame leave a few possible grids, and the one whose
  cells are each one colour is taken when it is clearly better than the next. Any cell that is
  not one colour makes the board uncertain. So does a cell of the frame's colour without
  background in it, beside it or in the next cell outside (a block may have that colour; a gap in the board
  so narrow that the frame fills it looks the same), and anything but background over a good
  part of a side outside the frame that was found (gates can hide the frame, and a row with it).
  "Did not hold still" is said only when the picture of the chosen board differs from the frame
  before it.
- **Level rows.** In order of first appearance. `final_attempt` = the level's last winning
  attempt, else its last attempt (Notes: "not completed in this recording", or, when the next
  level opened straight after an attempt without a result screen, that it may have been
  completed). A booster is TRUE when used in any attempt of the level, a blocker when seen in
  any attempt or introduced by its popup in that level; None when it could not be determined
  for any attempt, which is always so for a blocker without an icon that no popup named. Each attempt with level None gets its own row with a blank
  level. `clip` = the final attempt's clip. Notes is pre-filled with the attempt results in
  order and one plain sentence, with the time, per problem.
