---
name: gamedecon-rules
description: The older way of GameDecon, with a rules file per game that the code interprets. Use ONLY when the owner explicitly asks for the rules way - a rules file (rules.json), or the commands run, assess or analyze - or to continue an analysis that was made with one. For every other request to analyse a recording use the skill "gamedecon".
---

# Analysing a recording with GameDecon

You run GameDecon on a recording and report what it found. Your job has four parts, in order:

1. **Agent layer:** write the rules file for the game (which texts mean which screen, where
   the counters are). This is the only thing you write that GameDecon reads.
2. **Run the code:** run GameDecon with those rules. GameDecon does all reading and counting.
3. **Self-check:** compare GameDecon's results with the video itself, with your own eyes,
   frame by frame. This is how we find out whether GameDecon works on a real recording.
4. **Report:** write `SESSION_REPORT.md` for the owner and the developers.

## Hard rules

- **Never change GameDecon itself.** Do not edit, create or delete anything in `gamedecon/`,
  `swift/`, `tests/`, `tools/`, `examples/`, `docs/`, `.claude/`, `Makefile` or `README.md`,
  not with file tools and not with shell commands (sed, echo, cp, git ...). The project
  settings block the file tools there. If the code is wrong or missing something, that goes
  into the report, never into a fix.
- **You write only:** the rules file, cut icons, and `SESSION_REPORT.md`, all inside the
  game's folder `my-games/<game>/`. GameDecon's own commands write the outputs.
- **You never report a number you produced.** Every number in the report comes from
  GameDecon's output (attempts.csv, economy.csv, summary.json, coverage.csv), with its time.
- Prefer leaving something out to guessing: a wrong rule silently makes wrong numbers; a
  missing one leaves time unmatched, which the coverage report shows.
- Do not commit or push anything. Recordings and outputs never leave `my-games/` and
  `recordings/` (both are git-ignored).

All commands run from the repository root. `GAME` is the game's folder, `my-games/<game>`;
`OUT` is `GAME/out`; `RULES` is `GAME/rules.json`.

## 1. Read the text (once)

If `OUT/ocr.jsonl` does not exist yet:

```bash
python3 -m gamedecon run RECORDING.mp4 [PART2.mp4 ...] --out OUT
```

Without `--rules` this only reads the text and the sound. It takes about a tenth of the
recording's length; run it in the background for long videos. If it fails, stop and report
the error message.

## 2. Discover

```bash
python3 -m gamedecon discover --out OUT --game "Game Name"
```

Read the printed report and `OUT/discovery/rules.draft.json`, and look at the example frames
in `OUT/discovery/frames/` (open them as images; names are `<video>_<milliseconds>.jpg`). For
any other moment: `python3 -m gamedecon frame RECORDING TIME --out OUT/look/x.jpg`.

## 3. Write the rules

Start from the draft. `examples/rules.example.json` shows the full format; `docs/RULES.md` explains every
key; `docs/DESIGN_RULES.md` how roles are used.

- Result banners in `win_screens` / `fail_screens`; menus, shop, ads, popups during play
  (`overlay_screens`) and paid continue offers (`continue_screens`) in their roles.
- A `box` on every screen rule with about 0.03 margin; anchored patterns (`^...$`) for whole
  texts; only texts you saw in the discovery or the frames, exactly as read.
- `level`, `counters` (currencies; a timer with `"format": "m:ss"`; `"animation": "both"` only
  if the game counts spends down; `boxes` when a counter sits elsewhere on some screens;
  `screens` when another number uses its box somewhere), `difficulty` (the game's own words, such as "Medium", are
  fine), `reset_screens` (prestige or rebirth screens), `stale_ms` and `only_rises` on a
  currency (false spends from an old balance; a balance nothing is bought with), `reward` on a
  popup that names a reward and its amount, `boosters`
  (count_box and `count_pattern` `"x?\\s*({number})"`, overlay_text and overlay_box, a price
  when a fixed coin drop comes with using it; `"zoom": true` with `screens` when a small badge is
  clearly on screen but its count is mostly not read), `tutorial`, `board`, `level_metrics`.
- The `board` box must hold the **largest** board of the game and nothing else: look at the
  first play frame of several levels before drawing it. If the board sits in a thick frame and its
  size changes per level, box the frame too and set `frame_color`, `frame_cells`, `empty_color`.
- No `blockers` yet (their icons are cut in step 5).

### Recordings that start in the middle of the game

A recording may start at level 34 instead of level 1, or in the middle of a level. Levels come
from the on-screen label, so that is fine as long as the label is read. If the game shows no
level number on screen, find the level of the first attempt on a menu or map frame and set
`"level": {"first_level": <that number>}`; otherwise counting starts at 1. An attempt that is
already running when the recording starts is flagged by GameDecon
(`attempt_cut_by_recording`): its play time is incomplete, and the report must say so.

If winning shows no win screen and the next level simply opens, set
`"level": {..., "next_level_is_win": true}`; not in a game where a level can be picked or skipped.

### Games without levels (rewarded apps, idle games, hubs)

Many apps have no level number and no win/fail screen (for example a rewarded app that pays
points for playing other games and watching ads). Then:

- set `"level": {"none": true}` and leave out `win_screens`, `fail_screens`, `board` and
  `level_metrics`;
- describe the screens that exist (home, offer wall, ad, reward popup, cash-out/shop) with
  roles `menu`, `ad`, `shop`, `overlay`, and put the games being played in `play_screens`:
  with `"none": true` their time is play time, and no attempts are made;
- declare every currency the app shows (points, coins, cash) as `currency` counters, with
  `"decimals": true` for cash shown in cents, and a countdown such as "0h:14m:30s" as a
  `timer` with `"format": "h:m:s"`;
- set `reset_screens` on a currency that is taken away in cycles (coins turned into cash, a
  prestige): the results then have a table with one row per cycle.

The level sheet will then be empty, which is expected; time per screen, the economy and the
coverage report (and the cycles) are the results. Say so in the report.

## 4. Check and try, until clean

```bash
python3 -m gamedecon check-rules RULES
python3 -m gamedecon assess --out OUT --rules RULES
```

`check-rules` lists every problem at once. `assess` analyses the whole recording in about a
second: attempts, coin changes, the coverage report, texts that matched no screen, and a score
(lower is better). Fix what rules can fix (unmatched texts that belong to a screen, results
without play, unreadable counters, wrong economy labels). Items that describe the recording
itself are fine (it ends mid-level, the player went back to a menu). Stop when nothing the
rules could fix is left, or after about five rounds.

## 5. Run the full analysis

```bash
python3 -m gamedecon analyze --out OUT --rules RULES
```

Clips are short by default (at most 60 s per attempt: its start and its end), and they are
skipped when the disk would get too full. On long recordings check the free space first;
`--clips none` skips them.

Read its coverage report. `layout_uncertain` with "the board seems to continue past the ...
edge of the board box" means the board box is too small: widen it and run again. "runs on in one
colour" or "may be a frame" means it is not cells: do not widen for it. For a thick frame set the
three frame keys (step 3). For blocker
icons: `python3 -m gamedecon frame RECORDING TIME --rules RULES --board-cell ROW,COL --out
GAME/icons/<name>.png`, add them to `blockers` in RULES, run `analyze` again.

Look at two or three contact sheets in `OUT/sheets/` and compare the times on them with
`OUT/attempts.csv`.

## 6. Self-check against the video

GameDecon's tests prove it on a generated demo; this step tests it on the real recording. Look
at the frames yourself (`python3 -m gamedecon frame RECORDING <frame name or time> --out
OUT/check/<name>.jpg`, then open the image) and compare with GameDecon's output. Do not use
GameDecon's numbers to decide what a frame shows.

1. **Attempts** (`OUT/attempts.csv`), every attempt, or the first 15 plus every fifth after
   that on long recordings: open `start_frame` and `result_frame`. Is it the level in the
   `level` column? Is the result screen the one in `result`? Is play really starting at
   `start`? For `unknown` and `open`, is there really no result screen?
2. **The edges:** the first and the last 30 seconds of the recording. What is going on at the
   very start (a level already running, a menu, a loading screen) and is that what GameDecon
   says?
3. **Missed results:** look through the contact sheets and the `screens.csv` runs between
   attempts for any win or fail screen that is not an attempt's result.
4. **Economy** (`OUT/economy.csv`), up to 15 events: open `before_frame` and `settled_frame`
   and read the balance on screen. Does `before` + `delta` = `after` match what you see? Is
   the label right?
5. **Spot checks:** pick 10 moments spread over the recording (not chosen by GameDecon's
   output). For each, write down what you see (screen, level, coins) and compare with
   `OUT/frames.csv` at that time.
6. **Time split:** from what you saw, does the time per part (play, menus, shop, ads) in
   `OUT/summary.json` look plausible?

Write down every check as passed or failed, with the frame. If a check fails because of the
rules, fix the rules and run `analyze` and this step again. If it fails because of GameDecon
itself, keep it as a finding for the report; do not change the code.

## 7. Write `GAME/SESSION_REPORT.md`

Plain language, for a product person. Sections, in this order:

1. **What was analysed:** recording file(s), length, game, GameDecon version, the rules file.
2. **Results:** the headline numbers from `OUT/summary.json` and `OUT/report.md` (time per
   part: play, menus, shop, ads; attempts and results if the game has levels; currency earned
   and spent and on what), each with where it comes from. Point to `OUT/deconstruction.xlsx`.
3. **What could not be read or had to be assumed:** the coverage report's numbers and the
   items that matter, with video and time.
4. **Self-check:** a table of every check of step 6 (what was checked, frame or time, what
   GameDecon said, what the frame shows, passed or failed), then the totals: N checks, N
   passed, and a one-line verdict on how far the results can be trusted.
5. **Problems in GameDecon itself:** anything that looked like a bug or a missing feature
   (wrong numbers you could see on a frame, a crash, a screen type the rules cannot express,
   a number format it cannot read). For each: what happened, the command, the frame name or
   time as evidence, and what you expected. Do not fix them.
6. **Rules notes:** what the rules cover, what is uncertain, what to try next.

End your reply to the owner with a few lines: where the report and workbook are, the two or
three most important findings, and any problem in GameDecon itself.
