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
  screen. (c) An observed win or fail frame is never relabelled, except by T3's impossible
  case. The state machine never creates a win or fail frame. Every relabelled stretch gives one
  `Correction` and one `state_correction` coverage item.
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
  never yields a value (status `clipped`). A text rejected only for low confidence gives
  status `low_confidence` with the raw text kept. The level label is matched on the text as
  written and then on the repaired token; a repaired level caps the attempt at medium.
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
     may come between) -> `ad_reward`. A rise after an ad and then longer play or menus is not
     called an ad reward: it is `gain` (or `level_reward`) with a note that it may come from either;
  7. a rise that starts on a win screen, or first shows after one with the counter hidden in
     between, or comes within 10 s after a win with no play since (the reward added on the next
     menu) -> `level_reward` (attributed to the won attempt);
  8. otherwise `gain` or `spend`.
  Confidence is high only when `hidden_ms` is at most two sampling steps; otherwise medium with
  "the counter was not visible for N s before this change; several changes may be combined",
  and low when more than one screen role lies in between. An event whose before or after has
  `resolution` > 1 is low with "balance shown rounded to the nearest N".
- **Per-attempt facts (`features.py`), shared with the demo truth.** The window of an attempt
  is [`window_start`, `result_end`]. `timer_start` = the highest ok timer reading in the first
  2000 ms of play; `timer_end` = the last ok timer reading on a play line of the attempt (never
  a result-screen reading); both with evidence frames. Difficulty = the label whose text
  matches inside `difficulty.box` on any line of the window, longest text first; otherwise the
  default. `difficulty.default` and the label names must be Normal, Hard or Very Hard (the
  workbook's fixed list); on-screen texts are mapped to them in the rules. A booster is used
  when its count drops inside the window (`count_drop`), its overlay text appears (`overlay`),
  or an economy event is labelled `booster:<name>` (`price_paid`). A popup is one run of a
  `tutorial.screens` screen; its text is the texts inside `tutorial.box` from top to bottom
  joined by single spaces; it belongs to the blocker or booster whose name occurs in the text
  (any case), else `popup_unassigned`. First level of a blocker = the first level whose layout
  contains it; of a booster = the first level where its count is readable or its popup appears.
- **Level rows.** In order of first appearance. `final_attempt` = the level's last winning
  attempt, else its last attempt (Notes: "not completed in this recording"). A booster is TRUE
  when used in any attempt of the level, a blocker when seen in any attempt, None when it could
  not be determined for any attempt. Each attempt with level None gets its own row with a blank
  level. `clip` = the final attempt's clip. Notes is pre-filled with the attempt results in
  order and one plain sentence, with the time, per problem.
