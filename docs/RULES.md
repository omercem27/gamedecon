# Writing rules for a game

Every game looks different, so everything about a game lives in a JSON rules file, never in
the code. `examples/rules.example.json` is a complete, commented example for the demo game.
Boxes are `[x1, y1, x2, y2]` as fractions of the screen from 0 to 1, with the origin at the
top-left corner. Patterns are case-insensitive regular expressions. Keys that start with an
underscore are comments.

- **`level`**: where the level number is (`box`) and a `pattern` whose first group is the
  number. When the game never shows a number, leave the pattern out: levels are counted from
  the wins, starting at `first_level` (1). A game with no levels at all (a hub or rewarded
  app) sets `"none": true`: play screens then count as play time, but no attempts and no
  level rows are made.
- **`screens`**: checked from top to bottom, the first match wins. A screen matches when any
  of its `text` patterns matches a text inside its `box` (`"all": true` needs all of them).
  `only_without_level` skips the rule while a level number is visible. Several rules may share
  one name, to recognise one screen in two ways (two boxes or two texts); `check-rules` notes
  it, in case it is a typo.
- **`default`** (`"other"`): the name of a frame no rule matches; its time is "Unrecognised".
  **`default_with_level`** (`"play"`): the name of such a frame when it shows a level number.
- **Roles**: `win_screens`, `fail_screens`, `menu_screens`, `shop_screens`, `ad_screens`,
  `overlay_screens` (popups during a level), `continue_screens` (the "continue?" offer),
  `play_screens`. Roles are how GameDecon knows what a screen means.
- **`counters`**: numbers to follow. Each counter has these keys:
  - `name`, and `kind`: `currency` (its changes become the economy), `timer`, `moves` or
    `other`. For `moves` and `other`, `counter_start:NAME` is the first value in play and
    `counter_end:NAME` the last one; for `moves` the result screen is read too, where the
    last move often shows first.
  - `box` (where the number is) and/or `pattern` (the text around it, with `{number}` where
    the number is, for example `"^({number})\\s*/\\s*10$"` for "7 / 10"). A text in the box
    that does not match the pattern at all is taken as something else passing through the
    box, not as an unreadable counter.
  - `boxes`: a box per screen, for a counter that sits somewhere else on some screens, for
    example `{"start": [0.7, 0.08, 0.86, 0.13]}`; `box` is used on every other screen.
  - `screens`: the screens where the counter is shown. Without it, GameDecon learns them from
    the recording. Set it when another number sits in the same box on some screens (a refill
    timer, a mini-game score).
  - `suffixes`: the suffix letters the counter may show, matched as written. The default is
    `"KMk"`, so "12.5K", "1M" and "12.5k" are read. A lower-case "m" is left out by default
    because "24m" is usually minutes; a game that writes "1.5m" for millions sets `"KMkm"`.
    `""` turns suffixes off.
  - `decimals`: `true` to read "12.5" without a suffix (off by default, because a number
    that lost its suffix looks the same).
  - `format` for timers: `"m:ss"`, `"seconds"`, or `"h:m:s"` for clocks written with unit
    letters ("0h:14m:30s", "14m 30s").
  - `animation` for currencies: `"up"` (default: rewards count up, spends are taken at once,
    so quick purchases in a row stay separate), `"both"` (the game also counts spends down)
    or `"none"`.
  - `reset_screens` for currencies: this counter's prestige or rebirth screens (see below).

  Numbers like 1,250, 1.250 and 1 250 are understood, and letters that look like digits
  (O, I, S, B) are repaired. A box that shows nothing but the letter "O" reads as 0. "500 O"
  is not read at all (the "O" is most likely a "0" of the same number). A value seen for at
  most two sampling steps whose neighbours agree, or that lies far above or below both
  neighbours, is taken as a misread.
- **`difficulty`**: where the difficulty banner is and which texts mean which difficulty, for
  example `"labels": {"Hard": ["^HARD$"], "Very Hard": ["^VERY HARD$"]}`. The names are free:
  use the game's own words ("Medium") when it has other levels than Hard and Very Hard.
  `default` (Normal unless set) is written when no banner is shown; `"default": ""` leaves
  the cell empty instead.
- **`boosters`**: each booster's icon box, count box and count pattern, the text shown when it
  is used (`overlay_text`), and its price if it costs coins. `screens` lists where the count
  is shown; set it for small badges, which are not read on every frame (without it GameDecon
  learns the screens and may throw good readings away).
- **`blockers`**: each blocker's name and icon (one board cell, cut with `gamedecon frame
  --board-cell`), placement and description.
- **`tutorial`**: which screens are tutorial popups and where their text is; a popup that
  names a blocker or booster becomes the draft of its description.
- **`board`**: the box that contains the board (and nothing else).
- **`level_metrics`**: the metric columns of the workbook, in order, for example
  `{"header": "Time Remaining at Completion", "source": "timer_end", "highlight_at_or_below": 30}`.
  Sources: play_seconds, total_seconds, attempts, continues, timer_start, timer_end,
  board_size, rows, cols, color_count, object_count, empty_cells, blocker_count,
  blocker_count:NAME, cells:COLOUR, cleared_cells, counter_start:NAME, counter_end:NAME,
  counter_delta:NAME, manual (left empty for you).
- **`reset_screens`**: screens where a currency is taken away without buying anything (a
  prestige or rebirth). A fall seen on such a screen, or right after it, is labelled `reset`:
  it is not counted as spent, and the summary shows it on its own line. Set it on a counter
  to limit it to that counter (an energy counter is not reset by a prestige).
- **`spike_max_ms`**: how long a misread may last and still be dropped (default two
  sampling steps, at most one second).
- **`settle_ms`**: how long a counter must hold a value before a new change starts (750).
- **Timing** (milliseconds; defaults in brackets): `min_play_ms` (750) the shortest play
  that counts as an attempt (or `min_play_frames`, the same in sampled frames); `max_gap_ms` (1500) the longest pause between two recording
  files that still counts as one session; `flicker_ms` (750) how short a misread screen may
  be to be smoothed into its neighbours; `coverage_gap_ms` (3000) the shortest stretch of
  unrecognised time the coverage report lists.
- **`min_conf`** (0.3): texts the recogniser is less sure of are ignored.
- **`regions`**: extra areas to read with `--regions`, each `{"name": ..., "box": [...]}`.
- **`level_metrics_title`** ("Level Metrics"): the title over the metric columns.
- **`audio`**: how a result is confirmed by sound: `window_ms` (100), `spike_ratio` (3.0),
  `min_rms` (0.02) and `confirm_within_ms` (1500).
- **`game`** and **`author`**: shown on the cover page (or pass `--author "Your Name"`).

Give every box about 3 % of the screen as margin around the text it expects.

