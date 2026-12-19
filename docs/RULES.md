# Writing rules for a game

Every game looks different, so everything about a game lives in a JSON rules file, never in
the code. `examples/rules.example.json` is a complete, commented example for the demo game.
Boxes are `[x1, y1, x2, y2]` as fractions of the screen from 0 to 1, with the origin at the
top-left corner. Patterns are case-insensitive regular expressions. Keys that start with an
underscore are comments.

- **`level`**: where the level number is and a pattern whose first group is the number.
- **`screens`**: checked from top to bottom, the first match wins. A screen matches when any
  of its `text` patterns matches a text inside its `box` (`"all": true` needs all of them).
  `only_without_level` skips the rule while a level number is visible.
- **Roles**: `win_screens`, `fail_screens`, `menu_screens`, `shop_screens`, `ad_screens`,
  `overlay_screens` (popups during a level), `continue_screens` (the "continue?" offer),
  `play_screens`. Roles are how GameDecon knows what a screen means.
- **`counters`**: numbers to follow, each with a `box` and a `kind`: `currency` (its changes
  become the economy), `timer` (`"format": "m:ss"`), `moves` or `other`. Numbers like 1,250,
  1.250, 12.5K and 1M are understood, and letters that look like digits (O, I, S, B) are
  repaired; a counter box that shows nothing but the letter "O" reads as 0. A currency that
  counts up to a new value is one change; `"animation"` says which changes count:
  `"up"` (default: rewards count up, spends are taken at once, so quick purchases in a row
  stay separate), `"both"` (the game also counts spends down) or `"none"`.
- **`difficulty`**: where the difficulty banner is and which texts mean which difficulty, for
  example `"labels": {"Hard": ["^HARD$"], "Very Hard": ["^VERY HARD$"]}`. The names are free:
  use the game's own words ("Medium") when it has other levels than Hard and Very Hard.
  `default` (Normal unless set) is written when no banner is shown.
- **`boosters`**: each booster's icon box, count box and count pattern, the text shown when it
  is used (`overlay_text`), and its price if it costs coins.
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
  prestige or rebirth). A fall there is labelled `reset` and not counted as spent.
- **`settle_ms`**: how long a counter must hold a value before a new change starts (750).
- **`game`** and **`author`**: shown on the cover page (or pass `--author "Your Name"`).

Give every box about 3 % of the screen as margin around the text it expects.

